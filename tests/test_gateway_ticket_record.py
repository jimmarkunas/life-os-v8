"""gateway/files/.../jira_ticket.py: one GET gives a ticket's type and creation date, and no word of the ticket. Made-up data."""

import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/jira/jira_ticket.py"
OPS_PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/buzz/gateway_ops.py"
APPROVAL_PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/jira/approval_event.py"

P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x1, y1 = a
    x2, y2 = b
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    slope = (3 * x1 * x1 * pow(2 * y1, P - 2, P) if a == b else (y2 - y1) * pow(x2 - x1, P - 2, P)) % P
    x3 = (slope * slope - x1 - x2) % P
    return x3, (slope * (x1 - x3) - y1) % P


def mul(k, point):
    out = None
    while k:
        if k & 1:
            out = add(out, point)
        point = add(point, point)
        k >>= 1
    return out


def tagged(tag, *parts):
    digest = __import__("hashlib").sha256(tag.encode()).digest()
    return __import__("hashlib").sha256(digest + digest + b"".join(parts)).digest()


def signed_event(content, private=3, created=1):
    point = mul(private, G)
    secret = private if point[1] % 2 == 0 else N - private
    pubkey = f"{point[0]:064x}"
    body = json.dumps([0, pubkey, created, 9, [], content], ensure_ascii=False, separators=(",", ":")).encode()
    event_id = __import__("hashlib").sha256(body).hexdigest()
    message, aux = bytes.fromhex(event_id), bytes(32)
    masked = bytes(a ^ b for a, b in zip(secret.to_bytes(32, "big"), tagged("BIP0340/aux", aux), strict=True))
    nonce = int.from_bytes(tagged("BIP0340/nonce", masked + bytes.fromhex(pubkey) + message), "big") % N
    nonce_point = mul(nonce, G)
    nonce = nonce if nonce_point[1] % 2 == 0 else N - nonce
    r = mul(nonce, G)[0].to_bytes(32, "big")
    challenge = int.from_bytes(tagged("BIP0340/challenge", r + bytes.fromhex(pubkey) + message), "big") % N
    signature = r + ((nonce + challenge * secret) % N).to_bytes(32, "big")
    return {"id": event_id, "pubkey": pubkey, "created_at": created, "kind": 9, "tags": [], "content": content, "sig": signature.hex()}


def load():
    spec = importlib.util.spec_from_file_location("made_up_ticket", PATH)
    ticket = importlib.util.module_from_spec(spec)
    platform = mock.MagicMock()
    approval_spec = importlib.util.spec_from_file_location("made_up_approval_event", APPROVAL_PATH)
    approval = importlib.util.module_from_spec(approval_spec)
    nip98 = mock.MagicMock(P=P, N=N, G=G, _add=add, _mul=lambda k, point=G: mul(k, point), _tagged=tagged)
    buzz = mock.MagicMock(nip98=nip98)
    with mock.patch.dict(sys.modules, {"lifeos": mock.MagicMock(), "lifeos.buzz": buzz, "lifeos.buzz.nip98": nip98}):
        approval_spec.loader.exec_module(approval)
    platform.approval_event = approval
    jira = mock.MagicMock()
    jira.approval_event = approval
    with mock.patch.dict(sys.modules, {"lifeos": mock.MagicMock(), "lifeos.platform": platform,
                                       "lifeos.platform.jira": jira}):
        spec.loader.exec_module(ticket)
    return ticket


def load_ops():
    spec = importlib.util.spec_from_file_location("made_up_gateway_ops", OPS_PATH)
    ops = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ops)
    return ops


