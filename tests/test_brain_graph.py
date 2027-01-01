import json
import threading
import contextlib
import tempfile
import unittest
from unittest import mock

from brain import contract as c
from brain import graph, server, states

TODAY = "2026-12-29"


def rec(ws, kind, key, name, area=c.AREA_V7, **fields):
    row = {"ns": area, "id": f"{ws}/{kind}:{key}", "kind": kind, "ws": ws, "key": key, "name": name}
    return {**row, "source": "fixture:made-up", "source_version": "2026-12-20", "suppressed": False, **fields}


def link(kind, src, dst, area=c.AREA_V7, **fields):
    ws, rid = src.split("/")[0], f"{src.split('/')[0]}/{kind}|{src}|{dst}|{area}"
    row = {"ns": area, "id": rid, "ws": ws, "source": "fixture:made-up", "seen_on": "2026-12-21", "true_until": "unknown"}
    return {"type": kind, "src": src, "dst": dst, "p": {**row, "basis": "confirmed", "suppressed": False, **fields}}


P, B, T, V8 = "Personal", "Bytalos", "TGP", c.AREA_V8
RECORDS = [
    rec(P, "Person", "ann", "Ann Example"), rec(P, "Person", "bo", "Bo Sample"), rec(P, "Person", "cy", "Cy Nobody"),
    rec(P, "Company", "acme", "Acme Boats", visa_route="Skilled, Startup", search_tier="Tier 1"),
    rec(P, "Company", "acme", "Acme Boats", V8, search_tier="Tier 2", markets=["North"]),
    rec(P, "Company", "zed", "Zed Kites", search_tier="unknown"), rec(P, "Industry", "fin", "Fintech"),
    rec(P, "Goal", "sail", "Learn to Sail", quarter="2027-Q1"),
    rec(P, "Task", "knots", "Tie knots", due="2027-01-10"), rec(P, "Task", "boat", "Rent a boat", due="2027-01-05"),
    rec(P, "Task", "hat", "Buy a hat"), rec(P, "Skill", "tie", "Tying", claimed="yes"),
    rec(B, "Task", "plan", "Write the plan", due="2027-01-01"), rec(T, "Person", "sec", "Secret Client", V8),
]  # fmt: skip
ACME, ZED, SAIL = f"{P}/Company:acme", f"{P}/Company:zed", f"{P}/Goal:sail"
LINKS = [
    link("WORKS_AT", f"{P}/Person:ann", ACME, basis="inferred"), link("WORKS_AT", f"{P}/Person:bo", ZED, V8),
    link("IN_INDUSTRY", ACME, f"{P}/Industry:fin", V8),
    *(link("PART_OF", f"{P}/Task:{k}", SAIL) for k in ("knots", "boat", "hat")),
]  # fmt: skip
RECORDS += [rec(P, "Person", "bo", "Bo Sample", V8), rec(P, "Company", "zed", "Zed Kites", V8)]
RECORDS += [rec(P, "Industry", "fin", "Fintech", V8)]


class Host:
    def __init__(self, *scope):
        self.scopes, self.load, self.reads = [scope], 1, []

    def scope(self, caller):
        return frozenset(self.scopes.pop(0) if len(self.scopes) > 1 else self.scopes[0])

    def today(self):
        return TODAY

    def aura(self, statement, **p):
        assert statement in c.STATEMENTS
        self.reads.append((statement, p.get("ws")))
        if statement == c.READ_LOAD:
            return [{"ns": area, "load": self.load} for area in p["ns"]]
        rows = [{"p": r} for r in RECORDS] if statement == c.READ_RECORDS else LINKS
        rows = [r for r in rows if (r["p"]["ns"], r["p"]["ws"]) == (p["ns"], p["ws"]) and r["p"]["id"] > p["after"]]
        return sorted(rows, key=lambda r: r["p"]["id"])[: p["limit"]]


