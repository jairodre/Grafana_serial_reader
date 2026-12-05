from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("actions", APP / "reader" / "actions.py")
actions = importlib.util.module_from_spec(spec)
sys.modules["actions"] = actions
spec.loader.exec_module(actions)


class FakeDevices:
    """A netBooter (cmd.cgi, $A3/$A5) and a webhook on one local HTTP server."""

    def __init__(self, password: str = "pw") -> None:
        self.bits = "11111"
        self.messages: list[dict] = []
        self.gets: list[str] = []
        self.password = password
        devices = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                header = self.headers.get("Authorization", "")
                login = base64.b64decode(header.split()[1]).decode() if header else ""
                path, _, query = self.path.partition("?")
                query = urllib.parse.unquote(query)
                devices.gets.append(self.path)
                if path == "/cmd.cgi":
                    if login != f"admin:{devices.password}":
                        self.send_response(401)
                        self.end_headers()
                        return
                    if query.startswith("$A3"):
                        _, outlet, value = query.split()
                        bits = list(devices.bits)
                        bits[-int(outlet)] = value
                        devices.bits = "".join(bits)
                        body = "$A0"
                    elif query == "$A5":
                        body = f"$A0,{devices.bits},0.00,25"
                    else:
                        body = "$AF"
                else:
                    devices.messages.append({"get": urllib.parse.unquote(self.path)})
                    body = "ok"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_POST(self) -> None:
                length = int(self.headers["Content-Length"])
                devices.messages.append({"type": self.headers["Content-Type"],
                                         "body": self.rfile.read(length).decode()})
                self.send_response(200)
                self.end_headers()

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()

    def texts(self) -> list[str]:
        return [json.loads(m["body"])["text"] for m in self.messages if "body" in m]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ActionTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.saved = (actions.SWITCH_SETTLE_SECONDS, actions.RETRY_DELAY_SECONDS, actions.STATUS_SECONDS)
        actions.SWITCH_SETTLE_SECONDS = 0
        actions.RETRY_DELAY_SECONDS = 0.01
        self.devices = FakeDevices()
        self.temp = tempfile.TemporaryDirectory()
        self.env = Path(self.temp.name) / ".env"
        self.env.write_text(f"PDU_PASSWORD=pw\nNOTIFY_URL='http://127.0.0.1:{self.devices.port}/hook'\n")

    def tearDown(self) -> None:
        actions.SWITCH_SETTLE_SECONDS, actions.RETRY_DELAY_SECONDS, actions.STATUS_SECONDS = self.saved
        self.devices.close()
        self.temp.cleanup()

    def actions_section(self, **notify: str) -> dict:
        block = {"type": "netbooter", "host": f"127.0.0.1:{self.devices.port}", "user": "admin",
                 "password_env": "PDU_PASSWORD", "outlet": 5}
        if notify:
            block["notify"] = {"url_env": "NOTIFY_URL", **notify}
        return {"rack": block}

    def runner(self, guard: dict, section: dict, clock: FakeClock) -> tuple[object, list]:
        parsed = actions.parse_actions(section)
        guards = actions.parse_guards("L3_Power", {"fields": [{"name": "power"}], "guards": [guard]}, parsed)
        events: list = []
        runner = actions.GuardRunner("l3power", [(guards[0], 0, 1.0, "W")],
                                     actions.Secrets(self.env), events.append, clock=clock)
        self.addCleanup(runner.close)
        return runner, events

    @staticmethod
    def settle(runner: object) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if runner._jobs.empty() and not any(s.busy for s in runner.states):
                return
            time.sleep(0.01)
        raise AssertionError("guard jobs did not finish")