def approval_result(content, ticket_key, public_key, events, created=1):
    ticket, ops = load(), load_ops()
    event = signed_event(content, created=created)

    class Relay:
        def _query(self, _community, query):
            return [row for row in events if "ids" not in query or row["id"] in query["ids"]]

    description = {"type": "doc", "content": [{"type": "paragraph", "content": [text(f"Approval event: {event['id']}")]}]}

    def opener(_request, **_kwargs):
        return io.BytesIO(json.dumps({"key": ticket_key, "fields": {
            "status": {"name": "Agent Go"}, "subtasks": [], "description": description}}).encode())

    read = ticket.reader("https://jira.invalid", "synthetic", "synthetic", opener)
    frozen = {"name": "jira_ticket", "kind": "read", "summary": "frozen", "parameters": {
        "ticket": {"type": "str", "required": False}, "proposed": {"type": "str", "required": False},
        "workspace": {"type": "str", "required": False}}}
    overlay = json.loads(ops.ADDED.read_text())["operations"]

    def handler(relay, _community, arguments):
        return ticket.run("jira_ticket", arguments, {"read": read, "relay": relay, "approval_public_key": public_key})

    registry = ops.bind_read({"jira_ticket": ("frozen", {}, handler)}, {"operations": [frozen, *overlay]})
    args = {"ticket": ticket_key}
    return registry["jira_ticket"][2](Relay(), "buzz-production", args)["approval_verified"]


def text(words):
    return {"type": "text", "text": words}


def heading(words, level=2):
    return {"type": "heading", "attrs": {"level": level}, "content": [text(words)]}


