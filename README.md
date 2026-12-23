# LIFE OS V8

LIFE OS V8 is a connector and a small smoke service with scripts for testing and deployment.

## Repository contents

- `connector/agents.py` provides the V8 agent connector.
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