class GuardBehaviourTests(ActionTestBase):
    def test_trip_on_again_switch_off_again_and_back_to_normal(self) -> None:
        clock = FakeClock()
        runner, events = self.runner(
            {"above": 1.5, "for_seconds": 5, "do": ["rack"]},
            self.actions_section(message="OFF: {reason} ({result})",
                                 message_on_again="outlet 5 on again",
                                 message_normal="{sensor} normal: {value} {unit}"),
            clock,
        )
        def feed(value: float, seconds: float) -> None:
            for _ in range(int(seconds) + 1):
                runner.update([value])
                clock.now += 1
            self.settle(runner)

        feed(2.0, 4)                       # 4 s over the limit: not yet
        self.assertEqual((events, self.devices.bits), ([], "11111"))
        feed(1.0, 1)                       # one normal reading resets the timer
        feed(2.0, 6)                       # now 5 s over: trip
        self.assertEqual(self.devices.bits, "01111")
        self.assertEqual([e.event for e in events], ["trip"])
        self.assertIn("L3_Power.power above 1.5 W for 5 s (now 2 W): rack: outlet 5 OFF (confirmed)",
                      events[0].text)
        feed(2.0, 20)                      # still high, outlet off: nothing more is sent
        self.assertEqual(len(self.devices.texts()), 1)

        self.devices.bits = "11111"        # someone switches outlet 5 on while still high
        clock.now += actions.STATUS_SECONDS
        runner._poll_states()
        self.assertEqual(events[-1].event, "on_again")
        feed(2.0, 6)                       # still high for 5 s: switched off again
        self.assertEqual(self.devices.bits, "01111")
        self.assertEqual([e.event for e in events], ["trip", "on_again", "trip"])

        feed(1.0, 6)                       # normal for 5 s: armed again
        self.assertEqual(events[-1].event, "normal")
        feed(2.0, 6)                       # hours later: trips again
        self.assertEqual([e.event for e in events], ["trip", "on_again", "trip", "normal", "trip"])
        self.assertEqual(self.devices.texts()[:4], [
            "OFF: L3_Power.power above 1.5 W for 5 s (now 2 W) (rack: outlet 5 OFF (confirmed))",
            "outlet 5 on again",
            "OFF: L3_Power.power above 1.5 W for 5 s (now 2 W) (rack: outlet 5 OFF (confirmed))",
            "L3_Power normal: 1 W",
        ])

    def test_below_limit_clear_level_and_nan(self) -> None:
        clock = FakeClock()
        runner, events = self.runner(
            {"below": 0.1, "clear_above": 0.5, "for_seconds": 0, "do": ["rack"]},
            self.actions_section(message="lost: {value}", message_normal="back: {value}"), clock)
        for value in (float("nan"), 0.3, 0.05):
            runner.update([value])
            clock.now += 1
        self.settle(runner)
        self.assertEqual([e.event for e in events], ["trip"])
        runner.update([0.3])               # above the limit but below clear_above: still tripped
        self.settle(runner)
        self.assertEqual(len(events), 1)
        runner.update([0.6])
        self.settle(runner)
        self.assertEqual([e.event for e in events], ["trip", "normal"])
        self.assertEqual(self.devices.texts(), ["lost: 0.05", "back: 0.6"])

    def test_dry_run_switches_nothing_but_messages_say_would(self) -> None:
        clock = FakeClock()
        runner, events = self.runner({"above": 1, "do": ["rack"], "dry_run": True},
                                     self.actions_section(message="{result}"), clock)
        runner.update([2.0])
        self.settle(runner)
        self.assertEqual(self.devices.bits, "11111")
        self.assertEqual(self.devices.texts(),
                         [f"rack: WOULD switch (netBooter 127.0.0.1:{self.devices.port} outlet 5 OFF, dry run)"])
        self.assertFalse(any("$A3" in urllib.parse.unquote(g) for g in self.devices.gets))

    def test_failed_switch_is_reported_and_not_repeated_at_once(self) -> None:
        self.env.write_text(f"PDU_PASSWORD=wrong\nNOTIFY_URL=http://127.0.0.1:{self.devices.port}/hook\n")
        clock = FakeClock()
        runner, events = self.runner({"above": 1, "do": ["rack"]},
                                     self.actions_section(message="{result}"), clock)
        runner.update([2.0])
        self.settle(runner)
        self.assertIn("rack: FAILED, login refused (HTTP 401): check the user and password (after 3 attempts)",
                      events[0].text)
        self.assertEqual(len(self.devices.texts()), 1)
        self.assertIn("FAILED, login refused", self.devices.texts()[0])
        state = runner.states[0]
        state.device_on = True             # pretend a status read said "on"
        clock.now += 30
        runner.update([2.0])               # within FAILED_RETRY_SECONDS: no new attempt yet
        self.settle(runner)
        self.assertEqual(len(events), 1)
        clock.now += actions.FAILED_RETRY_SECONDS
        runner.update([2.0])
        self.settle(runner)
        self.assertEqual([e.event for e in events], ["trip", "trip"])

    def test_notify_action_message_only_and_json_escaping(self) -> None:
        clock = FakeClock()
        section = {"warn": {"type": "notify", "url_env": "NOTIFY_URL",
                            "message": 'L3 "power" {direction} {limit}: {value} {unit}'}}
        runner, events = self.runner({"above": 1.3, "do": ["warn"]}, section, clock)
        runner.update([1.4])
        self.settle(runner)
        self.assertEqual(self.devices.texts(), ['L3 "power" above 1.3: 1.4 W'])
        self.assertEqual(self.devices.messages[0]["type"], "application/json")
        self.assertIn("message only", events[0].text)

    def test_custom_body_and_get_url_placeholders(self) -> None:
        clock = FakeClock()
        port = self.devices.port
        section = {
            "ntfy": {"type": "notify", "url": f"http://127.0.0.1:{port}/ntfy", "body": "{message}",
                     "message": "power {value}"},
            "sms": {"type": "notify", "method": "GET",
                    "url": f"http://127.0.0.1:{port}/send?text={{message}}", "message": "a & b {value}"},
        }
        runner, _ = self.runner({"above": 1, "do": ["ntfy", "sms"]}, section, clock)
        runner.update([2.5])
        self.settle(runner)
        self.assertEqual(self.devices.messages[0], {"type": "text/plain; charset=utf-8", "body": "power 2.5"})
        self.assertEqual(self.devices.messages[1], {"get": "/send?text=a & b 2.5"})


