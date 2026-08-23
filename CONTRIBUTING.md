# Contributing

Automation Control sits on an operator/control boundary. Prefer small,
reviewable changes with explicit event, failure and permission behavior.

## Setup and validation

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
./test_all.sh
```

Use `./test_all.sh --browser` for the complete Chromium workflow.

## Project rules

- No classes, decorators, Python lambdas or JavaScript arrow functions.
- Use `functools.partial()` or explicit functional binding.
- Keep event transport, entity identity and command correlation generic.
- Preserve read-only fencing, backpressure and critical-frame behavior.
- Add tests for normal, rejection, reconnect and recovery paths.
- Never include tokens, certificates, live plant data or controller addresses.
- Document metric/performance claims with reproducible conditions.

## Pull request checklist

- [ ] Scope, operator outcome and affected boundary are explained.
- [ ] Tests cover success and failure behavior.
- [ ] `./test_all.sh` passes on Linux.
- [ ] Browser behavior is verified when UI code changes.
- [ ] No secrets, runtime snapshots, logs or plant data are included.
- [ ] Documentation and changelog are current.

Contributions are submitted under GPL-3.0-only. Discuss substantial work with
the maintainer before investing heavily, particularly where separate
commercial licensing may require a written contribution agreement.
