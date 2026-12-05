"""Guards and actions: watch a sensor value and act when it stays past a limit.

readers.yaml, top level:

    actions:
      rack_outlet5_off:
        type: netbooter              # Synaccess netBooter NP-05B: switch an outlet off
        host: 192.168.1.100
        user: admin
        password_env: PDU_PASSWORD   # the .env line that holds the password
        outlet: 5
        notify:                      # optional: this action's own messages
          url_env: NOTIFY_URL
          message: "Rack outlet 5 OFF: {reason} ({result})"
          message_on_again: "Rack outlet 5 was turned back on"
          message_normal: "{sensor} back to normal: {value} {unit}"

and under a sensor:

    guards:
      - {field: power, above: 1.5, for_seconds: 5, do: [rack_outlet5_off]}

Behaviour of a guard (the same for every guard):
  1. armed: once every reading has been past the limit for `for_seconds`, the
     actions in `do` run once (trip).
  2. tripped: an action that can read its device (netbooter) is checked every
     STATUS_SECONDS; if the outlet is on again while the value is still past the
     limit, the actions run again after `for_seconds`.
  3. once every reading has been back to normal (`clear_below`/`clear_above`,
     default the limit) for `for_seconds`, the guard is armed again.
Actions never switch anything on. Commands and messages run on a background
thread, so a slow or unreachable device never delays the readings.
"""
from __future__ import annotations

import base64
import json
import math
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

STATUS_SECONDS = 10.0       # how often a tripped guard reads its device's state
STATUS_FILE_SECONDS = 10.0  # how often the reader refreshes its guard status file
RETRIES = 3                 # attempts per action run
RETRY_DELAY_SECONDS = 3.0
FAILED_RETRY_SECONDS = 60.0  # after a failed switch, wait this long before trying again
SWITCH_SETTLE_SECONDS = 1.0  # netBooter: wait before reading back the outlet state
HTTP_TIMEOUT_SECONDS = 5.0
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SECRET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
PLACEHOLDERS = (
    "message", "reason", "result", "event", "guard", "reader", "sensor", "field",
    "value", "unit", "limit", "direction", "for_seconds", "time", "action",
)


# ----------------------------------------------------------------------------
# Secrets: read from .env (literal NAME=value lines), then the environment
# ----------------------------------------------------------------------------

def read_env_file(path: Path | None) -> dict[str, str]:
    """Parse a .env file the way the launcher does: NAME=value, value literal.
    Surrounding single quotes are removed (the launcher's `secret` command adds
    them when a value contains characters Docker Compose would interpret)."""
    values: dict[str, str] = {}
    if path is None or not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.rstrip("\r")
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


class Secrets:
    def __init__(self, env_file: Path | None = None) -> None:
        self.env_file = env_file
        self._values = read_env_file(env_file)

    def has(self, name: str) -> bool:
        return bool(self._values.get(name) or os.environ.get(name))

    def get(self, name: str) -> str:
        value = self._values.get(name) or os.environ.get(name)
        if not value:
            raise LookupError(f"{name} is not set in .env (run ./dashboard.sh secret {name})")
        return value


# ----------------------------------------------------------------------------
# Messages
# ----------------------------------------------------------------------------

def fill(template: str, values: dict[str, Any], json_escape: bool = False) -> str:
    """Replace the known {placeholders}; other braces (JSON) are left alone."""
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            return match.group(0)
        text = str(values[key])
        return json.dumps(text)[1:-1] if json_escape else text
    return PLACEHOLDER_RE.sub(replace, template)


def is_json_template(template: str) -> bool:
    """True when the body is JSON once its placeholders are filled in."""
    probe = fill(template, {name: "x" for name in PLACEHOLDERS}, json_escape=True)
    try:
        json.loads(probe)
    except ValueError:
        return False
    return probe.lstrip()[:1] in ("{", "[")


def time_text(display_tz: Any = None) -> str:
    """'2026-12-04 20:50:01 MST' in the reader's time zone, or '... UTC' without one."""
    now = datetime.now(timezone.utc)
    if display_tz is None:
        return now.strftime("%Y-%m-%d %H:%M:%S UTC")
    local = now.astimezone(display_tz)
    return local.strftime("%Y-%m-%d %H:%M:%S ") + (local.tzname() or local.strftime("%z"))


def utc_text() -> str:
    return time_text(None)


def format_number(value: float) -> str:
    return f"{value:.6g}" if math.isfinite(value) else str(value)


