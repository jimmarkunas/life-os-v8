import ast
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from tests import test_brain_graph as made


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
class FakeReader:
    def __init__(self, *_args, **_kwargs):
        pass

    def _scope(self):
        return "test", ("Personal",)

    def may(self, _operation):
        return True


workspace_read.Reader = FakeReader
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
    def test_a_calendar_invite_alone_is_no_meeting(self):
        person, meeting = record("Person", "p1", "Example Person"), record("Meeting", "m1", "Synthetic meeting")
        company = record("Company", "c1", "Example Company", source="notion:target-companies")
        employment = link("WORKS_AT", person["id"], company["id"])
        for source, kinds in (("calendar:made-up", []), ("granola:made-up", ["connection"])):
            invite = link("ATTENDED", person["id"], meeting["id"], source=source)
            found = proactive.detect([person, company, meeting], [invite, employment], [WS], TODAY)
            self.assertEqual([row["kind"] for row in found], kinds)

    def test_connection_needs_confirmed_non_name_only_links(self):
        person = record("Person", "p1", "Example Person")
        company = record("Company", "c1", "Example Company", source="notion:target-companies")
        meeting = record("Meeting", "m1", "Synthetic meeting")
        attendance = link("ATTENDED", person["id"], meeting["id"], source="granola:made-up")
        employment = link("WORKS_AT", person["id"], company["id"])
        found = proactive.detect([person, company, meeting], [attendance, employment], [WS], TODAY)
        self.assertEqual([row["kind"] for row in found], ["connection"])

        name_only = {**attendance, "source": "granola:made-up-name-match"}
        found = proactive.detect([person, company, meeting], [name_only, employment], [WS], TODAY)
        self.assertEqual(found, [])

        inferred = {**attendance, "basis": "inferred"}
        found = proactive.detect([person, company, meeting], [inferred, employment], [WS], TODAY)
        self.assertEqual(found, [])

    def test_dated_ticket_of_own_work_is_skipped(self):
        repeated = signal("risk:owed-ticket", source="jira:jfm", ref="JFM-203", repeats=True, score=12)
        next_best = signal("neglected:after-owed-ticket", score=8)
        jira_owed = {"own_work": {"items": [{"key": "JFM-203", "text": "Synthetic ticket", "due": "2027-01-02"}]}}

        found = proactive.pick([repeated, next_best], TODAY, jira_owed["own_work"]["items"])
        self.assertEqual([row["key"] for row in found], ["neglected:after-owed-ticket"])
        self.assertEqual(proactive.pick([repeated], TODAY, jira_owed["own_work"]["items"]), [])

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

    def late(self, ident, due, direction="owed_by_jim", **item):
        kind = "ticket" if direction == "own_work" else "task"
        row = {"direction": direction, "kind": kind, "due": due, "date_source": ["Todoist"], "date_basis": "source",
               "key": None, "task_id": ident, "thread_id": None, "item": {"text": ident, "due": due, **item}}  # fmt: skip
        return proactive.late_signals([row], {"Todoist": "Dec 29, 2026"}, TODAY)[0]

    def briefing(self, found, late=(), answers=(), down=(), graph=True, stale=()):
        def rows(_host, _caller, _own):
            if not graph:
                raise OSError
            return [], [], {"Personal"}, dict(stale)

        def answered():
            if answers is None:
                raise OSError
            return {m.group(1).lower() for a in answers if (m := proactive.FEEDBACK.match(a))}

        host = types.SimpleNamespace(scope=lambda _caller: {"Personal"}, aura=lambda *_a, **_k: [], today=lambda: TODAY.isoformat())
        with mock.patch.object(proactive, "_brain_rows", side_effect=rows), mock.patch.object(proactive, "detect", return_value=found):
            return proactive.for_caller(None, answered, "client", TODAY, access=None, late=list(late), down=down,
                                        brain_host=host)

    def test_a_row_kept_from_an_earlier_load_raises_nothing_and_is_named_stale(self):
        kept = signal("goal:sail", source="jira:jfm", ref="JFM-1", score=9)
        answer = self.briefing([kept], stale={"jira:jfm": "2026-12-28"})
        self.assertEqual((answer["status"], answer["items"], answer["not_checked"]),
                         ("partial", [], ["jira:jfm (stale, last good load 2026-12-28)"]))

    def test_unknown_refresh_states_are_one_line_and_the_rows_stay(self):
        from brain import graph as brain_graph, states

        folder = tempfile.mkdtemp()
        path = Path(folder, Path(states.RESULT).name)
        now = datetime.now(timezone.utc).isoformat()
        good = {"state": "readable", "reason": None, "at": now, "good": now}
        entry = lambda source, **kept: json.dumps({states.mark(f"source:{source}"): {**good, **kept}})
        # seven sources in V8's own area, and one that only V7's holds: the refresh never records that one
        rows = [made.rec("Personal", "Task", f"t{n}", f"Task {n}", made.V8, source=f"made:s{n}") for n in range(1, 8)]
        rows.append(made.rec("Personal", "Task", "old", "Old task", source="todoist:made-up"))
        seven = "7 sources: made:s1, made:s2, made:s3, ..."
        table = (("no file", None, seven), ("broken", "{broken", seven), ("empty", "{}", seven), ("others only", entry("other"), seven),
                 ("a damaged entry", entry("made:s1", at="damaged"), seven), ("mixed", entry("made:s1"), "6 sources: made:s2, made:s3, made:s4, ..."))  # fmt: skip
        for case, held, unknown in table:
            path.unlink(missing_ok=True)
            if held is not None:
                path.write_text(held)
            brain_graph._CACHE.clear()
            with mock.patch.object(states, "RESULT", str(path)), mock.patch.object(made, "RECORDS", rows), \
                 mock.patch.object(made, "LINKS", []), mock.patch.object(workspace_read, "Reader", lambda *_a, **_k: FakeReader()):
                host = made.Host("Personal")
                found = brain_graph.brain_find(host, "caller", '{"kind": "Task"}')
                fresh = brain_graph.brain_map(host, "caller")["freshness"]
                briefing = proactive.for_caller(None, lambda: set(), proactive.BRIEFING, TODAY, access=None, brain_host=host)
                context = self.context(lambda client, today, **_: proactive.for_caller(
                    None, lambda: set(), client, today, access=None, brain_host=host), proactive.BRIEFING)
            line = f"refresh state unknown for {unknown}"
            self.assertEqual((len(found["rows"]), [n for n in found["not_recorded"] if "refresh" in n]), (8, [line]), case)
            self.assertEqual((fresh["stale"], fresh["not_recorded_by_refresh"]), ([line], "1 source: todoist:made-up"), case)
            self.assertEqual((briefing["not_checked"], context["not_checked"]), ([line], [line]), case)
        brain_graph._CACHE.clear()

    def context(self, signals, client):
        """jim_context's own `run` for the daily briefing: the reads beside the graph give nothing and work."""
        tree = ast.parse((SOURCE.parents[1] / "jim_context.py").read_text())
        body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
        ok = lambda *_: {"status": "ok", "source": "made up"}
        scope = {name: ok for name in ("_vision", "_pointers", "_people", "_todoist", "_followup", "_projects", "_jira_owed")}
        scope |= {"OPS": {"daily_briefing"}, "BRIEFING_PARTS": ("todoist", "followup", "projects", "jira_owed"), "CT": timezone.utc,
                  "datetime": datetime, "timezone": timezone, "time": time, "ThreadPoolExecutor": ThreadPoolExecutor,
                  "graph_proactive": proactive, "_commitment_answer": lambda *_: {"late": [], "overdue": {}},
                  "_briefing_input": lambda late, dated, today: ([], []), "_visible_source": lambda *_: None,
                  "JIRA_OWED_SHOWN": 30, "_ct": str}  # fmt: skip
        exec(compile(ast.Module(body=body, type_ignores=[]), "jim_context", "exec"), scope)
        return scope["run"]("daily_briefing", {}, {"signals": signals, "now": lambda: datetime(2026, 12, 29, tzinfo=timezone.utc)})

    def test_daily_briefing_uses_the_merged_brain_graph_and_names_a_failed_read(self):
        from brain import graph as brain_graph

        current = record("Task", "current", "Current JFM task", source="jira:jfm", status="To Do")
        stale = record("Task", "stale", "Old V7 JFM task", source="jira:jfm", status="To Do")
        rows_seen = []
        snapshot = types.SimpleNamespace(records={current["id"]: current}, links={}, stale={})
        host = types.SimpleNamespace(scope=lambda _caller: {"Personal"}, aura=lambda *_a, **_k: [],
                                     today=lambda: TODAY.isoformat())
        reader = FakeReader()
        with mock.patch.object(workspace_read, "Reader", lambda *_a, **_k: reader), \
             mock.patch.object(brain_graph, "_graph", return_value=snapshot), \
             mock.patch.object(proactive, "detect", side_effect=lambda nodes, links, scope, today: rows_seen.extend(nodes) or []):
            answer = proactive.for_caller(None, lambda: set(), "client", TODAY, access=None, brain_host=host)
        self.assertEqual([row["name"] for row in rows_seen], ["Current JFM task"])
        self.assertNotIn(stale["name"], [row["name"] for row in rows_seen])
        self.assertEqual((answer["status"], answer["not_checked"]), ("ok", []))
        with mock.patch.object(brain_graph, "_graph", side_effect=OSError("not read")):
            unread = proactive.for_caller(None, lambda: set(), proactive.BRIEFING, TODAY, access=None, brain_host=host)
        self.assertEqual(unread["status"], "partial")
        self.assertEqual(unread["not_checked"], [proactive.GRAPH])
        self.assertIn(proactive.GRAPH, unread["text"])

    def test_signal_records_use_the_shared_brain_resolver_before_the_briefing(self):
        from brain import text as brain_text

        task = record("Task", "SYN-7", "Synthetic task", source="jira:jfm", status="To Do", due="2026-12-30")
        candidate = signal(f"risk:{task['id']}", source="jira:jfm", ref="SYN-7", score=9)
        host = made.Host(tempfile.mkdtemp())

        def resolve(_host, _caller, passages, scope, _until, records=None):
            passages[0]["basis"] = "unknown"
            return [], [], []

        with mock.patch.object(brain_text, "_truth", side_effect=resolve), \
             mock.patch.object(proactive, "_brain_rows", return_value=([task], [], {WS}, {})), \
             mock.patch.object(proactive, "detect", return_value=[candidate]):
            answer = proactive.for_caller(None, lambda: set(), "client", TODAY, access=None, brain_host=host)
        self.assertEqual((answer["items"][0]["confirmed"], "owner was not established" in answer["items"][0]["why_now"]),
                         (False, True))

    def test_an_answer_holds_until_the_evidence_or_the_snooze_date_changes(self):
        item = self.late("t1", "2026-12-20")
        name = proactive.code(item)
        for line, shown in (
            (f"Dismissed briefing signal {name}", 0),
            (f"[decision] Wrong briefing signal {name}", 0),
            (f"Known briefing signal {name}", 0),
            (f"Snoozed briefing signal {name} until 2026-12-30", 0),
            (f"Snoozed briefing signal {name} until 2026-12-29", 1),
            (f"Snoozed briefing signal {name}", 1),
        ):
            self.assertEqual(len(self.briefing([], [item], [line])["items"]), shown, line)

    def test_a_material_change_brings_an_answered_item_back(self):
        pat = {"name": "Pat", "basis": "source"}
        answer = [f"Dismissed briefing signal {proactive.code(self.late('t1', '2026-12-20', party=pat))}"]
        same = self.late("t1", "2026-12-20", party=pat)
        self.assertEqual(self.briefing([], [same], answer)["items"], [])
        for changed in (
            self.late("t1", "2026-12-22", party=pat),
            self.late("t1", "2026-12-20", "owed_to_jim", party=pat),
            self.late("t1", "2026-12-20", party={"name": "Sam", "basis": "source"}),
            self.late("t1", "2026-12-20", party=pat, text="another promise"),
            self.late("t1", "2026-12-20", party=pat, text=None, words_revision="b"),
        ):
            self.assertEqual(len(self.briefing([], [changed], answer)["items"]), 1)

    def test_only_the_same_record_is_a_duplicate(self):
        row = {"direction": "owed_by_jim", "kind": "promise", "due": "2026-12-20", "date_source": ["Followup threads"],
               "date_basis": "source", "key": None, "task_id": None, "thread_id": "a" * 40, "item": {"due": "2026-12-20"}}  # fmt: skip
        item = proactive.late_signals([row], {}, TODAY)[0]
        stored = lambda ident: {**signal(f"promise:{WS}/Commitment:{ident}", source="followup:threads", repeats=True),
                                "kind": "promise", "due": "2026-12-20", "facts": ["due 2026-12-20", "by_jim"]}  # fmt: skip
        self.assertEqual(len(self.briefing([stored("a" * 16)], [item])["items"]), 1)
        self.assertEqual(len(self.briefing([stored("b" * 16)], [item])["items"]), 2)
        self.assertEqual(self.briefing([stored("b" * 16)], [], down=["Followup threads (followup_threads)"])["items"], [])
        waiting = proactive.late_signals([{**row, "waits": True}], {}, TODAY)
        self.assertEqual(self.briefing([stored("a" * 16)], waiting)["items"], [])

    def test_an_answered_item_does_not_return_through_the_graph_or_a_source_that_is_down(self):
        item = self.late("t1", "2026-12-20")
        twin = signal(f"risk:{WS}/Task:todoist-t1", repeats=True)
        answer = [f"Dismissed briefing signal {proactive.code(item)}"]
        self.assertEqual(self.briefing([twin], [item], answer)["items"], [])
        earlier_thread = {"due": "2026-12-18", "item": {"text": "t1", "due": "2026-12-20"}}
        row = {"direction": "owed_by_jim", "kind": "task", "date_source": ["Followup threads"], "date_basis": "guess",
               "key": None, "task_id": "t1", "thread_id": "th", **earlier_thread}  # fmt: skip
        self.assertEqual(proactive.code(proactive.late_signals([row], {}, TODAY)[0]), proactive.code(item))

    def test_the_briefing_login_reads_personal_and_no_memory_text(self):
        reader = proactive._Briefing()
        self.assertEqual(reader._scope()[1], ("Personal",))
        self.assertEqual([reader.may(tool) for tool in ("memory_recall", "graph_search", "jim_context")], [True, False, False])

    def test_at_most_three_with_one_own_ticket_and_every_down_source_named(self):
        late = [self.late(f"t{n}", f"2026-12-2{n}") for n in range(4)]
        own = [self.late(f"own{n}", "2026-12-28", "own_work") for n in range(2)]
        self.assertEqual(len(self.briefing([signal("neglected:a")], late + own)["items"]), 3)
        self.assertEqual(len(self.briefing([], own)["items"]), 1)
        got = self.briefing([], late[:1], down=["Todoist"], graph=False)
        self.assertEqual((got["status"], got["not_checked"], len(got["items"])), ("partial", [proactive.GRAPH, "Todoist"], 1))
        self.assertIn("Not checked", got["text"])
        self.assertIn(got["items"][0]["code"], got["text"])
        self.assertEqual(self.briefing([])["text"], "Nothing new: every source was read.")
        unread = self.briefing([signal("neglected:a")], answers=None)
        self.assertEqual((unread["status"], "items" in unread, unread["not_checked"]), ("unknown", False, [proactive.ANSWERS]))


if __name__ == "__main__":
    unittest.main()
