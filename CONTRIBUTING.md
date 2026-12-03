# Contributing to `codex-provider-runtime`

Contributions are welcome! Please keep changes focused, clean, and aligned with the project's core invariants:

1. **Zero persistent broker daemons**: preserve the single-machine zero-daemon experience and zero host-server injection boundary.
2. **Strict backward compatibility**: single-machine workflows must work unchanged without multi-node configuration.
3. **Cross-platform hygiene**: keep code working across Linux, macOS, and Windows (Python 3.11+, UTF-8 JSON I/O, no POSIX-only assumptions on Windows paths).
4. **Security first**: never bypass SSH host key verification, never interpolate user payloads into shell strings, and never log or transmit API credentials.

## Local Development & Testing

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[test]"
.venv/bin/pytest -q tests/test_config.py tests/test_mail.py tests/test_inbox_and_multi_wait.py tests/test_tasks.py tests/test_transport.py tests/test_install.py tests/test_multi_node.py
```

- When modifying `scripts/install.py` or `docs/`, verify `tests/test_install.py` passes and no private paths or credentials appear in tracked files.
- Keep `skills/*/SKILL.md` concise; place detailed setup or reference material in `docs/` so agents load it only on demand.