# ----------------------------------------------------------------------------
# HTTP helpers
# ----------------------------------------------------------------------------

def http_request(
    url: str,
    method: str = "GET",
    body: str | None = None,
    user: str | None = None,
    password: str | None = None,
    content_type: str | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> tuple[int, str]:
    data = body.encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if content_type and data is not None:
        request.add_header("Content-Type", content_type)
    if user is not None:
        token = base64.b64encode(f"{user}:{password or ''}".encode("utf-8")).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(65536).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            "login refused (HTTP 401): check the user and password" if error.code == 401
            else f"HTTP {error.code}"
        ) from None
    except urllib.error.URLError as error:
        raise RuntimeError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {error.reason}") from None
    except (TimeoutError, socket.timeout):
        raise RuntimeError(f"no answer from {urllib.parse.urlsplit(url).netloc} within {timeout:g} s") from None


def host_reachable(url: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> None:
    parts = urllib.parse.urlsplit(url)
    if not parts.hostname:
        raise RuntimeError(f"no host in {url!r}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((parts.hostname, port), timeout=timeout):
            return
    except OSError as error:
        raise RuntimeError(f"cannot reach {parts.hostname}:{port}: {error}") from None


# ----------------------------------------------------------------------------
# Notifications (inside an action, or the `notify` action type)
# ----------------------------------------------------------------------------

NOTIFY_KEYS = {"url", "url_env", "method", "body", "user", "password_env",
               "message", "message_on_again", "message_normal"}


@dataclass
class Notifier:
    label: str
    url: str | None
    url_env: str | None
    method: str
    body: str | None
    user: str | None
    password_env: str | None
    messages: dict[str, str]           # event -> template: trip, on_again, normal

    def secrets(self) -> list[str]:
        return [name for name in (self.url_env, self.password_env) if name]

    def resolved_url(self, secrets: Secrets) -> str:
        return self.url or secrets.get(str(self.url_env))

    def send(self, event: str, values: dict[str, Any], secrets: Secrets) -> str | None:
        """Send this event's message, if one is set. Returns the text sent."""
        template = self.messages.get(event)
        if not template:
            return None
        message = fill(template, values)
        if self.body is None:
            body = json.dumps({"text": message})
            content_type = "application/json"
        else:
            looks_json = is_json_template(self.body)
            body = fill(self.body, {**values, "message": message}, json_escape=looks_json)
            content_type = "application/json" if looks_json else "text/plain; charset=utf-8"
        password = secrets.get(self.password_env) if self.password_env else None
        url_values = {key: urllib.parse.quote(str(val), safe="") for key, val in {**values, "message": message}.items()}
        status, _ = http_request(
            fill(self.resolved_url(secrets), url_values), self.method,
            body if self.method != "GET" else None,
            self.user, password, content_type,
        )
        if not 200 <= status < 300:
            raise RuntimeError(f"HTTP {status}")
        return message

    def selftest(self, secrets: Secrets) -> str:
        url = self.resolved_url(secrets)
        host_reachable(url)
        return f"{urllib.parse.urlsplit(url).hostname} answers (no message sent)"


def parse_notifier(block: Any, label: str, *, require_message: bool = True, what: str = " notify") -> Notifier:
    if not isinstance(block, dict):
        raise ValueError(f"{label}{what} must be a mapping (url_env:, message:, ...)")
    unknown = set(block) - NOTIFY_KEYS
    if unknown:
        raise ValueError(f"{label}{what} has unknown setting(s): {', '.join(sorted(map(str, unknown)))}")
    url, url_env = block.get("url"), block.get("url_env")
    if bool(url) == bool(url_env):
        raise ValueError(f"{label}{what} needs exactly one of url or url_env")
    if url_env is not None and not SECRET_RE.match(str(url_env)):
        raise ValueError(f"{label} url_env must be a .env name such as NOTIFY_URL")
    if url is not None and not str(url).startswith(("http://", "https://")):
        raise ValueError(f"{label} url must start with http:// or https://")
    method = str(block.get("method", "POST")).upper()
    if method not in {"GET", "POST", "PUT"}:
        raise ValueError(f"{label} method must be GET, POST, or PUT")
    password_env = block.get("password_env")
    if password_env is not None and not SECRET_RE.match(str(password_env)):
        raise ValueError(f"{label} password_env must be a .env name such as CHAT_PASSWORD")
    messages = {}
    for key, event in (("message", "trip"), ("message_on_again", "on_again"), ("message_normal", "normal")):
        if key in block:
            if not isinstance(block[key], str) or not block[key].strip():
                raise ValueError(f"{label} {key} must be non-empty text")
            messages[event] = block[key]
    if require_message and "trip" not in messages:
        raise ValueError(f"{label}{what} needs a message")
    for template in messages.values():
        for name in PLACEHOLDER_RE.findall(template):
            if name not in PLACEHOLDERS:
                raise ValueError(f"{label}: unknown placeholder {{{name}}}; use {', '.join('{%s}' % p for p in PLACEHOLDERS[1:])}")
    return Notifier(
        label=label,
        url=str(url) if url else None,
        url_env=str(url_env) if url_env else None,
        method=method,
        body=str(block["body"]) if block.get("body") is not None else None,
        user=str(block["user"]) if block.get("user") is not None else None,
        password_env=str(password_env) if password_env else None,
        messages=messages,
    )


# ----------------------------------------------------------------------------
# Action types
# ----------------------------------------------------------------------------

class Action:
    """One named action. Subclasses: NetBooter, HttpAction, CommandAction, NotifyAction."""

    type_name = ""
    keys: set[str] = set()
    reads_state = False          # can tell whether its device is still on
    switches = True              # False for message-only actions

    def __init__(self, name: str, block: dict[str, Any]) -> None:
        self.name = name
        self.label = f"action {name}"
        unknown = set(block) - self.keys - {"type", "notify"}
        if unknown:
            raise ValueError(f"{self.label} ({self.type_name}) has unknown setting(s): "
                             f"{', '.join(sorted(map(str, unknown)))}; it accepts "
                             f"{', '.join(sorted(self.keys | {'notify'}))}")
        self.notifier = parse_notifier(block["notify"], self.label) if "notify" in block else None

    def secrets(self) -> list[str]:
        return self.notifier.secrets() if self.notifier else []

    def describe(self) -> str:
        return self.name

    def run(self, secrets: Secrets) -> str:
        raise NotImplementedError

    def state(self, secrets: Secrets) -> str | None:
        """'on', 'off', or None when unknown."""
        return None

    def selftest(self, secrets: Secrets) -> str:
        raise NotImplementedError


class NetBooter(Action):
    """Synaccess netBooter (NP-05B and compatible): $A3 <outlet> 0 switches an
    outlet off, $A5 returns the outlet states (rightmost bit = outlet 1)."""

    type_name = "netbooter"
    keys = {"host", "user", "password_env", "outlet"}
    reads_state = True

    def __init__(self, name: str, block: dict[str, Any]) -> None:
        super().__init__(name, block)
        self.host = str(block.get("host") or "").strip()
        if not self.host or "/" in self.host:
            raise ValueError(f"{self.label} needs host: (an address such as 192.168.1.100)")
        outlet = block.get("outlet")
        if not isinstance(outlet, int) or isinstance(outlet, bool) or not 1 <= outlet <= 16:
            raise ValueError(f"{self.label} needs outlet: a number such as 5")
        self.outlet = outlet
        self.user = str(block["user"]) if block.get("user") is not None else None
        password_env = block.get("password_env")
        if password_env is not None and not SECRET_RE.match(str(password_env)):
            raise ValueError(f"{self.label} password_env must be a .env name such as PDU_PASSWORD")
        self.password_env = str(password_env) if password_env else None

    def secrets(self) -> list[str]:
        return ([self.password_env] if self.password_env else []) + super().secrets()

    def describe(self) -> str:
        return f"netBooter {self.host} outlet {self.outlet} OFF"

    def _command(self, command: str, secrets: Secrets) -> str:
        password = secrets.get(self.password_env) if self.password_env else None
        url = f"http://{self.host}/cmd.cgi?{urllib.parse.quote(command, safe='$')}"
        status, text = http_request(url, user=self.user or ("admin" if password else None), password=password)
        if "$AF" in text:
            raise RuntimeError(f"the netBooter refused {command!r} ($AF)")
        return text

    def run(self, secrets: Secrets) -> str:
        self._command(f"$A3 {self.outlet} 0", secrets)
        time.sleep(SWITCH_SETTLE_SECONDS)
        try:
            state = self.state(secrets)
        except Exception:
            state = None
        if state == "off":
            return f"outlet {self.outlet} OFF (confirmed)"
        if state == "on":
            raise RuntimeError(f"command sent but outlet {self.outlet} is still ON")
        return f"outlet {self.outlet} OFF (sent; state not confirmed)"

    def state(self, secrets: Secrets) -> str | None:
        bits = parse_netbooter_status(self._command("$A5", secrets))
        if bits is None or self.outlet > len(bits):
            return None
        return "on" if bits[-self.outlet] == "1" else "off"

    def selftest(self, secrets: Secrets) -> str:
        bits = parse_netbooter_status(self._command("$A5", secrets))
        if bits is None:
            raise RuntimeError("the netBooter answered, but not with outlet states")
        if self.outlet > len(bits):
            raise RuntimeError(f"the netBooter reports {len(bits)} outlets; outlet {self.outlet} does not exist")
        state = "ON" if bits[-self.outlet] == "1" else "OFF"
        return f"netBooter {self.host} answered, login works, outlet {self.outlet} is {state}"


def parse_netbooter_status(text: str) -> str | None:
    """'$A0,11101,0.00,25' or '11101,0.00,25' -> '11101' (rightmost = outlet 1)."""
    for token in re.split(r"[,\s]+", text.strip()):
        if token.startswith("$"):
            continue
        if re.fullmatch(r"[01]{2,16}", token):
            return token
    return None


class HttpAction(Action):
    """Any URL: GET or POST. Success = HTTP 2xx."""

    type_name = "http"
    keys = {"url", "url_env", "method", "body", "user", "password_env"}

    def __init__(self, name: str, block: dict[str, Any]) -> None:
        super().__init__(name, block)
        request = {key: block[key] for key in self.keys if key in block}
        request["message"] = "-"
        self.request = parse_notifier(request, self.label, what="")
        if block.get("method") is None:
            self.request.method = "GET"

    def secrets(self) -> list[str]:
        return self.request.secrets() + super().secrets()

    def describe(self) -> str:
        shown = self.request.url or f"${self.request.url_env}"
        return f"{self.request.method} {shown}"

    def run(self, secrets: Secrets) -> str:
        url = self.request.resolved_url(secrets)
        password = secrets.get(self.request.password_env) if self.request.password_env else None
        body = None if self.request.method == "GET" else (self.request.body or "")
        status, _ = http_request(url, self.request.method, body, self.request.user, password,
                                 "application/json" if body and is_json_template(body) else "text/plain")
        if not 200 <= status < 300:
            raise RuntimeError(f"HTTP {status}")
        return f"{self.request.method} sent (HTTP {status})"

    def selftest(self, secrets: Secrets) -> str:
        url = self.request.resolved_url(secrets)
        host_reachable(url)
        return f"{urllib.parse.urlsplit(url).hostname} answers (nothing sent)"


class CommandAction(Action):
    """A program or script you provide. Success = exit code 0."""

    type_name = "command"
    keys = {"run", "timeout_seconds"}

    def __init__(self, name: str, block: dict[str, Any], workdir: Path | None = None) -> None:
        super().__init__(name, block)
        run = block.get("run")
        if not (isinstance(run, list) and run and all(isinstance(part, (str, int, float)) for part in run)):
            raise ValueError(f"{self.label} needs run: a list such as [python, scripts/relay_off.py, 1]")
        self.command = [str(part) for part in run]
        timeout = block.get("timeout_seconds", 10)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 300:
            raise ValueError(f"{self.label} timeout_seconds must be 1 to 300")
        self.timeout = float(timeout)
        self.workdir = workdir

    def describe(self) -> str:
        return " ".join(self.command)

    def run(self, secrets: Secrets) -> str:
        try:
            result = subprocess.run(self.command, cwd=self.workdir, capture_output=True, text=True,
                                    timeout=self.timeout, check=False)
        except FileNotFoundError:
            raise RuntimeError(f"program not found: {self.command[0]}") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"still running after {self.timeout:g} s (stopped)") from None
        output = (result.stdout.strip() or result.stderr.strip()).splitlines()
        tail = f": {output[-1][:200]}" if output else ""
        if result.returncode:
            raise RuntimeError(f"exit code {result.returncode}{tail}")
        return f"done{tail}"

    def selftest(self, secrets: Secrets) -> str:
        program = self.command[0]
        if not (shutil.which(program) or (self.workdir and (self.workdir / program).is_file())):
            raise RuntimeError(f"program not found: {program}")
        for part in self.command[1:]:
            if "/" in part and self.workdir and not (self.workdir / part).exists() and not Path(part).exists():
                raise RuntimeError(f"file not found: {part} (paths are relative to the project folder)")
        return f"{program} found (not run)"


class NotifyAction(Action):
    """Message only: switches nothing."""

    type_name = "notify"
    keys = NOTIFY_KEYS
    switches = False

    def __init__(self, name: str, block: dict[str, Any]) -> None:
        if "notify" in block:
            raise ValueError(f"action {name} (notify): put url_env, message, ... directly in the action")
        super().__init__(name, {"type": "notify"})
        self.notifier = parse_notifier({k: v for k, v in block.items() if k != "type"}, self.label)

    def describe(self) -> str:
        return "message"

    def selftest(self, secrets: Secrets) -> str:
        return self.notifier.selftest(secrets)


ACTION_TYPES: dict[str, type[Action]] = {
    "netbooter": NetBooter,
    "http": HttpAction,
    "command": CommandAction,
    "notify": NotifyAction,
}


def parse_actions(section: Any, workdir: Path | None = None) -> dict[str, Action]:
    """The top-level `actions:` section, checked."""
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ValueError("actions must be a mapping of action names")
    actions: dict[str, Action] = {}
    for name, block in section.items():
        name = str(name)
        if not NAME_RE.match(name):
            raise ValueError(f"action name {name!r}: use letters, digits, and _ (such as rack_outlet5_off)")
        if not isinstance(block, dict):
            raise ValueError(f"action {name} must be a mapping with type:")
        kind = str(block.get("type", "")).strip().lower()
        if kind not in ACTION_TYPES:
            raise ValueError(f"action {name} needs type: one of {', '.join(ACTION_TYPES)}")
        cls = ACTION_TYPES[kind]
        actions[name] = cls(name, block, workdir) if cls is CommandAction else cls(name, block)
    return actions


# ----------------------------------------------------------------------------
# Guards
# ----------------------------------------------------------------------------

GUARD_KEYS = {"field", "above", "below", "clear_below", "clear_above", "for_seconds", "do", "dry_run"}


@dataclass
class GuardSpec:
    sensor: str
    field: str
    direction: str                 # "above" or "below"
    limit: float
    clear: float
    for_seconds: float
    actions: list[Action]
    dry_run: bool = False

    @property
    def label(self) -> str:
        return f"{self.sensor}.{self.field} {self.direction} {format_number(self.limit)}"

    def past(self, value: float) -> bool:
        return value > self.limit if self.direction == "above" else value < self.limit

    def normal(self, value: float) -> bool:
        return value <= self.clear if self.direction == "above" else value >= self.clear


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{label} must be a number")
    return float(value)


def parse_guards(
    sensor_name: str,
    sensor: dict[str, Any],
    actions: dict[str, Action],
) -> list[GuardSpec]:
    """The `guards:` list of one sensor, checked against its fields and the actions."""
    block = sensor.get("guards")
    if block is None:
        return []
    if not isinstance(block, list):
        raise ValueError(f"Sensor '{sensor_name}' guards must be a list")
    fields = [f for f in sensor.get("fields") or [] if isinstance(f, dict)]
    names = [str(f.get("name", f"CH{i}")) for i, f in enumerate(sensor.get("fields") or [])]
    guards = []
    for number, raw in enumerate(block, 1):
        label = f"Sensor '{sensor_name}' guard {number}"
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be a mapping (field:, above:, for_seconds:, do:)")
        unknown = set(raw) - GUARD_KEYS
        if unknown:
            raise ValueError(f"{label} has unknown setting(s): {', '.join(sorted(map(str, unknown)))}; "
                             f"use {', '.join(sorted(GUARD_KEYS))}")
        field_name = raw.get("field")
        if field_name is None:
            if len(names) != 1:
                raise ValueError(f"{label} needs field: (this sensor has {len(names)} fields: {', '.join(names)})")
            field_name = names[0]
        field_name = str(field_name)
        if field_name not in names:
            raise ValueError(f"{label}: field '{field_name}' is not a field of this sensor ({', '.join(names)})")
        if any(str(f.get("name")) == field_name and f.get("skip", False) for f in fields):
            raise ValueError(f"{label}: field '{field_name}' has skip: true, so it has no value to watch")
        if ("above" in raw) == ("below" in raw):
            raise ValueError(f"{label} needs exactly one of above: or below:")
        direction = "above" if "above" in raw else "below"
        limit = _number(raw[direction], f"{label} {direction}")
        clear_key = "clear_below" if direction == "above" else "clear_above"
        wrong_clear = "clear_above" if direction == "above" else "clear_below"
        if wrong_clear in raw:
            raise ValueError(f"{label}: use {clear_key} with {direction} (not {wrong_clear})")
        clear = _number(raw[clear_key], f"{label} {clear_key}") if clear_key in raw else limit
        if (direction == "above" and clear > limit) or (direction == "below" and clear < limit):
            raise ValueError(f"{label}: {clear_key} must be {'at or below' if direction == 'above' else 'at or above'} "
                             f"the limit {format_number(limit)}")
        for_seconds = _number(raw.get("for_seconds", 0), f"{label} for_seconds")
        if not 0 <= for_seconds <= 86400:
            raise ValueError(f"{label} for_seconds must be 0 to 86400")
        do = raw.get("do")
        if isinstance(do, str):
            do = [do]
        if not (isinstance(do, list) and do):
            raise ValueError(f"{label} needs do: a list of action names, such as [rack_outlet5_off]")
        chosen = []
        for name in do:
            if str(name) not in actions:
                known = ", ".join(actions) or "none defined (add a top-level actions: section)"
                raise ValueError(f"{label}: unknown action '{name}' (actions: {known})")
            if actions[str(name)] in chosen:
                raise ValueError(f"{label}: action '{name}' is listed twice")
            chosen.append(actions[str(name)])
        if any(a.notifier and "on_again" in a.notifier.messages for a in chosen) and not any(
            a.reads_state for a in chosen
        ):
            raise ValueError(f"{label}: message_on_again needs an action that can read its device "
                             "(type netbooter) in the same do: list")
        dry_run = raw.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ValueError(f"{label} dry_run must be true or false")
        guards.append(GuardSpec(sensor_name, field_name, direction, limit, clear, for_seconds, chosen, dry_run))
    return guards


def reader_guards(merged_reader: dict[str, Any], actions: dict[str, Action]) -> list[GuardSpec]:
    """Guards of the enabled sensors of one (merged) reader configuration."""
    guards: list[GuardSpec] = []
    sensors = merged_reader.get("sensors")
    if not isinstance(sensors, dict):
        return guards
    for sensor_name, sensor in sensors.items():
        if isinstance(sensor, dict) and sensor.get("enabled", False):
            guards.extend(parse_guards(str(sensor_name), sensor, actions))
    return guards


def needed_secrets(guards: list[GuardSpec]) -> dict[str, list[str]]:
    """{secret name: [action names]} for the actions these guards use."""
    needed: dict[str, list[str]] = {}
    for guard in guards:
        for action in guard.actions:
            for name in action.secrets():
                if action.name not in needed.setdefault(name, []):
                    needed[name].append(action.name)
    return needed


# ----------------------------------------------------------------------------
# Runtime: state machine on the reader thread, actions on a worker thread
# ----------------------------------------------------------------------------

@dataclass
class _GuardState:
    spec: GuardSpec
    channel: int                     # index into the reader's saved values
    factor: float = 1.0              # stored value -> the field's unit (power meters)
    unit: str = ""
    tripped: bool = False
    past_since: float | None = None
    normal_since: float | None = None
    last_run: float = 0.0
    device_on: bool | None = None    # last status read while tripped
    next_status: float = 0.0
    last_value: float = float("nan")
    busy: bool = False
    retry_after: float = 0.0         # after a failed switch: no new attempt before this time
    since: str = ""                  # UTC time of the last armed/tripped change
    last_event: str = ""
    last_event_time: str = ""


@dataclass
class GuardEvent:
    time: datetime
    guard: str
    event: str                       # trip, on_again, normal, error
    value: float
    unit: str
    text: str


class GuardRunner:
    """Feeds readings through the guards of one reader and runs their actions."""

    def __init__(
        self,
        reader: str,
        guards: list[tuple[GuardSpec, int, float, str]],   # (spec, channel index, factor, unit)
        secrets: Secrets,
        on_event: Callable[[GuardEvent], None],
        clock: Callable[[], float] = time.monotonic,
        status_path: Path | None = None,
        display_tz: Any = None,
    ) -> None:
        self.reader = reader
        self.display_tz = display_tz
        started = time_text(display_tz)
        self.states = [_GuardState(spec, channel, factor, unit, since=started)
                       for spec, channel, factor, unit in guards]
        self.secrets = secrets
        self.on_event = on_event
        self.clock = clock
        self.status_path = status_path
        self._status_lock = threading.Lock()
        self._next_status_file = 0.0
        self._lock = threading.Lock()
        self._jobs: queue.Queue[tuple[str, _GuardState, float] | None] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, name="guards", daemon=True)
        self._thread.start()
        self.write_status()

    # -- reader thread -------------------------------------------------------
    def update(self, values: list[float]) -> None:
        now = self.clock()
        with self._lock:
            for state in self.states:
                try:
                    raw = float(values[state.channel])
                except (IndexError, TypeError, ValueError):
                    continue
                if not math.isfinite(raw):
                    continue
                value = raw * state.factor
                state.last_value = value
                spec = state.spec
                if spec.past(value):
                    state.past_since = now if state.past_since is None else state.past_since
                else:
                    state.past_since = None
                if spec.normal(value):
                    state.normal_since = now if state.normal_since is None else state.normal_since
                else:
                    state.normal_since = None
                held_past = state.past_since is not None and now - state.past_since >= spec.for_seconds
                held_normal = state.normal_since is not None and now - state.normal_since >= spec.for_seconds
                if not state.tripped:
                    if held_past:
                        state.tripped = True
                        state.since = time_text(self.display_tz)
                        state.normal_since = None
                        state.device_on = None
                        self._enqueue("trip", state, value, now)
                elif held_normal:
                    state.tripped = False
                    state.since = time_text(self.display_tz)
                    state.past_since = None
                    state.device_on = None
                    self._enqueue("normal", state, value, now)
                elif (held_past and state.device_on and not state.busy
                      and now - state.last_run >= spec.for_seconds and now >= state.retry_after):
                    # Switched on again (or the switch did not hold) while still past the limit.
                    state.device_on = None
                    self._enqueue("trip", state, value, now)

    def _enqueue(self, kind: str, state: _GuardState, value: float, now: float) -> None:
        state.busy = True
        state.last_run = now
        self._jobs.put((kind, state, value))

    def close(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._jobs.put(None)
        self._thread.join(timeout=timeout)
        self.write_status(stopped=True)

    # -- status file (read by ./dashboard.sh guards) -------------------------
    def status(self, stopped: bool = False) -> dict[str, Any]:
        with self._lock:
            guards = [{
                "guard": s.spec.label,
                "sensor": s.spec.sensor,
                "field": s.spec.field,
                "direction": s.spec.direction,
                "limit": s.spec.limit,
                "clear": s.spec.clear,
                "for_seconds": s.spec.for_seconds,
                "unit": s.unit,
                "actions": [a.name for a in s.spec.actions],
                "dry_run": s.spec.dry_run,
                "state": "tripped" if s.tripped else "armed",
                "since": s.since,
                "value": s.last_value if math.isfinite(s.last_value) else None,
                "device_on": s.device_on,
                "last_event": s.last_event,
                "last_event_time": s.last_event_time,
            } for s in self.states]
        return {"reader": self.reader, "updated": time_text(self.display_tz), "updated_epoch": time.time(),
                "stopped": stopped, "guards": guards}

    def write_status(self, stopped: bool = False) -> None:
        if self.status_path is None:
            return
        data = self.status(stopped)
        with self._status_lock:
            try:
                self.status_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.status_path.with_name(self.status_path.name + ".tmp")
                temporary.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
                temporary.replace(self.status_path)
            except OSError:
                pass  # status is informational; never disturb the reader

    # -- worker thread -------------------------------------------------------
    def _worker(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=1.0)
            except queue.Empty:
                job = None
                if not self._stop.is_set():
                    self._poll_states()
                    if self.clock() >= self._next_status_file:
                        self._next_status_file = self.clock() + STATUS_FILE_SECONDS
                        self.write_status()
                    continue
            if job is None:
                if self._stop.is_set() and self._jobs.empty():
                    return
                continue
            kind, state, value = job
            try:
                if kind == "trip":
                    self._trip(state, value)
                elif kind == "normal":
                    self._normal(state, value)
            except Exception as error:  # never let a guard stop the reader
                self._event(state, "error", value, f"guard error: {error}")
            finally:
                with self._lock:
                    state.busy = False
                    state.next_status = self.clock() + STATUS_SECONDS
                self.write_status()

    def _values(self, state: _GuardState, value: float, event: str, result: str = "") -> dict[str, Any]:
        spec = state.spec
        reason = (f"{spec.sensor}.{spec.field} {spec.direction} {format_number(spec.limit)} {state.unit}"
                  f" for {format_number(spec.for_seconds)} s (now {format_number(value)} {state.unit})").replace("  ", " ")
        return {
            "event": event, "guard": spec.label, "reader": self.reader, "sensor": spec.sensor,
            "field": spec.field, "value": format_number(value), "unit": state.unit,
            "limit": format_number(spec.limit), "direction": spec.direction,
            "for_seconds": format_number(spec.for_seconds), "reason": reason, "result": result,
            "time": time_text(self.display_tz),
        }

    def _run_with_retries(self, action: Action) -> str:
        last: Exception | None = None
        for attempt in range(RETRIES):
            if attempt:
                if self._stop.wait(RETRY_DELAY_SECONDS):
                    break
            try:
                return action.run(self.secrets)
            except Exception as error:
                last = error
        raise RuntimeError(f"{last} (after {RETRIES} attempts)" if last else "stopped")

    def _trip(self, state: _GuardState, value: float) -> None:
        spec = state.spec
        results = []
        for action in spec.actions:
            if not action.switches:
                continue
            if spec.dry_run:
                results.append(f"{action.name}: WOULD switch ({action.describe()}, dry run)")
                continue
            try:
                results.append(f"{action.name}: {self._run_with_retries(action)}")
            except Exception as error:
                results.append(f"{action.name}: FAILED, {error}")
        result = "; ".join(results) or "message only"
        failed = any(": FAILED, " in item for item in results)
        device_on = None if spec.dry_run else self._read_device(state)
        with self._lock:
            state.retry_after = self.clock() + FAILED_RETRY_SECONDS if failed else 0.0
            if device_on is not None:
                state.device_on = device_on   # so a later switch-on is seen as "on again"
        values = self._values(state, value, "trip", result)
        self._event(state, "trip", value, f"{values['reason']}: {result}")
        self._notify(state, "trip", values)

    def _normal(self, state: _GuardState, value: float) -> None:
        values = self._values(state, value, "normal")
        self._event(state, "normal", value,
                    f"{state.spec.sensor}.{state.spec.field} back to normal: {values['value']} {state.unit}".rstrip())
        self._notify(state, "normal", values)

    def _notify(self, state: _GuardState, event: str, values: dict[str, Any]) -> None:
        for action in state.spec.actions:
            if action.notifier is None or event not in action.notifier.messages:
                continue
            try:
                sent = action.notifier.send(event, {**values, "action": action.name}, self.secrets)
                if sent:
                    print(f"[GUARD] message sent by {action.name}: {sent}", flush=True)
            except Exception as error:
                self._event(state, "error", float(values["value"]) if values.get("value") else float("nan"),
                            f"message by {action.name} failed: {error}")

    def _poll_states(self) -> None:
        """While a guard is tripped, read the state of its devices every STATUS_SECONDS."""
        now = self.clock()
        with self._lock:
            due = [s for s in self.states
                   if s.tripped and not s.busy and not s.spec.dry_run and now >= s.next_status
                   and any(a.reads_state for a in s.spec.actions)]
            for state in due:
                state.next_status = now + STATUS_SECONDS
        for state in due:
            on = self._read_device(state)
            if on is None:
                continue
            with self._lock:
                was_on = state.device_on
                if not state.tripped:
                    continue
                state.device_on = on
                value = state.last_value
            if on and was_on is False:
                values = self._values(state, value, "on_again")
                self._event(state, "on_again", value,
                            f"{state.spec.label}: device turned back on while the guard is tripped")
                self._notify(state, "on_again", values)

    def _read_device(self, state: _GuardState) -> bool | None:
        """True when any device of this guard is on, False when all are off, None if unknown."""
        on, known = False, False
        for action in state.spec.actions:
            if not action.reads_state:
                continue
            try:
                reading = action.state(self.secrets)
            except Exception:
                reading = None
            if reading is not None:
                known = True
                on = on or reading == "on"
        return on if known else None

    def _event(self, state: _GuardState, event: str, value: float, text: str) -> None:
        with self._lock:
            state.last_event, state.last_event_time = event, time_text(self.display_tz)
        try:
            self.on_event(GuardEvent(datetime.now(timezone.utc), state.spec.label, event,
                                     value, state.unit, text))
        except Exception as error:
            print(f"[GUARD] could not record an event: {error}", flush=True)
