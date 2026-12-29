import importlib.util
import sys
import types
import unittest
from datetime import date
from pathlib import Path


_MODULES = (
    "lifeos",
    "lifeos.platform",
    "lifeos.platform.gate",
    "lifeos.platform.gate.mcp_access",
    "lifeos.platform.graph",
    "lifeos.platform.graph.graph_index",
    "lifeos.platform.graph.graph_life_key",
    "lifeos.platform.graph.graph_workspace",
    "lifeos.platform.graph.graph_workspace_read",
)
_PREVIOUS = {name: sys.modules.get(name) for name in _MODULES}


def module(name, **values):
    found = types.ModuleType(name)
    found.__dict__.update(values)
    found.__path__ = []
    sys.modules[name] = found
    return found


module("lifeos")
module("lifeos.platform")
gate = module("lifeos.platform.gate")
mcp_access = types.ModuleType("lifeos.platform.gate.mcp_access")
mcp_access.load = lambda: None
gate.mcp_access = mcp_access
sys.modules[mcp_access.__name__] = mcp_access
graph_package = module("lifeos.platform.graph")
graph_index = types.ModuleType("lifeos.platform.graph.graph_index")
graph_index.Refused = type("Refused", (Exception,), {})
graph_life_key = types.ModuleType("lifeos.platform.graph.graph_life_key")
graph_life_key.id_key = lambda kind, key: key
workspace = types.ModuleType("lifeos.platform.graph.graph_workspace")
workspace.G2_LIST = {}
workspace.UNKNOWN = "unknown"
workspace.NS_REAL = "real"
workspace_read = types.ModuleType("lifeos.platform.graph.graph_workspace_read")
workspace_read.TARGETS = {"notion:target-companies", "drive:target-companies"}
for child in (graph_index, graph_life_key, workspace, workspace_read):
    setattr(graph_package, child.__name__.rsplit(".", 1)[1], child)
    sys.modules[child.__name__] = child

SOURCE = Path(__file__).parents[1] / "gateway/files/lifeos/platform/graph/graph_proactive.py"
spec = importlib.util.spec_from_file_location("proactive_overlay", SOURCE)
proactive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proactive)
for name, previous in _PREVIOUS.items():
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous

TODAY = date(2026, 12, 29)
WS = "Personal"


def record(kind, key, name, **fields):
    return {
        "id": f"{WS}/{kind}:{key}",
        "ws": WS,
        "kind": kind,
        "key": key,
        "name": name,
        "source": "fixture:made-up",
        "source_version": "2026-12-20",
        "suppressed": False,
        **fields,
    }


def link(kind, src, dst, **fields):
    return {
        "type": kind,
        "src": src,
        "dst": dst,
        "ws": WS,
        "source": "fixture:made-up",
        "seen_on": "2026-12-20",
        "basis": "confirmed",
        "suppressed": False,
        **fields,
    }


def signal(key, *, source="fixture:made-up", ref="goal", repeats=False, score=8):
    return {
        "key": key,
        "kind": "risk" if repeats else "neglected",
        "title": key,
        "why_now": "synthetic record needs attention",
        "evidence": [{"source": source, "seen": "2026-12-20", "ref": ref}],
        "facts": [key],
        "due": "2027-01-02",
        "timing": "by 2027-01-02",
        "effort": "low (estimate)",
        "repeats": repeats,
        "workspaces": [WS],
        "confirmed": True,
        "next": "Review the synthetic record",
        "score": score,
    }


class ProactiveOverlay(unittest.TestCase):
    def test_connection_needs_confirmed_non_name_only_links(self):
        person = record("Person", "p1", "Example Person")
        company = record("Company", "c1", "Example Company", source="notion:target-companies")
        meeting = record("Meeting", "m1", "Synthetic meeting")
        attendance = link("ATTENDED", person["id"], meeting["id"])
        employment = link("WORKS_AT", person["id"], company["id"])
        found = proactive.detect([person, company, meeting], [attendance, employment], [WS], TODAY)
        self.assertEqual([row["kind"] for row in found], ["connection"])

        name_only = {**attendance, "source": "fixture-name-match"}
        found = proactive.detect([person, company, meeting], [name_only, employment], [WS], TODAY)
        self.assertEqual(found, [])

        inferred = {**attendance, "basis": "inferred"}
        found = proactive.detect([person, company, meeting], [inferred, employment], [WS], TODAY)
        self.assertEqual(found, [])

    def test_dated_ticket_in_jira_owed_by_jim_is_skipped(self):
        repeated = signal("risk:owed-ticket", source="jira:jfm", ref="JFM-203", repeats=True, score=12)
        next_best = signal("neglected:after-owed-ticket", score=8)
        jira_owed = {"owed_by_jim": {"items": [{"key": "JFM-203", "text": "Synthetic ticket", "due": "2027-01-02"}]}}

        found = proactive.pick([repeated, next_best], TODAY, jira_owed["owed_by_jim"]["items"])
        self.assertEqual([row["key"] for row in found], ["neglected:after-owed-ticket"])
        self.assertEqual(proactive.pick([repeated], TODAY, jira_owed["owed_by_jim"]["items"]), [])

    def test_dated_ticket_already_listed_is_skipped_for_the_next_signal(self):
        repeated = signal("risk:dated-ticket", source="jira:jfm", ref="JFM-202", repeats=True, score=12)
        next_best = signal("neglected:next-best", score=8)
        listed_projects = [{"key": "JFM-202", "summary": "Synthetic ticket", "due": "2027-01-02"}]

        found = proactive.pick([repeated, next_best], TODAY, listed_projects)
        self.assertEqual([row["key"] for row in found], ["neglected:next-best"])
        self.assertEqual(proactive.pick([repeated], TODAY, listed_projects), [])

        beyond_reverse_map = signal("risk:large-ticket", source="jira:jfm", ref="task", repeats=True, score=12)
        beyond_reverse_map["key"] = "risk:Personal/Task:" + graph_life_key.id_key("task", "JFM-6001")
        large_ticket = [{"key": "JFM-6001", "due": "2027-01-02"}]
        self.assertEqual(proactive.pick([beyond_reverse_map], TODAY, large_ticket), [])


if __name__ == "__main__":
    unittest.main()
