"""The signals answer the same after the trim: made-up records and items, the answers taken before the change
(tests/fixtures/signals_before.json). Set SIGNALS_WRITE=1 to write the file again."""

import json
import os
import unittest
from datetime import date, timedelta
from pathlib import Path

from tests.test_proactive_overlay import TODAY, WS, link, proactive, record

GOLDEN = Path(__file__).parent / "fixtures" / "signals_before.json"


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


def world():
    rec = []
    lnk = []
    person = record("Person", "p1", "Pat Example")
    company = record("Company", "c1", "Example Company", source="notion:target-companies")
    meeting = record("Meeting", "m1", "Synthetic meeting")
    other = record("Person", "p2", "Sam Other")
    rec += [person, other, company, meeting]
    lnk += [
        link("ATTENDED", person["id"], meeting["id"], source="granola:made-up"),
        link("WORKS_AT", person["id"], company["id"]),
    ]
    for n, (owed, offset, basis) in enumerate(
        [("by_jim", -3, "source"), ("to_jim", 2, "guess"), ("by_jim", 20, "source"), ("by_jim", -40, "source")]
    ):
        c = record("Commitment", f"c{n}", f"Commitment {n}", status="open", owed=owed, due=day(offset), due_basis=basis)
        rec.append(c)
        if n == 0:
            lnk.append(link("OWES", c["id"], other["id"], basis="inferred"))
    goal = record("Goal", "g1", "Ship it", quarter="goals-2026-q4", status="open")
    twin = record("Project", "pr1", "Ship it", due=day(10))
    lone = record("Goal", "g2", "Other goal", quarter="goals-2027-q4", status="open")
    proj = record("Project", "pr2", "Real project", due=day(30))
    task = record("Task", "t1", "Write it", status="open", due=day(-2))
    soon = record("Task", "t2", "Send it", status="open", due=day(5))
    done = record("Task", "t3", "Done already", status="done", due=day(-9))
    rec += [goal, twin, lone, proj, task, soon, done]
    lnk += [
        link("PART_OF", task["id"], proj["id"]),
        link("PART_OF", soon["id"], proj["id"]),
        link("SUPPORTS", proj["id"], lone["id"]),
    ]
    return rec, lnk


def late_rows():
    def row(direction, ident, offset, kind="task", basis="source", **item):
        key = ident if kind == "ticket" else None
        return {
            "direction": direction,
            "kind": kind,
            "due": day(offset),
            "date_source": ["Todoist"],
            "date_basis": basis,
            "key": key,
            "task_id": None if kind != "task" else ident,
            "thread_id": ident if kind == "promise" else None,
            "waits": item.pop("waits", False),
            "item": {"text": ident, "due": day(offset), **item},
        }

    return [
        row("owed_by_jim", "t-a", -1, party={"name": "Pat", "basis": "source"}),
        row("owed_to_jim", "t-b", -20, basis="guess"),
        row("own_work", "JFM-9", -4, kind="ticket"),
        row("owed_by_jim", "th-1", -2, kind="promise", party={"name": "Lee", "basis": "guess"}, waits=True),
        row("owed_by_jim", "t-c", -9, thread_id=None),
    ]


def plain(value):
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(plain(v) for v in value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def answers():
    rec, lnk = world()
    found = proactive.detect(rec, lnk, [WS], TODAY)
    late = proactive.late_signals(late_rows(), {"Todoist": "Dec 29, 2026"}, TODAY)
    projects = [{"key": "JFM-9", "due": day(-4)}]
    picks = {
        "none": proactive.pick([], TODAY),
        "found": proactive.pick(found, TODAY),
        "found_late": proactive.pick(found, TODAY, late=late),
        "listed": proactive.pick(found, TODAY, projects=projects, late=late),
        "gone": proactive.pick(found, TODAY, late=late, gone={proactive.code(found[0])} if found else set()),
    }
    return plain(
        {
            "detect": found,
            "late": late,
            "picks": picks,
            "codes": [proactive.code(s) for s in [*found, *late]],
            "text": proactive.text(picks["found_late"], ["Todoist"]),
            "text_quiet": proactive.text([], []),
            "ranks": [proactive._due_rank({"due": day(n)}, TODAY) for n in (-40, -8, -7, -1, 0, 7, 8, 30, 31)]
            + [proactive._due_rank({}, TODAY)],
            "quiet": proactive.quiet(["sig-a", f"sig-b until {day(3)}", f"sig-c until {day(-3)}"], TODAY),
        }
    )


class SignalsSame(unittest.TestCase):
    def test_same_answers_as_before_the_trim(self):
        got = answers()
        if os.environ.get("SIGNALS_WRITE"):
            GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        self.assertTrue(got["detect"] and got["late"] and got["picks"]["found_late"])
        kinds = {s["kind"] for s in got["detect"]}
        self.assertEqual(kinds, {"promise", "risk", "neglected", "connection"})
        self.assertEqual(got, json.loads(GOLDEN.read_text()))


if __name__ == "__main__":
    unittest.main()
