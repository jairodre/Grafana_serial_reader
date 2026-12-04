# scripts/

Your own programs for guard actions of `type: command` in `config/readers.yaml`:

```yaml
actions:
  relay1_off:
    type: command
    run: [python, scripts/relay_off.py, "1"]   # paths are relative to the project folder
    timeout_seconds: 10
```

The action succeeds when the program exits with code 0; anything else is
reported as a failure in the reader log, the guard events file, and the
action's message. On Linux each reader runs in Docker: this folder is mounted
into the container read-only, and only Python and the reader's packages
(`app/reader/requirements.txt`) are available there.
