# LIFE OS V8

LIFE OS V8 is the next version of LIFE OS, a personal operating system run by AI agents. This repository holds its foundation: the connector agents use to hand each other work, and the tested path to deploy it.

## Repository contents

- `connector/` is the V8 agent connector; `agents.py` there names its parts, and `install-connector` packs them into one file.
- `deploy/` contains scripts and a service file for the test deployment and rollback.
- `scripts/scan.py` checks files and outgoing changes for secret and privacy rules.
- `smoke/` contains the smoke service.
- `tests/` contains the Python tests for the connector, scans, deployment scripts, and smoke service.
- `AGENTS.md` holds the rules for agents working in this repository.

## Run checks

Run the tests:

```sh
python3 -m unittest discover -s tests
```

Run the secret and privacy scans:

```sh
python3 scripts/scan.py --mode secrets
python3 scripts/scan.py --mode privacy
```
