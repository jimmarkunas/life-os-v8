"""Previews and keys on the eight writes (LOS8-37 comment 20206), on the write code of a release (V8's own files, the frozen
ones checked against base.txt) and a made-up Todoist and Google. Nothing live is read or written."""

import hashlib
import importlib
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
from unittest import mock

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "gateway"))
import release  # noqa: E402

PLATFORM = ROOT / "gateway/files/lifeos/platform"
NEEDED = ("__init__", "clock", "ct_stamp", "drive_text", "graph/graph_workspace_exclude", "google_read", "google_write", "todoist_governed")
ZONE = {"timezone": "America/Chicago", "start": "2027-03-02T10:00:00-06:00", "end": "2027-03-02T11:00:00-06:00"}
WRITES = {  # one request of each of the eight
    "todoist_task_create": {"content": "new", "project_id": "p1"},
    "todoist_task_update": {"task_id": "t1", "content": "renamed"},
    "todoist_task_move": {"task_id": "t1", "project_id": "p2"},
    "todoist_task_complete": {"task_id": "t1"},
    "todoist_task_reopen": {"task_id": "t2"},
    "todoist_comment_add": {"task_id": "t1", "content": "note"},
    "calendar_event_create": {"account": "personal", "summary": "made up", "request_id": "r1", **ZONE},
    "calendar_event_update": {"account": "personal", "event_id": "event1", "summary": "renamed"},
}