class Graph(unittest.TestCase):
    def setUp(self):
        graph._CACHE.clear()
        folder = tempfile.mkdtemp()  # a refresh that ran and left a result
        states.write({"notiondb:made-up": ("readable", None)}, folder)
        patch = mock.patch.object(states, "RESULT", f"{folder}/{states.RESULT.rsplit('/', 1)[1]}")
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, graph, "PAGE", graph.PAGE)
        graph.PAGE = 2  # every read takes several pages

    def ask(self, host=None, **query):
        return graph.brain_find(host or Host(P, B), "caller", json.dumps(query))

    def names(self, **query):
        return [r["name"] for r in self.ask(**query)["rows"]]

    def test_the_most_linked_come_first_with_their_number(self):
        extra = [link("WORKS_AT", f"{P}/Person:{x}", ACME) for x in ("cy", *(f"n{n}" for n in range(10)))]
        extra += [link("WORKS_AT", f"{P}/Person:n{n}", ZED) for n in range(8)]
        people = [rec(P, "Person", f"n{n}", f"N {n}") for n in range(10)]
        with mock.patch(f"{__name__}.LINKS", LINKS + extra), mock.patch(f"{__name__}.RECORDS", RECORDS + people):
            got = self.ask(kind="Company", links=[{"link": "WORKS_AT", "dir": "in", "to": {"kind": "Person"}}], sort=["links", "desc"])
        self.assertEqual([(r["key"], r["links"]) for r in got["rows"]], [("acme", 12), ("zed", 9)])

    def test_a_contact_at_a_target_company_is_found_under_its_other_names(self):
        rows = [rec(P, "Company", "kl", "Kitely Analytics Limited", V8, markets=["North"]), rec(P, "Company", "k", "Kitely"),
                rec(P, "Company", "ml", "Made Up Ltd (T/A Popkite)", V8, markets=["North"]), rec(P, "Company", "m", "Popkite"),
                rec(P, "Company", "sl", "Stream Labs Ltd", V8, markets=["North"]), rec(P, "Company", "s", "Stream"),
                rec(P, "Company", "s2", "Stream Boats"), rec(P, "Company", "u1", "Alpha Ltd (UK)", V8, markets=["North"]),
                rec(P, "Company", "u", "Beta Ltd (UK)"), {**rec(P, "Company", "nn", "", V8, markets=["North"])}, *(rec(P, "Person", x, f"P {x}") for x in "kmsu")]  # fmt: skip
        links = [link("WORKS_AT", f"{P}/Person:{x}", f"{P}/Company:{x}") for x in "kmsu"]
        with mock.patch(f"{__name__}.RECORDS", RECORDS + rows), mock.patch(f"{__name__}.LINKS", LINKS + links):
            got = self.ask(kind="Person", links=[{"link": "WORKS_AT", "dir": "out", "to": {"kind": "Company", "where": [["markets", "has", "North"]]}}])
        self.assertEqual({r["key"]: r["via"][0]["basis"] for r in got["rows"]}, {"ann": "inferred", "k": "inferred", "m": "confirmed"})

    def test_a_person_shows_title_and_day_of_the_export_and_nobody_new_appears(self):
        more = {"job_title": "Sailor at Acme Boats", "connected_on": "2024-03-01", "source": "linkedin:export"}
        rows = [{k: v for k, v in rec(P, "Person", key, "", V8, **more).items() if k != "name"} for key in ("ann", "left-out")]
        with mock.patch(f"{__name__}.RECORDS", RECORDS + rows):
            got = self.ask(kind="Company", where=[["name", "is", "Acme Boats"]], links=[{"link": "WORKS_AT", "dir": "in", "to": {"kind": "Person"}}])
            self.assertEqual(self.ask(kind="Person", where=[["connected_on", "before", "2025-01-01"]])["total"], 1)
        shown = got["rows"][0]["via"][0]["record"]
        self.assertEqual(({k: shown[k] for k in more}, shown["name"]), (more, "Ann Example"))

    def test_another_workspace_leaves_no_trace(self):
        host = Host(P, B, T)
        self.assertEqual(self.ask(host, kind="Person")["total"], 4)
        host.scopes = [(P,)]  # the cache now holds TGP, this caller may not see it
        answers = [self.ask(host, kind="Person"), graph.brain_map(host, "caller")]
        answers.append(self.ask(host, kind="Person", where=[["ws", "is", T]]))
        self.assertEqual((answers[0]["total"], answers[2]["total"], answers[2]["not_recorded"]), (3, 0, []))
        self.assertFalse([w for w in ("Secret", T, B) if w in json.dumps(answers)])
        self.assertEqual({ws for _, ws in host.reads[-3:]}, {None})  # only the load number was read again
        for scopes in ([()], [(P, B), (P,)]):  # no right, and a right that ends while the answer is made
            host.scopes = scopes
            with self.assertRaises(c.Refused) as no:
                self.ask(host, kind="Task")
            self.assertEqual(no.exception.reason, "NOT_ALLOWED")

    def test_cache_is_renewed_by_a_new_load_and_errors_say_nothing(self):
        host = Host(P)
        self.ask(host, kind="Task")
        count = len(host.reads)
        self.ask(host, kind="Task")
        self.assertEqual(len(host.reads), count + 1)
        host.load = 2
        self.ask(host, kind="Task")
        self.assertGreater(len(host.reads), count + 5)
        for error, reason in ((RuntimeError("Secret"), "SOURCE_UNAVAILABLE"), (TimeoutError("Secret"), "TIMEOUT")):
            host.aura = mock.Mock(side_effect=error)
            with self.assertRaises(c.Refused) as no:
                self.ask(host, kind="Task")
            self.assertEqual((no.exception.reason, "Secret" in str(vars(no.exception))), (reason, False))
        host.aura = lambda *a, **k: []
        with self.assertRaises(c.Refused) as no:
            self.ask(host, kind="Task")
        self.assertEqual(no.exception.reason, "NOT_LOADED")

    def test_two_areas_are_one_and_links_are_followed(self):
        answer = self.ask(
            kind="Person",
            links=[{"link": "WORKS_AT", "dir": "out", "to": {
                "kind": "Company", "where": [["visa_route", "has", "startup"], ["search_tier", "is", ["tier 2"]]],
                "links": [{"link": "IN_INDUSTRY", "dir": "out", "to": {"kind": "Industry"}}]}}],
        )  # fmt: skip
        via = answer["rows"][0]["via"][0]
        self.assertEqual((answer["total"], via["basis"], via["record"]["markets"]), (1, "inferred", ["North"]))
        self.assertEqual(via["record"]["via"][0]["record"]["name"], "Fintech")
        self.assertIn("1 other Company records have no search_tier, so they could not be judged", answer["not_recorded"])
        works = {"link": "WORKS_AT", "dir": "in", "to": {"kind": "Person", "where": [["name", "contains", "bo "]]}}
        self.assertEqual(self.names(kind="Company", links=[works]), ["Zed Kites"])
        self.assertEqual(self.names(kind="Company", links=[{**works, "none": True}]), ["Acme Boats"])
        self.assertIn("no company for 1 of 3 people", self.ask(kind="Person")["not_recorded"])

    def test_filters_sort_count_and_what_is_missing(self):
        answer = self.ask(kind="Task", sort=["due", "desc"], limit=2)
        self.assertEqual([r["name"] for r in answer["rows"]], ["Tie knots", "Rent a boat"])
        self.assertEqual((answer["total"], answer["as_of"]), (4, "2026-12-21"))
        self.assertIn("1 of 4 Task records have no due", answer["not_recorded"])
        for op, value, expected in (
            ("before", "2027-01-05", ["Rent a boat", "Write the plan"]), ("after", "today+12", ["Tie knots"]),
            ("missing", None, ["Buy a hat"]), ("not", "2027-01-10", ["Rent a boat", "Write the plan"]),
        ):  # fmt: skip
            self.assertEqual(self.names(kind="Task", where=[["due", op, value]]), expected)
        counted = self.ask(kind="Task", count=True, by="ws")
        self.assertEqual((counted["rows"], counted["groups"]), ([], {P: 3, B: 1}))
        self.assertEqual(self.ask(kind="Place")["status"], "empty")

    def test_the_shape_of_the_graph(self):
        hubs = self.ask(kind="Goal", analyze="hubs")
        self.assertEqual([(r["links"], r["by_link"], r["inferred"], r["source"]) for r in hubs["rows"]], [(3, {"PART_OF": 3}, {}, "fixture:made-up")])
        self.assertIn("a number counts the links that are recorded: few links can mean not recorded, not unimportant", hubs["not_recorded"])
        alone = self.ask(kind="Person", analyze="alone")
        self.assertEqual(([r["name"] for r in alone["rows"]], alone["total"]), (["Cy Nobody"], 1))
        self.assertEqual(self.ask(kind="Person", analyze="alone", where=[["name", "contains", "ann"]])["status"], "empty")
        self.assertEqual(self.ask(kind="Goal", analyze="bridges")["total"], 0)  # it holds single tasks only, no groups
        more = [link("KNOWS", f"{P}/Person:bo", f"{P}/Person:cy"), link("IN_INDUSTRY", ZED, f"{P}/Industry:fin", V8, true_until="2020-01-01")]
        graph._CACHE.clear()
        with mock.patch(f"{__name__}.LINKS", LINKS + more):
            rows = self.ask(kind="Company", analyze="bridges")["rows"]
            path = self.ask(analyze="path", **{"from": f"{P}/Person:ann", "to": f"{P}/Person:cy"})
        self.assertEqual([(r["key"], r["cut_off"], [g["records"] for g in r["groups"]]) for r in rows], [("zed", 2, [3, 2])])
        self.assertEqual([(g["link"], g["basis"], g["record"]["name"]) for g in rows[0]["groups"]], [("IN_INDUSTRY", "confirmed", "Fintech"), ("WORKS_AT", "confirmed", "Bo Sample")])
        row, chain = path["rows"][0], []
        while "via" in row:
            chain.append(tuple(row["via"][0][k] for k in ("link", "dir", "basis", "source", "seen_on")))
            row = row["via"][0]["record"]
        self.assertEqual([step[:3] for step in chain], [("WORKS_AT", "out", "inferred"), ("IN_INDUSTRY", "out", "confirmed"),
                         ("IN_INDUSTRY", "in", "confirmed"), ("WORKS_AT", "in", "confirmed"), ("KNOWS", "out", "confirmed")])  # fmt: skip
        self.assertEqual((row["name"], {step[3:] for step in chain}), ("Cy Nobody", {("fixture:made-up", "2026-12-21")}))
        self.assertTrue({"1 of the 5 links of this chain are ended", "1 of the 5 links of this chain are only inferred"} <= set(path["not_recorded"]))
        self.assertEqual(self.ask(analyze="path", **{"from": f"{P}/Person:ann", "to": SAIL})["status"], "empty")

    def test_a_company_of_two_names_is_one_in_the_shape(self):
        rows = [rec(P, "Company", "kl", "Kitely Analytics Limited", V8, markets=["North"]), rec(P, "Company", "k", "Kitely"),
                *(rec(P, "Person", x, f"P {x}") for x in "pqrs")]  # fmt: skip
        links = [*(link("WORKS_AT", f"{P}/Person:{x}", f"{P}/Company:k") for x in "pr"), link("KNOWS", f"{P}/Person:p", f"{P}/Person:q"), link("KNOWS", f"{P}/Person:r", f"{P}/Person:s")]
        with mock.patch(f"{__name__}.RECORDS", rows), mock.patch(f"{__name__}.LINKS", links):
            bridge = self.ask(kind="Company", analyze="bridges")["rows"]
            people = self.ask(kind="Person", analyze="hubs")["rows"]
        self.assertEqual([(r["key"], r["group_count"], r["groups"][0]["basis"]) for r in bridge], [("kl", 2, "inferred")])
        self.assertEqual({r["key"]: r["links"] for r in people}, {"p": 2, "q": 1, "r": 2, "s": 1})

    def test_a_path_from_a_company_that_is_only_likely_the_same_is_inferred(self):
        likely, sure, fin = f"{P}/Company:k", f"{P}/Company:kl", f"{P}/Industry:fin"
        rows = [rec(P, "Company", "kl", "Kitely Analytics Limited", V8, markets=["North"]), rec(P, "Company", "k", "Kitely"), rec(P, "Industry", "fin", "Fintech", V8)]
        with mock.patch(f"{__name__}.RECORDS", rows), mock.patch(f"{__name__}.LINKS", [link("IN_INDUSTRY", sure, fin, V8)]):
            for start, end, basis, unsure in ((likely, fin, "inferred", "from"), (fin, likely, "inferred", "to"), (sure, fin, "confirmed", None)):
                got = self.ask(analyze="path", **{"from": start, "to": end})
                self.assertEqual(got["rows"][0]["via"][0]["basis"], basis)
                note = f"the company given as {unsure} is only likely the same as the one shown"
                self.assertEqual([n for n in got["not_recorded"] if "only likely" in n], [note] * bool(unsure))
            self.assertIn("both ids are likely the same company under two names", self.ask(analyze="path", **{"from": likely, "to": sure})["not_recorded"])

    def test_a_hidden_workspace_changes_no_number_and_no_path(self):
        ann, sec = f"{P}/Person:ann", f"{T}/Person:sec"
        asks = [{"kind": k, "analyze": a} for a in ("hubs", "bridges", "alone") for k in ("Person", "Company", "Goal")]
        asks += [{"analyze": "path", "from": ann, "to": to} for to in (f"{P}/Industry:fin", sec, f"{T}/Person:none")]
        hidden = [rec(T, "Company", "acme", "Acme Boats", V8, markets=["North"]), rec(T, "Person", "ann", "Ann Example", V8), rec(T, "Industry", "fin", "Fintech", V8)]
        ties = [link("WORKS_AT", x, f"{T}/Company:acme", V8) for x in (sec, f"{T}/Person:ann")] + [link("IN_INDUSTRY", f"{T}/Company:acme", f"{T}/Industry:fin", V8)]
        with mock.patch(f"{__name__}.RECORDS", RECORDS + hidden), mock.patch(f"{__name__}.LINKS", LINKS + ties):
            host = Host(P, B, T)
            seen = [self.ask(host, **a) for a in asks]  # all three are held in the cache now
            host.scopes = [(P, B)]
            got = [self.ask(host, **a) for a in asks]
        graph._CACHE.clear()
        with mock.patch(f"{__name__}.RECORDS", [r for r in RECORDS if r["ws"] != T]):
            self.assertEqual(got, [self.ask(Host(P, B), **a) for a in asks])
        self.assertNotEqual(seen, got)
        self.assertEqual(got[-1], got[-2])  # a hidden id is as unknown as one that does not exist

    def test_an_analysis_that_is_late_is_refused(self):
        with mock.patch.object(graph, "SECONDS", -1):
            for ask in ({"kind": "Task", "analyze": "hubs"}, {"analyze": "path", "from": ACME, "to": ZED}):
                self.assertEqual(self.refused(json.dumps(ask)).reason, "TIMEOUT")
            self.assertEqual(self.ask(kind="Task")["total"], 4)

    def test_the_seconds_cover_the_analysis_and_not_the_read(self):
        now, read, net, hubs = [0], Host.aura, graph._Net, json.dumps({"kind": "Task", "analyze": "hubs"})

        def late(run):
            def wrapped(*a, **p):
                now[0] += 60
                return run(*a, **p)

            return wrapped

        with mock.patch.object(graph.time, "monotonic", lambda: now[0]), mock.patch.object(Host, "aura", late(read)):
            self.assertEqual(self.ask(kind="Task", analyze="hubs")["status"], "ok")
            with mock.patch.object(graph, "_Net", late(net)):
                self.assertEqual(self.refused(hubs).reason, "TIMEOUT")

    @contextlib.contextmanager
    def taken(self):
        """Every part's lock held by another, and no time to wait for one."""
        locks = [graph._READING.setdefault((area, ws), threading.Lock()) for area in c.AREAS for ws in c.WORKSPACES]
        for lock in locks:
            lock.acquire()
        try:
            with mock.patch.object(graph, "WAIT", 0):
                yield
        finally:
            for lock in locks:
                lock.release()

    def test_a_held_graph_is_served_while_the_lock_is_taken(self):
        self.ask(kind="Task")
        with self.taken():
            self.assertEqual(self.ask(kind="Task")["total"], 4)

    def test_a_call_that_waits_too_long_for_the_lock_gives_up(self):
        with self.taken():
            self.assertEqual(self.refused(json.dumps({"kind": "Task"})).reason, "TIMEOUT")

    def test_a_warmed_graph_is_served_without_a_read_and_only_to_a_caller_with_the_right(self):
        host = Host(P, B)
        graph.warm(host, lambda: {P, B})
        self.assertEqual({ws for _, ws in host.reads if ws}, {P, B})  # a workspace that was not given is never read
        host.reads.clear()
        with self.taken():
            self.assertEqual(self.ask(host, kind="Task")["total"], 4)
        self.assertEqual({statement for statement, _ in host.reads}, {c.READ_LOAD})
        with self.assertRaises(c.Refused):
            graph.brain_find(Host(), "nobody", json.dumps({"kind": "Task"}))

    def test_a_workspace_that_fails_in_the_warm_up_loses_no_other(self):
        host = Host(P, B)
        answered = host.aura

        def aura(statement, **p):
            if p.get("ws") == B:
                raise TimeoutError
            return answered(statement, **p)

        host.aura = aura
        with self.assertRaises(c.Refused):
            graph.warm(host, lambda: {P, B})
        host = Host(P)
        with self.taken():
            self.assertTrue(self.ask(host, kind="Task")["total"])
        self.assertEqual({statement for statement, _ in host.reads}, {c.READ_LOAD})

    def test_a_right_withdrawn_while_the_warm_up_reads_stops_that_part_and_keeps_none_of_it(self):
        host, held = Host(P, B), {P, B}
        answered = host.aura

        def aura(statement, **p):
            if p.get("ws") == B:
                held.discard(B)  # withdrawn while its first page is read
            return answered(statement, **p)

        host.aura = aura
        with self.assertRaises(c.Refused):
            graph.warm(host, lambda: set(held))
        self.assertEqual(sum(ws == B for _, ws in host.reads), 1)
        self.assertEqual({ws for _, ws in graph._CACHE}, {P})

    def test_a_record_with_too_many_links_says_so(self):
        tasks = [rec(P, "Task", f"t{n:03}", "A made-up task " * 5, due="2027-01-10") for n in range(200)]
        links = [link("PART_OF", t["id"], SAIL) for t in tasks]
        with mock.patch.dict(globals(), RECORDS=[*RECORDS, *tasks], LINKS=links):
            step = {"link": "PART_OF", "dir": "in", "to": {"kind": "Task"}}
            answer = self.ask(kind="Goal", links=[step])
        self.assertEqual(len(answer["rows"][0]["via"]), graph.SHOWN)
        self.assertIn("50 links are left out for length: ask for fewer records", answer["not_recorded"])
        self.assertLess(len(json.dumps(answer)), 60000)  # server.MAX_REPLY: above it, the only row would be dropped

    def test_only_the_exact_form_is_accepted(self):
        deep = {"kind": "Person"}
        for _ in range(c.MAX_DEPTH + 1):
            deep = {"kind": "Person", "links": [{"link": "KNOWS", "dir": "out", "to": deep}]}
        works = {"link": "WORKS_AT", "dir": "out", "to": {"kind": "Company"}}
        for code, query in (
            ("UNKNOWN_KIND", {"kind": "Robot"}), ("UNKNOWN_FIELD", {"kind": "Task", "where": [["Hidden", "is", "x"]]}),
            ("UNKNOWN_FIELD", {"kind": "Task", "by": "day"}), ("TOO_DEEP", deep),
            ("UNKNOWN_LINK", {"kind": "Task", "links": [{**works, "link": "MAY_RELATE_TO"}]}),
            ("BAD_QUERY", {"kind": "Person", "links": [{**works, "dir": "in"}]}),  # no such link can exist
            ("BAD_QUERY", {"kind": "Person", "links": [{**works, "to": {"kind": "Company", "limit": 1}}]}),
            ("BAD_QUERY", {"kind": "Task", "limit": True}), ("BAD_QUERY", {"kind": "Task", "limit": 101}),
            ("BAD_QUERY", {"kind": "Task", "where": [["due", "before", "Hidden"]]}), ("BAD_QUERY", ["Task"]),
            *(("BAD_QUERY", {"kind": "Task", "analyze": "hubs", **more}) for more in ({"sort": ["name", "asc"]}, {"count": True}, {"by": "ws"}, {"analyze": "x"})),
            ("BAD_QUERY", {"analyze": "path", "from": ACME}), ("BAD_QUERY", {"analyze": "path", "from": ACME, "to": ACME}),
            ("BAD_QUERY", {"kind": "Task", "where": [["name", "has", "x"]]}), ("BAD_QUERY", {"kind": "Task", "x": 1}),
        ):  # fmt: skip
            host = Host(P)
            with self.subTest(query), self.assertRaises(c.Refused) as no:
                graph.brain_find(host, "caller", json.dumps(query))
            self.assertEqual((no.exception.reason, host.reads), (code, []))
            self.assertNotIn("Hidden", str(no.exception.detail))
        self.assertIn("ticket", self.refused('{"kind": "Task", "sort": ["x", "asc"]}').detail["allowed"])
        for text in ("who do I know", '{"kind": "Task", "kind": "Goal"}', "[" * 9999):
            self.assertEqual(self.refused(text).reason, "BAD_QUERY")

    def refused(self, text):
        with self.assertRaises(c.Refused) as no:
            graph.brain_find(Host(P), "caller", text)
        return no.exception

    def test_map(self):
        shown = graph.brain_map(Host(P, B), "caller")
        self.assertEqual(shown["kinds"]["Task"]["count"], {P: 3, B: 1})
        self.assertEqual(shown["kinds"]["Company"]["fields"]["search_tier"], {"recorded": 1, "values": ["Tier 2"]})
        self.assertEqual((shown["links"]["PART_OF"]["count"], shown["refs"]), (3, c.REFS))
        totals = [graph.brain_find(Host(P), "caller", q)["total"] for q in shown["how_to_ask"]["examples"].values()]
        self.assertEqual(totals, [0, 2, 2, 1])

    def test_the_answer_rule_is_in_the_map_once_and_as_a_line_beside_found_records(self):
        ask = lambda op, **args: server.run(op, {**args, "_client": "caller"}, {"host": Host(P)})
        self.assertEqual(json.dumps(ask("brain_map")).count(c.ADVISE), 1)
        self.assertEqual(ask("brain_find", query='{"kind": "Task"}')["advise"], c.ADVISE_LINE)


    def test_owner_wins_over_a_newer_other_area_value_and_keeps_its_provenance(self):
        rid = f"{P}/Task:fixture"
        other = {"id": rid, "kind": "Task", "ws": P, "key": "fixture", "source": "todoist:personal",
                 "source_version": "2026-12-29", "status": "Done"}
        owner = {**other, "source": "jira:project LOS8", "source_version": "2026-12-20", "status": "To Do"}
        combined = graph._Graph([(c.AREA_V7, {rid: other}, {}), (c.AREA_V8, {rid: owner}, {})], [])
        self.assertEqual((combined.records[rid]["status"], combined.records[rid]["source"],
                          combined.records[rid]["source_version"]), ("To Do", "jira:project LOS8", "2026-12-20"))
        self.assertEqual(combined.records[rid]["conflicts"], [
            {"field": "status", "value": "Done", "source": "todoist:personal", "date": "2026-12-29"}
        ])

    def served(self, **query):
        return server.run("brain_find", {"_client": "caller", "query": json.dumps(query)}, {"host": Host(P, B)})

    def test_an_inferred_link_is_never_a_confirmed_claim(self):
        works = {"link": "WORKS_AT", "dir": "out", "to": {"kind": "Company"}}
        got = self.served(kind="Person", links=[works])
        basis = {i["claim"]: (i["basis"], i["source"], i["date"]) for i in got["context"]["claims"]}
        guess, sure = "Person Ann Example WORKS_AT Company Acme Boats", "Person Bo Sample WORKS_AT Company Zed Kites"
        self.assertEqual((basis[guess], basis[sure]), tuple((b, "fixture:made-up", "2026-12-21") for b in ("inferred", "confirmed")))
        self.assertEqual(got["check"], {"inferred_not_confirmed": {"count": 1, "first": [guess]}})

    def test_a_record_of_hubs_or_bridges_with_an_inferred_link_is_named_as_inferred(self):
        def unsure(got):
            return {i["claim"] for i in got["context"]["claims"] if i["basis"] == "inferred"}, got["check"]["inferred_not_confirmed"]["first"]

        hubs = self.served(kind="Company", analyze="hubs")
        self.assertEqual(unsure(hubs), ({"Company Acme Boats"}, ["Company Acme Boats"]))
        rows = [rec(P, "Company", "kl", "Kitely Analytics Limited", V8, markets=["North"]), rec(P, "Company", "k", "Kitely"),
                *(rec(P, "Person", x, f"P {x}") for x in "pqrs")]  # fmt: skip
        links = [*(link("WORKS_AT", f"{P}/Person:{x}", f"{P}/Company:k") for x in "pr"), link("KNOWS", f"{P}/Person:p", f"{P}/Person:q"), link("KNOWS", f"{P}/Person:r", f"{P}/Person:s")]
        graph._CACHE.clear()
        with mock.patch(f"{__name__}.RECORDS", rows), mock.patch(f"{__name__}.LINKS", links):
            bridges = self.served(kind="Company", analyze="bridges")
        name = "Company Kitely Analytics Limited"
        self.assertEqual(unsure(bridges), ({name}, [name]))

    def test_both_values_of_two_sources_that_disagree_are_named(self):
        old = {"field": "due", "value": "2027-01-09", "source": "fixture:other", "date": "2026-12-01"}
        task = rec(P, "Task", "sails", "Mend sails", due="2027-01-20", conflicts=c.encode_conflicts([old]))
        with mock.patch(f"{__name__}.RECORDS", [*RECORDS, task]):
            got = self.served(kind="Task", where=[["name", "is", "Mend sails"]])
        now = {"value": "2027-01-20", "source": "fixture:made-up", "date": "2026-12-20"}
        then = {k: old[k] for k in ("value", "source", "date")}
        self.assertEqual(got["check"]["sources_disagree"]["first"], [{"about": "Task Mend sails", "field": "due", "values": [now, then]}])
        self.assertEqual(got["context"]["claims"][0]["conflicts"], [old])

    def test_brain_find_decodes_conflicts_from_neo4j_string_properties(self):
        conflict = {"field": "status", "value": "Done", "source": "todoist:personal", "date": "2026-12-29"}
        row = rec(P, "Task", "conflict", "A fixture task", V8, source="jira:project LOS8", status="To Do",
                  conflicts=c.encode_conflicts([conflict]))
        with mock.patch(f"{__name__}.RECORDS", [*RECORDS, row]):
            answer = self.ask(kind="Task", where=[["key", "is", "conflict"]])
        self.assertEqual(answer["rows"][0]["conflicts"], [conflict])

    def jfm(self, *ours, links=True):
        """V7's old copy: task `a` in epic 1, task `b` in epic 1, a quarter page about epic 1; V8 holds `ours` as {task: epic}."""
        epic, task, page = (lambda n: f"{P}/Goal:e{n}"), (lambda k: f"{P}/Task:{k}"), f"{P}/Page:q1"
        old, new = {"source": "jira:jfm", "source_version": "2026-12-20"}, {"source": "jira:jfm", "source_version": "2026-12-29"}
        records = [*(rec(P, "Goal", f"e{n}", f"Epic {n}", **old) for n in (1, 2)), *(rec(P, "Task", k, f"Task {k}", status="To Do", **old) for k in "ab"),
                   rec(P, "Task", "own", "Own task", source="todoist:personal"), rec(P, "Page", "q1", "Q1 page", source="notion:vision-master")]
        edges = [*(link("PART_OF", task(k), epic(1), source="jira:jfm") for k in "ab"), link("PART_OF", task("own"), epic(1), source="todoist:personal"),
                 link("ABOUT", page, epic(1), source="notion:vision-master")]
        if ours:
            records += [rec(P, "Goal", f"e{n}", f"Epic {n}", V8, **new) for n in (1, 2)]
            records += [rec(P, "Task", k, f"Task {k}", V8, status="Done", **new) for k, _ in ours]
            edges += [link("PART_OF", task(k), epic(n), V8, source="jira:jfm") for k, n in ours if links]
        graph._CACHE.clear()
        with mock.patch(f"{__name__}.RECORDS", records), mock.patch(f"{__name__}.LINKS", edges):
            tasks = self.ask(kind="Task", links=[{"link": "PART_OF", "dir": "out", "to": {"kind": "Goal"}}])["rows"]
            pages = self.ask(kind="Page", links=[{"link": "ABOUT", "dir": "out", "to": {"kind": "Goal"}}])["rows"]
        self.assertEqual([[v["record"]["key"] for v in r["via"]] for r in pages], [["e1"]])  # the quarter page keeps its link
        return {r["key"]: (r.get("status"), sorted(v["record"]["key"] for v in r["via"])) for r in tasks}

    def test_once_v8_holds_jfm_a_gone_ticket_leaves_and_a_moved_task_has_one_goal(self):
        self.assertEqual(self.jfm(("a", 2)), {"a": ("Done", ["e2"]), "own": (None, ["e1"])})

    def test_without_a_whole_jfm_load_nothing_of_the_old_copy_is_taken_away(self):
        old = {"a": ("To Do", ["e1"]), "b": ("To Do", ["e1"]), "own": (None, ["e1"])}
        self.assertEqual(self.jfm(), old)
        self.assertEqual(self.jfm(("a", 1), links=False), {**old, "a": ("Done", ["e1"])})  # the first load broke off before its links
        self.assertEqual(self.jfm(("a", 1), ("b", 1)), {**old, "a": ("Done", ["e1"]), "b": ("Done", ["e1"])})  # a failed read keeps V8's earlier rows

    def test_an_answer_says_which_of_its_rows_are_stale_or_the_old_copy(self):
        folder, unlinked = tempfile.mkdtemp(), dict(links=False)
        said = lambda: [n for n in self.ask(kind="Task")["not_recorded"] if "jira:jfm" in n]
        with mock.patch.object(states, "RESULT", f"{folder}/{states.RESULT.rsplit('/', 1)[1]}"):
            self.jfm(("a", 1), **unlinked)  # V8 has never loaded JFM well: V7's copy stays, and is named
            with mock.patch(f"{__name__}.RECORDS", [rec(P, "Task", "b", "Task b", source="jira:jfm")]):
                graph._CACHE.clear()
                self.assertEqual(said(), ["jira:jfm rows are V7's old copy of 2026-12-20: V8 has not loaded JFM yet"])
            states.write(states.by_source({"jira:jfm": 1}, {}, []), folder, "2026-12-30T10:00:00+00:00")
            self.assertEqual(self.jfm(("a", 1), **unlinked), {"own": (None, ["e1"])})  # loaded once: V7's copy gives way
            states.write(states.by_source({}, {"jira:jfm": "SOURCE_UNAVAILABLE"}, ["jira:jfm"]), folder)
            with mock.patch(f"{__name__}.RECORDS", [rec(P, "Task", "b", "Task b", V8, source="jira:jfm")]):
                graph._CACHE.clear()
                self.assertEqual(said(), ["jira:jfm rows are stale: the last good load was 2026-12-30"])
                self.assertFalse([n for n in self.ask(kind="Person")["not_recorded"] if "stale" in n])

    def test_only_a_meeting_note_shows_that_a_person_attended(self):
        met = f"{P}/Meeting:sync"
        links = [link("ATTENDED", f"{P}/Person:{who}", met, source=source)
                 for who, source in (("ann", "granola:notes"), ("bo", "calendar:people"), ("cy", "unknown"))]
        with mock.patch(f"{__name__}.RECORDS", [*RECORDS, rec(P, "Meeting", "sync", "Boat sync")]), mock.patch(f"{__name__}.LINKS", links):
            for kind, people in (("ATTENDED", ["ann"]), ("INVITED_TO", ["bo", "cy"])):
                got = self.ask(kind="Person", links=[{"link": kind, "dir": "out", "to": {"kind": "Meeting"}}])
                self.assertEqual(sorted(r["key"] for r in got["rows"]), people)
            shown = graph.brain_map(Host(P), "caller")["links"]
        self.assertEqual((shown["ATTENDED"]["count"], shown["INVITED_TO"]["count"]), (1, 2))

    def test_equal_owner_uses_newer_date_and_missing_dates_keep_v8_fallback(self):
        base = {"kind": "Decision", "ws": P, "key": "fixture", "status": "old"}
        newer = c.merge_versions(
            {**base, "source": "notion:first", "source_version": "2026-12-20"},
            {**base, "source": "notion:second", "source_version": "2026-12-29", "status": "new"},
        )
        self.assertEqual((newer["status"], newer["source"], newer["source_version"]),
                         ("new", "notion:second", "2026-12-29"))
        fallback = c.merge_versions(
            {**base, "source": "fixture:v7", "status": "V7"},
            {**base, "source": "fixture:v8", "status": "V8"},
        )
        self.assertEqual((fallback["status"], fallback["source"]), ("V8", "fixture:v8"))


if __name__ == "__main__":
    unittest.main()