class GuardStatusFileTests(ActionTestBase):
    def test_status_file_follows_the_guard(self) -> None:
        clock = FakeClock()
        status_path = Path(self.temp.name) / "logs" / "ch552_guards.json"
        parsed = actions.parse_actions(self.actions_section())
        guard = actions.parse_guards("L2_Total", {"fields": [{"name": "Total"}],
                                                  "guards": [{"above": 4, "do": ["rack"]}]}, parsed)[0]
        runner = actions.GuardRunner("ch552", [(guard, 0, 1.0, "A")], actions.Secrets(self.env),
                                     lambda event: None, clock=clock, status_path=status_path)
        first = json.loads(status_path.read_text())
        self.assertEqual((first["reader"], first["stopped"]), ("ch552", False))
        self.assertEqual({k: first["guards"][0][k] for k in ("guard", "state", "unit", "actions", "value", "last_event")},
                         {"guard": "L2_Total.Total above 4", "state": "armed", "unit": "A",
                          "actions": ["rack"], "value": None, "last_event": ""})
        runner.update([4.21])
        self.settle(runner)
        tripped = json.loads(status_path.read_text())["guards"][0]
        self.assertEqual((tripped["state"], tripped["value"], tripped["last_event"], tripped["device_on"]),
                         ("tripped", 4.21, "trip", False))
        self.assertRegex(tripped["since"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC$")
        runner.close()
        self.assertTrue(json.loads(status_path.read_text())["stopped"])
        self.assertFalse(status_path.with_name(status_path.name + ".tmp").exists())


class TimeTextTests(unittest.TestCase):
    def test_time_text_in_a_time_zone(self) -> None:
        from zoneinfo import ZoneInfo

        self.assertRegex(actions.time_text(None), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC$")
        self.assertRegex(actions.time_text(ZoneInfo("America/Denver")), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} M[SD]T$")


class ActionConfigTests(ActionTestBase):
    def test_netbooter_state_and_selftest(self) -> None:
        rack = actions.parse_actions(self.actions_section())["rack"]
        secrets = actions.Secrets(self.env)
        self.assertEqual(rack.state(secrets), "on")
        self.assertEqual(rack.selftest(secrets),
                         f"netBooter 127.0.0.1:{self.devices.port} answered, login works, outlet 5 is ON")
        self.assertEqual(rack.run(secrets), "outlet 5 OFF (confirmed)")
        self.assertEqual((self.devices.bits, rack.state(secrets)), ("01111", "off"))
        self.assertEqual(actions.parse_netbooter_status("11101,0.00,25"), "11101")
        self.assertIsNone(actions.parse_netbooter_status("$AF"))

    def test_command_action(self) -> None:
        workdir = Path(self.temp.name)
        (workdir / "scripts").mkdir()
        (workdir / "scripts" / "ok.py").write_text("print('relay', 1, 'off')\n")
        (workdir / "scripts" / "bad.py").write_text("import sys; print('no relay'); sys.exit(3)\n")
        parsed = actions.parse_actions({
            "ok": {"type": "command", "run": [sys.executable, "scripts/ok.py"]},
            "bad": {"type": "command", "run": [sys.executable, "scripts/bad.py"]},
            "slow": {"type": "command", "run": [sys.executable, "-c", "import time; time.sleep(5)"],
                     "timeout_seconds": 1},
            "missing": {"type": "command", "run": ["python", "scripts/nope.py"]},
        }, workdir=workdir)
        secrets = actions.Secrets(None)
        self.assertEqual(parsed["ok"].run(secrets), "done: relay 1 off")
        with self.assertRaisesRegex(RuntimeError, "exit code 3: no relay"):
            parsed["bad"].run(secrets)
        with self.assertRaisesRegex(RuntimeError, "still running after 1 s"):
            parsed["slow"].run(secrets)
        with self.assertRaisesRegex(RuntimeError, "file not found: scripts/nope.py"):
            parsed["missing"].selftest(secrets)

    def test_secrets_file(self) -> None:
        self.env.write_text("A=plain\nB='with $dollar'\nC=o'brien\n# D=comment\nE=\n")
        secrets = actions.Secrets(self.env)
        self.assertEqual([secrets.get(n) for n in "ABC"], ["plain", "with $dollar", "o'brien"])
        self.assertFalse(secrets.has("D") or secrets.has("E"))
        with self.assertRaisesRegex(LookupError, r"E is not set in .env \(run ./dashboard.sh secret E\)"):
            secrets.get("E")

    def test_config_errors(self) -> None:
        def bad_action(block: object, message: str) -> None:
            with self.assertRaisesRegex(ValueError, message):
                actions.parse_actions({"x": block})

        bad_action({"type": "shell"}, "needs type: one of netbooter, http, command, notify")
        bad_action({"type": "netbooter", "outlet": 5}, "needs host:")
        bad_action({"type": "netbooter", "host": "h", "outlet": "5"}, "needs outlet: a number")
        bad_action({"type": "netbooter", "host": "h", "outlet": 5, "url": "x"}, r"unknown setting\(s\): url")
        bad_action({"type": "netbooter", "host": "h", "outlet": 5, "password_env": "pdu-pass"}, "must be a .env name")
        bad_action({"type": "netbooter", "host": "h", "outlet": 5, "notify": {"url_env": "N"}}, "notify needs a message")
        bad_action({"type": "netbooter", "host": "h", "outlet": 5,
                    "notify": {"url_env": "N", "message": "{volts}"}}, r"unknown placeholder \{volts\}")
        bad_action({"type": "http"}, "needs exactly one of url or url_env")
        bad_action({"type": "command", "run": "python x.py"}, "needs run: a list")
        bad_action({"type": "notify", "url_env": "N"}, "needs a message")
        with self.assertRaisesRegex(ValueError, "action name 'rack-5'"):
            actions.parse_actions({"rack-5": {"type": "notify"}})

        parsed = actions.parse_actions({**self.actions_section(), "warn": {
            "type": "notify", "url_env": "N", "message": "m", "message_on_again": "again"}})

        def bad_guard(guard: dict, message: str, fields: list | None = None) -> None:
            sensor = {"fields": fields or [{"name": "power"}, {"name": "temp"}], "guards": [guard]}
            with self.assertRaisesRegex(ValueError, message):
                actions.parse_guards("L3", sensor, parsed)

        bad_guard({"above": 1, "do": ["rack"]}, r"needs field: \(this sensor has 2 fields: power, temp\)")
        bad_guard({"field": "pwr", "above": 1, "do": ["rack"]}, "field 'pwr' is not a field of this sensor")
        bad_guard({"field": "power", "above": 1, "below": 0, "do": ["rack"]}, "exactly one of above: or below:")
        bad_guard({"field": "power", "above": 1, "clear_below": 2, "do": ["rack"]}, "clear_below must be at or below")
        bad_guard({"field": "power", "above": 1, "clear_above": 0.5, "do": ["rack"]}, "use clear_below with above")
        bad_guard({"field": "power", "above": "1", "do": ["rack"]}, "above must be a number")
        bad_guard({"field": "power", "above": 1}, "needs do:")
        bad_guard({"field": "power", "above": 1, "do": ["rak"]}, r"unknown action 'rak' \(actions: rack, warn\)")
        bad_guard({"field": "power", "above": 1, "do": ["warn"]}, "message_on_again needs an action that can read")
        bad_guard({"field": "power", "above": 1, "do": ["rack"], "delay": 5}, r"unknown setting\(s\): delay")
        bad_guard({"above": 1, "do": ["rack"]}, "has skip: true", fields=[{"name": "power", "skip": True}])
        guard = actions.parse_guards("L3", {"fields": [{"name": "power"}],
                                            "guards": [{"above": 1, "do": "rack"}]}, parsed)[0]
        self.assertEqual((guard.field, guard.clear, guard.for_seconds), ("power", 1.0, 0.0))
        self.assertEqual(actions.needed_secrets([guard]), {"PDU_PASSWORD": ["rack"]})


if __name__ == "__main__":
    unittest.main()
