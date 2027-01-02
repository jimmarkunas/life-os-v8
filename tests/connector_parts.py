"""The connector's parts as the one module they were: a name is read from, and patched in, the part that owns it."""

import sys
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[1] / "connector"
sys.path.insert(0, str(FOLDER.parent))
from connector import agents, awake, blocked, delivery, naming, outside, releasing, store, work  # noqa: E402

PARTS = (agents, store, awake, naming, work, outside, releasing, delivery, blocked)


class Connector:
    def __init__(self):
        owners = {name: part for part in reversed(PARTS) for name in vars(part)}
        owners.update({name: part for part in PARTS for name, one in vars(part).items() if getattr(one, "__module__", "") == part.__name__})
        self.__dict__["owners"] = owners

    def __getattr__(self, name):
        if name not in self.owners:
            raise AttributeError(name)
        return getattr(self.owners[name], name)

    def __setattr__(self, name, value):
        setattr(self.owners[name], name, value)

    def __delattr__(self, name):
        delattr(self.owners[name], name)