def bullets(*lines):
    return {"type": "bulletList", "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [text(line)]}]} for line in lines]}


def boxes(*lines, state="TODO"):
    return {"type": "taskList", "content": [{"type": "taskItem", "attrs": {"localId": state, "state": state}, "content": [text(line)]} for line in lines]}


class TicketRecord(unittest.TestCase):
    def test_quote_marked_yes_does_not_prove_approval(self):
        event = signed_event("Yes for LOS8-41 — quoted from the earlier message")
        self.assertEqual(approval_result(event["content"], "LOS8-41", event["pubkey"], [event]),
                         {"proven": False, "reason": "not_exact"})

    def test_one_signed_event_naming_two_tickets_proves_neither(self):
        event = signed_event("Yes for LOS8-41 and LOS8-46")
        self.assertEqual(approval_result(event["content"], "LOS8-41", event["pubkey"], [event]),
                         {"proven": False, "reason": "not_exact"})

    def test_exact_grammar_and_withdrawal_order_table(self):
        spaced_approval = signed_event(" Yes: LOS8-41 ", created=5)
        self.assertEqual(approval_result(spaced_approval["content"], "LOS8-41", spaced_approval["pubkey"],
                                         [spaced_approval], created=5),
                         {"proven": True, "reason": None})
        approval = signed_event("Yes: LOS8-41", created=5)
        for text_value in ("Yes: LOS8-41 if tests pass", "Yes would be fine for LOS8-41 if I were sure",
                           "Yes: LOS8-41 and LOS8-46", "Yes: LOS8-41 — quoted from the earlier message"):
            with self.subTest(content=text_value):
                event = signed_event(text_value, created=5)
                self.assertEqual(approval_result(event["content"], "LOS8-41", event["pubkey"], [event], created=5),
                                 {"proven": False, "reason": "not_exact"})

        for withdrawal_text in ("Revoke LOS8-41, cancel it", "No, stop LOS8-41"):
            with self.subTest(withdrawal=withdrawal_text):
                later = signed_event(withdrawal_text, created=6)
                self.assertEqual(approval_result("Yes: LOS8-41", "LOS8-41", approval["pubkey"],
                                                  [approval, later], created=5),
                                 {"proven": False, "reason": "withdrawn"})

        same_second = next(signed_event(f"No, stop LOS8-41 {i}", created=5)
                           for i in range(100) if signed_event(f"No, stop LOS8-41 {i}", created=5)["id"] < approval["id"])
        self.assertEqual(approval_result("Yes: LOS8-41", "LOS8-41", approval["pubkey"],
                                         [approval, same_second], created=5),
                         {"proven": False, "reason": "withdrawn"})

        unreadable = {"pubkey": approval["pubkey"], "created_at": 6, "id": "malformed"}
        self.assertEqual(approval_result("Yes: LOS8-41", "LOS8-41", approval["pubkey"],
                                         [approval, unreadable], created=5),
                         {"proven": False, "reason": "withdrawn"})

    def test_buzz_read_reports_each_approval_event_reason_with_made_up_signers(self):
        ticket, ops = load(), load_ops()
        self.assertTrue(ticket.wants_relay)
        frozen = {"name": "jira_ticket", "kind": "read", "summary": "frozen", "parameters": {
            "ticket": {"type": "str", "required": False}, "proposed": {"type": "str", "required": False},
            "workspace": {"type": "str", "required": False}}}
        overlay = json.loads(ops.ADDED.read_text())["operations"]
        registry = ops.bind_read({"jira_ticket": ("frozen", {}, lambda *_: None)}, {"operations": [frozen, *overlay]})
        approval = signed_event("Yes: LOS8-41")
        wrong_ticket = signed_event("Yes: LOS8-42")
        contradicted = signed_event("Yes for LOS8-41, but I withdraw approval")
        withdrawal = signed_event("Revoke LOS8-41, cancel it", created=2)
        other_key = f"{mul(4, G)[0]:064x}"

        class Relay:
            def __init__(self, events=(), broken=False):
                self.events, self.broken = list(events), broken

            def _query(self, _community, query):
                if self.broken:
                    raise OSError("unavailable")
                return [event for event in self.events
                        if ("ids" not in query or event["id"] in query["ids"])
                        and ("authors" not in query or event["pubkey"] in query["authors"])]

        def call(public_key, event, relay):
            description = {"type": "doc", "content": ([{"type": "paragraph", "content": [text(f"Approval event: {event}")]}]
                                                          if event is not None else [])}

            def opener(_request, **_kwargs):
                return io.BytesIO(json.dumps({"key": "LOS8-41", "fields": {
                    "status": {"name": "Agent Go"}, "subtasks": [], "description": description}}).encode())

            read = ticket.reader("https://jira.invalid", "synthetic", "synthetic", opener)

            def handler(_relay, _community, arguments):
                return ticket.run("jira_ticket", arguments, {"read": read, "relay": relay, "approval_public_key": public_key})

            registry["jira_ticket"] = (registry["jira_ticket"][0], registry["jira_ticket"][1], handler)
            client = {"name": "buzz_read", "arguments": {"operation": "jira_ticket", "arguments": {"ticket": "LOS8-41", "done_when": "yes"}}}
            arguments = client["arguments"]["arguments"]
            params = registry[client["arguments"]["operation"]][1]
            self.assertFalse(set(arguments) - set(params))
            return registry["jira_ticket"][2](relay, "buzz-production", arguments)["approval_verified"]

        pubkey = approval["pubkey"]
        cases = (
            ("no_key_set", "", None, Relay()),
            ("no_event", pubkey, None, Relay()),
            ("not_his_key", other_key, approval["id"], Relay([approval])),
            ("other_ticket", pubkey, wrong_ticket["id"], Relay([wrong_ticket])),
            ("not_exact", pubkey, contradicted["id"], Relay([contradicted])),
            ("withdrawn", pubkey, approval["id"], Relay([approval, withdrawal])),
            ("unreadable", pubkey, approval["id"], Relay(broken=True)),
        )
        for reason, key, event_id, relay in cases:
            with self.subTest(reason=reason):
                self.assertEqual(call(key, event_id, relay), {"proven": False, "reason": reason})
        bad_signature = {**approval, "sig": "0" * 128}
        self.assertEqual(call(pubkey, bad_signature["id"], Relay([bad_signature])), {"proven": False, "reason": "not_his_key"})
        self.assertEqual(call(pubkey, approval["id"], Relay([approval])), {"proven": True, "reason": None})

    def test_a_scoped_approval_proves_its_own_words_until_it_runs_out_or_he_takes_it_back(self):
        line = f"yes: LOS8-41 release gateway {'a' * 40} scope {'b' * 64} Personal until 2099-01-01T00:00Z"
        event = signed_event(line)
        key = event["pubkey"]

        def ask(content, *later):
            first = signed_event(content)
            return approval_result(content, "LOS8-41", key, [first, *later])

        self.assertEqual(ask(line), {"proven": True, "reason": None, "approval": {
            "action": "release", "target": "gateway", "revision": "a" * 40, "scope": "b" * 64, "workspace": "Personal", "expires": "2099-01-01T00:00Z", "event": event["id"],
            "signed": event}})
        self.assertEqual(ask(line.replace("a" * 40, "a" * 12)), {"proven": False, "reason": "not_exact"})
        self.assertEqual(ask(line.replace("2099", "2020")), {"proven": False, "reason": "expired"})
        self.assertEqual(ask(line.replace(" scope " + "b" * 64, "")), {"proven": False, "reason": "not_exact"})
        self.assertEqual(ask(line.replace("LOS8-41", "LOS8-42")), {"proven": False, "reason": "other_ticket"})
        self.assertTrue(ask("yes: LOS8-41", signed_event(line, created=2))["proven"])  # another approval takes nothing back
        self.assertEqual(ask(line, signed_event("no: LOS8-41", created=2)), {"proven": False, "reason": "withdrawn"})

    def test_client_buzz_read_passes_done_when_through_the_gateway_registry_and_keeps_open_steps(self):
        ticket, ops = load(), load_ops()
        frozen = {
            "name": "jira_ticket", "kind": "read", "summary": "frozen ticket read",
            "parameters": {"ticket": {"type": "str", "required": False},
                           "proposed": {"type": "str", "required": False},
                           "workspace": {"type": "str", "required": False}},
        }
        overlay = json.loads(ops.ADDED.read_text())["operations"]
        seen = []

        def read(key, listed=False):
            seen.append((key, listed))
            return {"key": key, "status": "Agent Go", "open_steps": 3,
                    **({"done_when": {"count": 2, "sha256": "fixture-hash"}} if listed else {})}

        def handler(_relay, _community, arguments):
            return ticket.run("jira_ticket", arguments, {"read": read})

        registry = ops.bind_read({"jira_ticket": ("frozen ticket read", {}, handler)},
                                 {"operations": [frozen, *overlay]})
        parameters = registry["jira_ticket"][1]
        client_call = {"name": "buzz_read", "arguments": {
            "operation": "jira_ticket", "arguments": {"ticket": "LOS8-41", "done_when": "yes"}
        }}
        args = client_call["arguments"]["arguments"]
        self.assertFalse(set(args) - set(parameters), "the MCP read schema must accept client arguments")
        result = registry["jira_ticket"][2](None, None, args)
        self.assertEqual(seen, [("LOS8-41", True)])
        self.assertEqual((result["open_steps"], result["done_when"]["count"]), (3, 2))

    def test_only_a_caller_that_asks_gets_the_count_and_hash_of_the_lines_and_never_their_words(self):
        ticket, sent = load(), []

        def ask(*content, **more):
            fields = {"status": {"name": "Agent Go"}, "labels": ["no-feature"], "description": {"type": "doc", "content": list(content)}}

            def opener(request, timeout):
                sent.append(request.full_url.partition("?fields=")[2])
                return io.BytesIO(json.dumps({"key": "LOS8-50", "fields": fields}).encode())

            return ticket.run("jira_ticket", {"ticket": "LOS8-50", **more}, {"read": ticket.reader("https://jira.invalid", "a", "b", opener)})

        listed = (heading("Steps"), boxes("a step"), heading("Done when"), bullets("secret one", "two"), heading("Limits"), bullets("none"))
        self.assertNotIn("done_when", ask(*listed))
        got = ask(*listed, done_when="yes")
        self.assertEqual(sent, [ticket.FIELDS] * 2)
        self.assertEqual((got["done_when"]["count"], {*got["done_when"]}), (2, {"count", "sha256"}))
        self.assertNotIn("secret", str(got))
        with self.assertRaises(ticket.TicketError):
            ask(*listed, done_when="no")

    def test_a_feature_ticket_has_no_list_before_its_check_passed_on_the_live_release(self):
        ticket, folder = load(), self.enterContext(tempfile.TemporaryDirectory())
        good = {"feature": "LOS8-50", "release": ticket.RELEASE, "asked": 40, "right": 39, "wrongly_confirmed": 0, "writer": "ORCA-CX4", "builders": ["VSC-CC1"]}
        results = ticket.FEATURE_RESULTS = pathlib.Path(folder) / "results.jsonl"

        def ask(labels, *records):
            results.write_text("".join(json.dumps(one) + "\n" for one in records))
            fields = {"status": {"name": "In Progress"}, "labels": labels, "description": {"type": "doc", "content": [heading("Done when"), bullets("a", "b")]}}
            read = ticket.reader("https://jira.invalid", "a", "b", lambda *_, **__: io.BytesIO(json.dumps({"key": "LOS8-50", "fields": fields}).encode()))
            return ticket.run("jira_ticket", {"ticket": "LOS8-50", "done_when": "yes"}, {"read": read})["done_when"]

        listed, none = ask(["no-feature"]), {"count": 0, "sha256": None, "why": "no_feature_result"}
        self.assertEqual(listed["count"], 2)
        self.assertEqual(ask(["feature"], good), listed)
        self.assertEqual(ask(["feature"], {**good, "right": 2}, good, {**good, "feature": "LOS8-51", "right": 2}), listed)  # the newest of this ticket
        self.assertEqual(ask(["Feature"]), none)
        self.assertEqual(ask(["no-feature"]), listed)
        for labels in ([], ["other"]):  # a ticket that says nothing about being a feature cannot slip the check
            self.assertEqual(ask(labels, good), {"count": 0, "sha256": None, "why": "no_feature_label"})
        self.assertEqual(ask(["feature"], good, {**good, "right": 38}), none)
        for bad in ({"right": 38}, {"wrongly_confirmed": 1}, {"asked": 39}, {"asked": 80, "right": 77}, {"release": "another"}, {"builders": ["ORCA-CC1", "orca cx4"]},
                    {"builders": []}, {"writer": ""}, {"right": "39"}, {"right": 41}, {"wrongly_confirmed": None}, {"feature": "LOS8-5"}):
            with self.subTest(bad):
                self.assertEqual(ask(["feature"], {**good, **bad}), none)
        results.unlink()
        self.assertFalse(ticket.feature_proven("LOS8-50"))

    def test_the_release_is_named_as_the_feature_check_records_it(self):
        ticket, top = load(), pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        folder = top / "releases" / "993f7ba762bc"
        (folder / "lifeos" / "platform" / "jira").mkdir(parents=True)
        (top / "current").symlink_to(folder)  # as /opt/lifeos-buzz-mcp/current points at the live release
        spec = importlib.util.spec_from_file_location("feature_check", pathlib.Path(__file__).parents[1] / "tools" / "real_run" / "feature.py")
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        self.enterContext(mock.patch.dict(check.lock.LINKS, {"gateway": top / "current"}))
        recorded = check.live(folder).name  # what `prepare` puts in the record as "release"
        self.assertEqual(ticket.release_name(folder / "lifeos" / "platform" / "jira" / "jira_ticket.py"), recorded)
        self.assertEqual(ticket.release_name(top / "current" / "lifeos" / "platform" / "jira" / "jira_ticket.py"), recorded)
        good = {"feature": "LOS8-50", "release": recorded, "asked": 40, "right": 39, "wrongly_confirmed": 0, "writer": "ORCA-CX4", "builders": ["VSC-CC1"]}
        results = ticket.FEATURE_RESULTS = top / "results.jsonl"
        results.write_text(json.dumps(good) + "\n")
        with mock.patch.object(ticket, "RELEASE", ticket.release_name(folder / "lifeos" / "platform" / "jira" / "jira_ticket.py")):
            self.assertTrue(ticket.feature_proven("LOS8-50"))
            results.write_text(json.dumps({**good, "release": "files"}) + "\n")
            self.assertFalse(ticket.feature_proven("LOS8-50"))

    def test_bullets_and_checkboxes_under_done_when_count_and_steps_do_not(self):
        def read(*content):
            return load().done_when({"type": "doc", "content": list(content)})

        done = heading("Done when")
        one = read(done, boxes("a", "b"))
        self.assertEqual(one["count"], 2)
        self.assertEqual(one, read(done, boxes("a", "b", state="DONE")))  # a tick changes no line
        self.assertEqual(one, read(done, bullets("a", "b"), heading("Next"), bullets("c")))
        self.assertNotEqual(one["sha256"], read(done, boxes("a", "b, less"))["sha256"])
        self.assertEqual(read(done, bullets("a"), heading("More", 3), boxes("b"))["count"], 2)  # a lower heading is still under it
        nested = boxes("a", "b")
        nested["content"].insert(1, boxes("under a"))
        self.assertEqual(read(done, nested)["count"], 2)
        self.assertNotEqual(read(done, nested)["sha256"], one["sha256"])
        words = {"type": "paragraph", "content": [text("Done when: it works")]}
        for why, content in {"no_heading": (heading("Steps"), boxes("a"), words), "no_list": (done, words, heading("Steps"), boxes("a")),
                             "two_headings": (done, bullets("a"), done, bullets("b"))}.items():
            self.assertEqual(read(*content), {"count": 0, "sha256": None, "why": why})
        self.assertEqual(load().done_when(None)["why"], "no_heading")

    def test_type_and_creation_date_come_with_the_one_read_and_no_text(self):
        ticket, sent = load(), []

        def read(**fields):
            body = {"key": "LOS8-50", "fields": {"summary": "private words", "description": "more", "status": {"name": "Agent Go"}, **fields}}

            def opener(request, timeout):
                sent.append((request.get_method(), request.full_url.partition("?fields=")[2]))
                return io.BytesIO(json.dumps(body).encode())

            return ticket.run("jira_ticket", {"ticket": "LOS8-50"}, {"read": ticket.reader("https://jira.invalid", "a", "b", opener)})

        old = "2026-12-20T09:00:00.000-0600"
        got = read(issuetype={"name": "Bug"}, created=old)
        self.assertEqual((got["type"], got["created"]), ("Bug", old))
        self.assertEqual(sent, [("GET", "summary,status,issuelinks,parent,issuetype,created,description,subtasks,labels,duedate")])
        self.assertNotIn("private words", str(got))
        self.assertEqual({*got}, {"key", "status", "blocks", "blocked_by", "parent", "type", "created", "open_steps", "due", "text_sha256", "approval_verified", "provenance"})
        got = read(issuetype=None, created=7)
        self.assertEqual((got["type"], got["created"]), (None, None))  # unreadable is said, never guessed
        self.assertIsNone(got["open_steps"])  # Jira named no sub-tasks at all
        boxes = {"content": [{"type": "taskItem", "attrs": {"state": state}} for state in ("TODO", "DONE")] + [{"type": "text", "text": "[ ] by hand, [x] done"}]}
        subs = [{"fields": {"status": {"statusCategory": {"key": key}}}} for key in ("done", "new")]
        self.assertEqual([read(description=text, subtasks=rows)["open_steps"] for text, rows in ((boxes, subs), (boxes, []), (None, []))], [3, 2, 0])


if __name__ == "__main__":
    unittest.main()