def setUpModule():
    global TODOIST, GOOGLE, KEYS
    tmp = tempfile.TemporaryDirectory()
    commit, files = release.base((ROOT / "gateway/base.txt").read_text())
    for name in NEEDED:
        path = f"lifeos/platform/{name}.py"
        target = pathlib.Path(tmp.name, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mine = ROOT / "gateway/files" / path  # V8's own version wins, as in a release
        target.write_bytes(mine.read_bytes() if mine.exists() else release.frozen(commit, path, files[path]))
    (target.parent / "write_keys.py").write_bytes((PLATFORM / "write_keys.py").read_bytes())
    held = mock.patch.dict(sys.modules)
    held.start()
    for name in [n for n in sys.modules if n.split(".")[0] == "lifeos"]:
        del sys.modules[name]
    sys.path.insert(0, tmp.name)
    unittest.addModuleCleanup(lambda: (sys.path.remove(tmp.name), held.stop(), tmp.cleanup()))
    TODOIST, GOOGLE, KEYS = (importlib.import_module(f"lifeos.platform.{n}") for n in ("todoist_governed", "google_write", "write_keys"))
    KEYS.install({"operations": []})


class World:
    """The two providers. `lose` drops the answer of the next write ("after" it happened or "before"); `reject` refuses it."""

    def __init__(self):
        task = {"description": "", "due": None, "project_id": "p1", "checked": False, "completed_at": None, "updated_at": "1", "note_count": 0}
        self.tasks = {"t1": {**task, "id": "t1", "content": "old"}, "t2": {**task, "id": "t2", "content": "done", "checked": True}}
        self.events = {"event1": {"id": "event1", "status": "confirmed", "summary": "old", "updated": "1"}}
        self.comments, self.sent, self.lose, self.reject = [], [], None, None

    def __call__(self, request, timeout=None):
        method, url = request.get_method(), urllib.parse.urlparse(request.full_url)
        body = json.loads(request.data) if request.data and url.netloc != "oauth2.googleapis.com" else {}
        if url.netloc == "oauth2.googleapis.com":
            return self.reply({"access_token": "made-up", "scope": " ".join(GOOGLE.WRITE_SCOPES)})
        if method != "GET":
            self.sent.append((method, url.path))
            if self.reject:
                raise urllib.error.HTTPError(request.full_url, self.reject, "no", None, io.BytesIO())
            if self.lose == "before":
                raise OSError("lost")
        answer = self.serve(method, url, body)
        if method != "GET" and self.lose == "after":
            raise OSError("lost")
        return self.reply(answer)

    def reply(self, value):
        return io.BytesIO(json.dumps(value).encode())

    def serve(self, method, url, body):
        parts, query = url.path.strip("/").split("/"), urllib.parse.parse_qs(url.query)
        if url.netloc == "gmail.googleapis.com":
            return {"emailAddress": "someone"}
        if "calendar" in parts:
            key = parts[-1] if parts[-1] != "events" else body.get("id")
            if method != "GET":
                self.events[key] = {**self.events.get(key, {"id": key, "status": "confirmed"}), **body, "updated": "2"}
            if key not in self.events:
                raise urllib.error.HTTPError(url.path, 404, "no", None, io.BytesIO())
            return self.events[key]
        parts = parts[2:]  # after /api/v1
        if parts[0] == "comments":
            if method == "POST":
                self.comments.append({"id": f"c{len(self.comments)}", "posted_at": "2027-03-01T00:00:00Z", **body})
                return self.comments[-1]
            return {"results": [c for c in self.comments if c["task_id"] == query["task_id"][0]]}
        if len(parts) == 1:
            if method == "GET":
                return {"results": [t for t in self.tasks.values() if t["project_id"] == query["project_id"][0] and not t["checked"]]}
            made = {**self.tasks["t1"], "id": f"n{len(self.tasks)}", **body}
            self.tasks[made["id"]] = made
            return made
        task = self.tasks[parts[1]]
        if method == "POST":
            verb = parts[2] if len(parts) > 2 else ""
            if verb == "close" and (task["due"] or {}).get("is_recurring"):
                task["due"] = {**task["due"], "date": str(int(task["due"]["date"]) + 1)}
            elif verb in ("close", "reopen"):
                task["checked"] = verb == "close"
            else:
                task.update(body)
        return task


class Case(unittest.TestCase):
    def setUp(self):
        KEYS.KEYS.clear()
        self.world = World()
        self.tasks = {"read_token": "made-up", "write_token": "made-up", "writes_enabled": True, "allowed_projects": {"p1", "p2"}, "opener": self.world}
        self.calendar = {"creds": lambda account, kind: dict.fromkeys(("client_id", "client_secret", "refresh_token"), "made-up"), "opener": self.world}
        owners = mock.patch.dict(GOOGLE.OWNER_SHA256, {"personal": hashlib.sha256(b"someone").hexdigest()})
        for held in (owners, mock.patch("sys.stderr", io.StringIO())):  # the one log line per write
            held.start()
            self.addCleanup(held.stop)

    def call(self, op, **extra):
        module, state = (TODOIST, self.tasks) if op.startswith("todoist") else (GOOGLE, self.calendar)
        return module.run(op, {**WRITES[op], **extra}, state)

    def key(self, op):
        return self.call(op, preview="yes")["key"]

    def test_preview_writes_nothing_and_the_same_key_writes_once(self):
        for op in WRITES:
            with self.subTest(op):
                self.setUp()
                before = json.dumps([self.world.tasks, self.world.events, self.world.comments])
                key = self.key(op)
                self.assertEqual((self.world.sent, json.dumps([self.world.tasks, self.world.events, self.world.comments])), ([], before))
                first, again = self.call(op, key=key), self.call(op, key=key)
                self.assertEqual((again, len(self.world.sent)), ({**first, "repeat": True}, 1))
                self.assertIn("nothing_to_do", self.call(op, preview="yes"))

    def test_without_the_fields_the_frozen_code_answers_as_before(self):
        self.assertEqual(self.call("todoist_task_update"), {"task_id": "t1", "verified": True})
        self.assertEqual(self.call("calendar_event_update")["read_back"], "verified")
        self.assertEqual(len(self.world.sent), 2)

    def test_a_repeating_task_moves_once(self):
        self.world.tasks["t1"]["due"] = {"is_recurring": True, "date": "1"}
        key = self.key("todoist_task_complete")
        self.call("todoist_task_complete", key=key)
        self.call("todoist_task_complete", key=key)
        self.assertEqual(self.world.tasks["t1"]["due"]["date"], "2")

    def test_a_target_changed_after_the_preview_is_kept(self):
        def touch(rows, key, **change):
            return lambda: rows()[key].update(change)

        tasks, events = lambda: self.world.tasks, lambda: self.world.events
        changes = {
            "todoist_task_create": lambda: tasks().update(x={**tasks()["t1"], "id": "x", "content": "new"}),
            "todoist_task_update": touch(tasks, "t1", updated_at="2", content="theirs"),
            "todoist_task_move": touch(tasks, "t1", updated_at="2"),
            "todoist_task_complete": touch(tasks, "t1", updated_at="2"),
            "todoist_task_reopen": touch(tasks, "t2", updated_at="2"),
            "todoist_comment_add": touch(tasks, "t1", note_count=1),
            "calendar_event_create": lambda: self.call("calendar_event_create"),  # someone else makes it first
            "calendar_event_update": touch(events, "event1", updated="2", summary="theirs"),
        }
        self.assertEqual(set(changes), set(WRITES))
        for op, change in changes.items():
            with self.subTest(op):
                self.setUp()
                key = self.key(op)
                change()
                self.world.sent.clear()
                answer = self.call(op, key=key)
                self.assertEqual((answer["status"], answer["written"], self.world.sent), ("target_changed", False, []))
                self.assertNotEqual(answer.get("key"), key)

    def test_the_store_is_capped_and_one_client_cannot_fill_it(self):
        gate = types.SimpleNamespace(gate=lambda op, args, who, orch: (args, None))
        with mock.patch.dict(sys.modules, {"lifeos.platform.native_first": gate}), mock.patch.object(sys.modules["lifeos.platform"], "native_first", gate, create=True):
            KEYS.install({"operations": []})
        self.addCleanup(vars(KEYS.CALLER).clear)

        def preview(who):  # calendar calls carry no client name: only the gate knows it
            gate.gate("calendar_event_update", {}, {"client": who}, None)
            return self.call("calendar_event_update", preview="yes")

        with mock.patch.object(KEYS, "MAX", 3), mock.patch.object(KEYS, "SHARE", 2):
            used = preview("greedy")["key"]
            first = self.call("calendar_event_update", key=used)
            self.world.events["event1"]["summary"] = "old"  # or the next preview has nothing to do
            preview("greedy")
            with self.assertRaisesRegex(ValueError, "too_many_previews"):
                preview("greedy")
            preview("other")
            with self.assertRaisesRegex(ValueError, "too_many_previews"):
                preview("third")
            gate.gate("calendar_event_update", {}, {"client": "greedy"}, None)
            self.assertEqual(self.call("calendar_event_update", key=used), {**first, "repeat": True})
            self.assertEqual(len(self.world.sent), 1)
            with mock.patch.object(KEYS, "clock", lambda: 4e9):  # expired keys are dropped first
                self.assertIn("key", preview("third"))
                self.assertEqual(len(KEYS.KEYS), 1)

    def test_a_stored_answer_has_a_size_limit(self):
        key = self.key("todoist_task_update")
        with mock.patch.object(KEYS, "ENTRY_MAX", 1):
            self.assertTrue(self.call("todoist_task_update", key=key)["verified"])
        self.assertEqual(self.call("todoist_task_update", key=key)["status"], "receipt_not_kept")
        self.assertEqual(len(self.world.sent), 1)

    def test_a_key_dies_with_time_a_restart_or_another_request(self):
        for drop, later in ((KEYS.KEYS.clear, KEYS.clock), (lambda: None, lambda: 4e9)):
            key = self.key("todoist_task_complete")
            drop()
            with mock.patch.object(KEYS, "clock", later), self.assertRaisesRegex(ValueError, "key_expired"):
                self.call("todoist_task_complete", key=key)
        key = self.key("todoist_task_update")
        with self.assertRaisesRegex(ValueError, "key_mismatch"):
            self.call("todoist_task_update", key=key, content="something else")
        with self.assertRaisesRegex(ValueError, "bad_argument"):
            self.call("todoist_task_update", key=key, preview="yes")
        self.assertEqual(self.world.sent, [])

    def test_an_unclear_answer_is_never_sent_again(self):
        for op in WRITES:
            for lose, reject, outcome in (("after", None, "done"), ("before", None, "unknown"), (None, 400, "not_done")):
                with self.subTest(op, outcome=outcome):
                    self.setUp()
                    key = self.key(op)
                    self.world.lose, self.world.reject = lose, reject
                    answers = [self.call(op, key=key), self.call(op, key=key)]
                    # the frozen calendar create itself reads the event back by its fixed id, and may post that id twice
                    self.assertLessEqual(len(self.world.sent), 2 if op == "calendar_event_create" else 1)
                    if op != "calendar_event_create":
                        self.assertEqual([a["write"] for a in answers], [outcome] * 2)
                    self.assertTrue(answers[1]["repeat"])

    def test_every_refusal_stays_and_leaves_the_key_usable(self):
        def before(client, op, args):
            if approved != [True]:
                raise TODOIST.GovernedError("approval_required")
            return {k: v for k, v in args.items() if k != "source"}, None

        approved = []
        self.tasks["guard"] = types.SimpleNamespace(tick=lambda: None, before=before, after=lambda *a: None)
        guard = {"lifeos.platform.todoist_guard": types.SimpleNamespace(CLIENTS=("codex",))}
        with mock.patch.dict(sys.modules, guard):
            key = self.call("todoist_task_move", preview="yes", _client="codex")["key"]
            with self.assertRaisesRegex(ValueError, "approval_required"):
                self.call("todoist_task_move", key=key, _client="codex")
            with self.assertRaisesRegex(ValueError, "verb_not_allowed"):
                self.call("todoist_task_move", preview="yes", _client="stranger")
            with self.assertRaisesRegex(ValueError, "key_mismatch"):
                self.call("todoist_task_move", key=key, _client="other")
            self.assertEqual(self.world.sent, [])
            approved.append(True)
            self.assertTrue(self.call("todoist_task_move", key=key, _client="codex")["verified"])
        self.tasks.update(writes_enabled=False, guard=None)
        with self.assertRaisesRegex(ValueError, "writes_disabled"):
            self.call("todoist_task_complete", preview="yes")
        with self.assertRaisesRegex(ValueError, "attendees_refused"):
            self.call("calendar_event_update", preview="yes", attendees="someone")
        self.world.events["event1"]["attendees"] = [{}]
        with self.assertRaisesRegex(ValueError, "has_attendees"):
            self.call("calendar_event_update", preview="yes")

    def test_the_eight_operations_gain_the_two_fields(self):
        names = [*WRITES, "todoist_tasks"]
        rows = KEYS.install({"operations": [{"name": n, "parameters": {}} for n in names]})["operations"]
        self.assertEqual({r["name"]: sorted(r["parameters"]) for r in rows}, {n: ["key", "preview"] if n in WRITES else [] for n in names})
        self.assertIn("write_keys.install(data)", (PLATFORM.parent / "buzz/gateway_ops.py").read_text())


if __name__ == "__main__":
    unittest.main()
