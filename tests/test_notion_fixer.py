import copy
import fcntl
import json
import os
from pathlib import Path
import http.client
import tempfile
import unittest
from unittest import mock

from notion import fixer

EDITED = "2026-12-01T00:00:00.000Z"


def ident(n):
    return f"{n:032x}"


def text(words):
    return {"type": "text", "text": {"content": words}, "plain_text": words}


class Killed(BaseException):
    """The process dies: nothing in the fixer may catch it."""


def block(n, kind, *parts):
    return {"id": ident(n), "type": kind, "has_children": False, kind: {"rich_text": list(parts)}}


class FakeNotion:
    """Pages and blocks in memory; every call that is not a read is recorded."""

    def __init__(self, pages, kids):
        self.pages, self.kids, self.calls, self.writes, self.next, self.mangle = pages, kids, 0, [], 1000, False
        self.trash, self.hook, self.drop = {}, None, None  # drop: (method, nth) whose reply is lost after it is done
        self.kill = None  # (nth write, True when it dies after Notion has done it)

    def _made(self, payload):
        self.next += 1
        kind = payload["type"]
        body = copy.deepcopy(payload[kind])
        for part in body.get("rich_text", []):
            if part["type"] != "text":
                continue
            words = part["text"]["content"]
            part["plain_text"] = words + "!" if self.mangle else words
        return {"id": ident(self.next), "type": kind, "has_children": False, kind: body}

    def _find(self, bid):
        for parent, blocks in self.kids.items():
            for n, b in enumerate(blocks):
                if b["id"] == bid:
                    return parent, n, b
        raise fixer.NotionError("http_404")

    def call(self, method, path, body=None, tries=4):
        self.calls += 1
        if method != "GET":
            self.writes.append(method)
        dies = self.kill if method != "GET" and self.kill and self.kill[0] == len(self.writes) else None
        if dies and not dies[1]:
            raise Killed
        out = copy.deepcopy(self._do(method, path.split("?")[0].strip("/").split("/"), body))  # JSON, as Notion sends
        if dies:
            raise Killed
        if self.drop == (method, self.writes.count(method)):
            raise fixer.NotionError("network")
        return out

    def _do(self, method, parts, body):
        if parts[0] == "comments":
            return {"results": []}
        if method == "GET" and parts[0] in ("pages", "data_sources"):
            if parts[1] not in self.pages:
                raise fixer.NotionError("http_404")
            return self.pages[parts[1]]
        if method == "GET" and parts[-1] == "children":
            return {"results": self.kids.get(parts[1], []), "has_more": False}
        if method == "GET":
            return self._find(parts[1])[2]
        if method == "POST":
            self.next += 1
            child = ident(self.next)
            title = body["properties"]["title"]["title"][0]["text"]["content"]
            self.kids.setdefault(body["parent"]["page_id"], []).append(
                {"id": child, "type": "child_page", "has_children": True, "child_page": {"title": title}})
            hook, self.hook = self.hook, None
            if hook:
                hook(self)
            return {"id": child}
        if parts[-1] == "children":
            made = [self._made(p) for p in body["children"]]
            self.kids.setdefault(parts[1], []).extend(made)
            return {"results": made}
        if method == "DELETE":
            parent, n, b = self._find(parts[1])
            self.trash[b["id"]] = (parent, self.kids[parent].pop(n))
            return {}
        if "in_trash" in body and parts[0] == "blocks":  # Notion may put a restored block last
            if parts[1] in self.trash:
                parent, b = self.trash.pop(parts[1])
                self.kids[parent].append(b)
            return {}
        if parts[0] == "pages" and "properties" in body:
            self.pages[parts[1]].setdefault("properties", {})["Name"] = {"type": "title", "title": [
                {**p, "plain_text": p["text"]["content"]} for p in body["properties"]["title"]["title"]]}
            return {}
        if parts[0] == "pages" and body.get("in_trash") is False:
            self.pages[parts[1]]["in_trash"] = False
            return {}
        if parts[0] == "pages":  # a split's own new page trashed on put-back
            parent, n, _ = self._find(parts[1])
            del self.kids[parent][n]
            return {}
        kind = next(iter(body))
        self._find(parts[1])[2][kind]["rich_text"] = [
            {**p, "plain_text": p["text"]["content"] if p["type"] == "text" else "old notes"}  # Notion fills it in
            for p in body[kind]["rich_text"]]
        return {}


OLD = fixer._digest("old notes")  # the title key the scan would make


def world():
    """A root page; a long page with two headings; a page linking to a trashed one."""
    root, big, gone, linker = (ident(n) for n in (1, 2, 3, 4))
    rec = lambda parent, key, **more: {  # noqa: E731
        "parent": ["page_id", parent], "parent_page": parent, "title_key": key, "edited": EDITED, "ok": True,
        "blocks": 1, **more}
    manifest = {"pages": {
        root: {**rec("", "k-root"), "parent": ["workspace", ""], "parent_page": ""},
        big: rec(root, "k-big", chars=40_000, chars_v=2),
        gone: rec(root, OLD, trashed=True),
        linker: rec(root, "k-linker", links=[gone]),
        ident(5): rec(root, OLD),
    }}
    page = lambda parent: {"last_edited_time": EDITED, "parent": parent}  # noqa: E731
    pages = {
        root: page({"type": "workspace", "workspace": True}),
        big: page({"type": "page_id", "page_id": root}),
        gone: {**page({"type": "page_id", "page_id": root}), "in_trash": True},
        linker: page({"type": "page_id", "page_id": root}),
        ident(5): {**page({"type": "page_id", "page_id": root}),
                   "properties": {"title": {"type": "title", "title": [text("Old  Notes")]}}},
    }
    mention = {"type": "mention", "mention": {"type": "page", "page": {"id": gone}}, "plain_text": "old notes"}
    kids = {
        big: [block(10, "heading_2", text("One")), block(11, "paragraph", text("first")),
              block(12, "heading_2", text("Two")), block(13, "paragraph", text("second"))],
        linker: [block(20, "paragraph", text("see "), mention)],
    }
    policy = {"protected": {ident(90): {}}, "creative": {ident(91): {}}, "system": {ident(92): "canon"}}
    return manifest, policy, FakeNotion(pages, kids)


class FixerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.backups = os.path.join(self.dir, "saved")
        os.mkdir(self.backups)
        self.env = {"NOTION_FIXER_STATE": os.path.join(self.dir, "state.json"),
                    "LIFEOS_NOTION_IDS": json.dumps({"canon": ident(92)})}

    def run_fixer(self, fake, manifest, policy, apply=False, fill=60, **env):
        return fixer.run(manifest, policy, fake, apply, {**self.env, **env}, fill_seconds=fill)

    def test_preview_changes_nothing_and_prints_no_ids(self):
        manifest, policy, fake = world()
        summary = self.run_fixer(fake, manifest, policy)
        self.assertEqual(summary["mode"], "preview")
        self.assertEqual(summary["would_change"], {"split_at_headings": 1, "relink": 1})
        self.assertEqual(fake.writes, [])
        out = json.dumps(summary)
        self.assertFalse([n for n in range(1, 100) if ident(n) in out])

    def test_apply_is_refused_without_switch_backup_folder_or_lock(self):
        manifest, policy, fake = world()
        self.assertEqual(self.run_fixer(fake, manifest, policy, True)["reason"], "switch_off")
        on = {fixer.SWITCH: "on"}
        self.assertEqual(self.run_fixer(fake, manifest, policy, True, **on)["reason"], "backup_dir_missing_or_in_repo")
        inside = {**on, "NOTION_FIXER_BACKUP_DIR": str(Path(fixer.__file__).parent)}
        self.assertEqual(self.run_fixer(fake, manifest, policy, True, **inside)["reason"], "backup_dir_missing_or_in_repo")
        with open(self.env["NOTION_FIXER_STATE"] + ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.run_fixer(fake, manifest, policy)["reason"], "another_run_holds_the_lock")
        self.assertEqual(fake.writes, [])

    def test_a_protected_or_unreadable_parent_is_a_skip(self):
        for parent, reason in ((ident(90), "protected_or_creative"), (ident(77), "parent_chain_incomplete")):
            manifest, policy, fake = world()
            fake.pages[ident(2)]["parent"] = {"type": "page_id", "page_id": parent}
            summary = self.run_fixer(fake, manifest, policy, NOTION_FIXER_STATE=os.path.join(self.dir, reason))
            self.assertEqual(summary["skipped"].get(reason), 1)
            self.assertNotIn("split_at_headings", summary["would_change"])

    def test_split_waits_for_every_web_link_and_skips_a_linked_page(self):
        manifest, policy, fake = world()
        summary = self.run_fixer(fake, manifest, policy, fill=0)
        self.assertEqual(summary["skipped"].get("links_by_address_not_scanned"), 1)
        self.assertTrue(summary["links_by_address"]["splits_wait"])
        manifest, policy, fake = world()
        fake.kids[ident(4)].append({"id": ident(21), "type": "bookmark", "has_children": False,
                                    "bookmark": {"url": f"https://www.notion.so/Big-{ident(2)}"}})
        summary = self.run_fixer(fake, manifest, policy)
        self.assertFalse(summary["links_by_address"]["splits_wait"])
        self.assertEqual(summary["would_change"].get("split_at_headings"), 1)  # the whole page keeps its address
        manifest, policy, fake = world()
        fake.kids[ident(4)].append({"id": ident(21), "type": "bookmark", "has_children": False,
                                    "bookmark": {"url": f"https://www.notion.so/Big-{ident(2)}#{ident(13)}"}})
        summary = self.run_fixer(fake, manifest, policy, NOTION_FIXER_STATE=os.path.join(self.dir, "block"))
        self.assertEqual(summary["skipped"].get("linked_at_a_block"), 1)

    def test_apply_saves_a_copy_splits_puts_back_a_failed_proof_and_keeps_the_day_limit(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        original = fixer._lines([{"block": b, "kids": []} for b in fake.kids[ident(2)]])
        fake.mangle = True
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual(summary["changed"], {"put_back": 1, "relinked": 1})
        self.assertEqual(fixer._lines([{"block": b, "kids": []} for b in fake.kids[ident(2)]]), original)
        self.assertEqual(len(os.listdir(self.backups)), 2)
        os.remove(self.env["NOTION_FIXER_STATE"])
        manifest, policy, fake = world()
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual(summary["changed"], {"split": 1, "relinked": 1})
        self.assertEqual(main_page(fake), ["One", "[One]", "Two", "[Two]"])
        state = Path(self.env["NOTION_FIXER_STATE"])
        state.write_text(json.dumps({**json.loads(state.read_text()), "changed": fixer.MAX_PER_DAY}))
        manifest, policy, fake = world()
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual((summary["changed"], fake.writes), ({}, []))


    def test_an_edit_while_copying_stays_and_a_lost_reply_puts_the_page_back_in_order(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        fake.hook = lambda f: f.kids[ident(2)][1]["paragraph"]["rich_text"].append(text(" and more"))
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual(summary["changed"].get("page_changed_while_staging"), 1)
        self.assertEqual([fixer._text(b) for b in fake.kids[ident(2)]], ["One", "first and more", "Two", "second"])
        os.remove(self.env["NOTION_FIXER_STATE"])
        manifest, policy, fake = world()
        before = [b["id"] for b in fake.kids[ident(2)]]
        fake.drop = ("DELETE", 2)
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual(summary["changed"].get("put_back"), 1)
        self.assertEqual([b["id"] for b in fake.kids[ident(2)]], before)

    def test_a_dropped_connection_is_a_notion_error_and_a_write_is_sent_once(self):
        client = fixer.Client("t")
        cut = mock.MagicMock()
        cut.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"")
        for failure in ({"side_effect": http.client.RemoteDisconnected()}, {"return_value": cut}):
            for method, sent in (("GET", 2), ("PATCH", 1)):
                with mock.patch.object(fixer.urllib.request, "urlopen", **failure) as opened, \
                        mock.patch.object(fixer.time, "sleep"):
                    with self.assertRaises(fixer.NotionError):
                        client.call(method, "/pages/x", None if method == "GET" else {}, tries=2)
                    self.assertEqual(opened.call_count, sent)


    def test_a_lost_create_reply_trashes_only_pages_the_run_got_an_id_for_and_is_reported(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        fake.hook = lambda f: f.kids[ident(2)].append(  # someone else's page, made during the split
            {"id": ident(30), "type": "child_page", "has_children": True, "child_page": {"title": "Two"}})
        fake.drop = ("POST", 2)
        summary = self.run_fixer(fake, manifest, policy, True, **on)
        self.assertEqual(summary["changed"].get("lost_subpage_check"), 1)
        kept = fake.kids[ident(2)]
        self.assertEqual([fixer._text(b) for b in kept if b["type"] != "child_page"], ["One", "first", "Two", "second"])
        self.assertEqual([b["child_page"]["title"] for b in kept if b["type"] == "child_page"], ["Two", "Two"])


    def test_a_restore_after_a_split_killed_in_the_old_version_takes_the_ids_from_its_journal(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        fake.pages[ident(2)]["properties"] = {"Name": {"type": "title", "title": [text("Big page")]}}
        before = [b["id"] for b in fake.kids[ident(2)]]
        self.assertEqual(self.run_fixer(fake, manifest, policy, True, **on)["changed"], {"split": 1, "relinked": 1})
        path = os.path.join(self.backups, next(f for f in os.listdir(self.backups) if f.startswith(ident(2))))
        with open(path) as handle:
            copy = json.load(handle)
        self.assertTrue(copy["made"] and copy["headings"])
        with open(path, "w") as handle:  # the old version had not yet written what it made into the copy, only into its journal
            json.dump({**copy, "made": [], "headings": []}, handle)
        with open(self.env["NOTION_FIXER_STATE"] + ".journal", "w") as handle:
            json.dump({"page": copy["page_id"], "saved": path, "made": copy["made"], "headings": copy["headings"]}, handle)
        done = fixer.restore(path, fake, self.env["NOTION_FIXER_STATE"])
        self.assertEqual(done["result"], "restored")
        self.assertEqual([b["id"] for b in fake.kids[ident(2)]], before)
        self.assertFalse(os.path.exists(self.env["NOTION_FIXER_STATE"] + ".journal"))

    def test_only_a_whole_policy_list_opens_the_gate_whatever_the_environment_holds(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        bare = {k: v for k, v in policy.items() if k != "system"}
        for listed in ({}, {"system": {}}, {"system": []}, {"system": {"not-an-id": "x"}},
                       {"system": {ident(2): "a rule page", "not-an-id": "x"}}):
            self.assertEqual(self.run_fixer(fake, manifest, {**bare, **listed}, True, **on)["reason"], "system_ids_missing")
        self.assertEqual(fake.writes, [])
        summary = self.run_fixer(fake, manifest, {**bare, "system": {ident(2): "a rule page"}}, True, **on)
        self.assertEqual((summary["changed"], summary["system_ids"]), ({"relinked": 1}, "known"))

    def test_the_report_names_the_pages_and_a_restore_puts_a_split_back_for_good(self):
        on = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": self.backups}
        manifest, policy, fake = world()
        policy["report_page"] = ident(80)
        fake.pages[ident(2)]["properties"] = {"Name": {"type": "title", "title": [text("Big page")]}}
        before = [b["id"] for b in fake.kids[ident(2)]]
        self.assertEqual(self.run_fixer(fake, manifest, policy, True, **on)["changed"], {"split": 1, "relinked": 1})
        self.assertIn("Big page", fake.kids[ident(80)][0]["paragraph"]["rich_text"][0]["plain_text"])
        copy_of_big = next(f for f in os.listdir(self.backups) if f.startswith(ident(2)))
        done = fixer.restore(os.path.join(self.backups, copy_of_big), fake, self.env["NOTION_FIXER_STATE"])
        self.assertEqual(done["result"], "restored")
        self.assertEqual([b["id"] for b in fake.kids[ident(2)]], before)
        fake.kids[ident(2)][1]["paragraph"]["rich_text"].append(text(" more"))  # the read-back is not the saved copy
        done = fixer.restore(os.path.join(self.backups, copy_of_big), fake, self.env["NOTION_FIXER_STATE"])
        self.assertEqual(done["result"], "restore_unverified")
        fake.kids[ident(2)][1]["paragraph"]["rich_text"].pop()
        linker = next(f for f in os.listdir(self.backups) if f.startswith(ident(4)))
        done = fixer.restore(os.path.join(self.backups, linker), fake, self.env["NOTION_FIXER_STATE"])
        self.assertEqual(done["result"], "restored")
        fake.writes.clear()
        self.run_fixer(fake, manifest, policy, True, **on)
        self.assertNotIn("POST", fake.writes)


def main_page(fake):
    return [f"[{b['child_page']['title']}]" if b["type"] == "child_page" else fixer._text(b) for b in fake.kids[ident(2)]]


def subpages(fake):
    return [b for child in fake.kids[ident(2)] if child["type"] == "child_page" for b in fake.kids[child["id"]]]


def long_world(kind="paragraph", words="word " * 900):
    """The long page with one block too long to write: bold words with a link in the middle of it."""
    manifest, policy, fake = split_only()
    bold = {**text("see this " * 250), "annotations": {"bold": True}}
    bold["text"]["link"] = {"url": "https://example.com/a"}
    fake.kids[ident(2)][1] = block(11, kind, text(words), bold, text("end of it"))
    return manifest, policy, fake


class LongBlockAndDeadLinkTests(unittest.TestCase):
    def setUp(self):
        where = tempfile.mkdtemp()
        os.mkdir(os.path.join(where, "saved"))
        self.env = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": os.path.join(where, "saved"),
                    "NOTION_FIXER_STATE": os.path.join(where, "state.json")}

    def run_on(self, manifest, policy, fake):
        return fixer.run(manifest, policy, fake, True, self.env, fill_seconds=60)

    def trees(self, blocks):
        return [{"block": b, "kids": []} for b in blocks]

    def test_a_long_block_is_cut_between_words_with_every_word_format_and_link_kept(self):
        manifest, policy, fake = long_world()
        before = fixer._runs(self.trees(fake.kids[ident(2)]))
        self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"split": 1})
        after = subpages(fake)
        self.assertEqual(fixer._runs(self.trees(after)), before)
        cut = [fixer._text(b) for b in after[1:-2]]
        self.assertGreater(len(cut), 1)
        self.assertTrue(all(len(c) <= fixer.TEXT_PIECE_MAX for c in cut))
        self.assertTrue(all(c.endswith(" ") for c in cut[:-1]))

    def test_emoji_are_counted_twice_as_notion_counts_them(self):
        manifest, policy, fake = long_world(words="\U0001F600\U0001F600 " * 900)
        before = fixer._runs(self.trees(fake.kids[ident(2)]))
        self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"split": 1})
        after = subpages(fake)
        self.assertEqual(fixer._runs(self.trees(after)), before)
        units = [len(p["plain_text"].encode("utf-16-le")) // 2 for b in after for p in fixer._parts(b)]
        self.assertLessEqual(max(units), fixer.TEXT_PIECE_MAX)

    def test_a_copy_that_looks_different_is_put_back(self):
        person = {"type": "mention", "mention": {"type": "user", "user": {"id": ident(70)}}, "plain_text": "@A"}
        formula = {"type": "equation", "equation": {"expression": "a+b"}, "plain_text": "a+b"}

        def other_person(body):
            body["rich_text"][-2]["mention"]["user"]["id"] = ident(71)

        def other_formula(body):
            body["rich_text"][-1]["equation"]["expression"] = "a-b"

        for kind, settings, change in (
                ("callout", {"color": "red"}, lambda body: body.update(color="blue")),
                ("callout", {"icon": {"type": "emoji", "emoji": "A"}}, lambda body: body.pop("icon")),
                ("code", {"language": "python"}, lambda body: body.update(language="ruby")),
                ("to_do", {"checked": True}, lambda body: body.update(checked=False)),
                ("paragraph", {}, other_person), ("paragraph", {}, other_formula)):
            with self.subTest(kind=kind, settings=settings):
                manifest, policy, fake = split_only()
                fake.kids[ident(2)][1] = block(11, kind, text("first "), copy.deepcopy(person), copy.deepcopy(formula))
                fake.kids[ident(2)][1][kind].update(settings)
                made = fake._made

                def altered(payload, made=made, kind=kind, change=change):
                    payload = copy.deepcopy(payload)
                    if payload["type"] == kind:
                        change(payload[kind])
                    return made(payload)

                fake._made = altered
                self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"put_back": 1})
                fake._made = lambda payload: altered(payload, change=lambda body: None)
                os.remove(self.env["NOTION_FIXER_STATE"])
                self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"split": 1})
                os.remove(self.env["NOTION_FIXER_STATE"])

    def test_a_block_that_cannot_be_cut_exactly_is_left(self):
        for world_args in (("numbered_list_item",), ("to_do",), ("paragraph", "x" * 2500)):
            manifest, policy, fake = long_world(*world_args)
            self.assertEqual(self.run_on(manifest, policy, fake)["skipped"].get("long_text_piece"), 1)
            self.assertEqual(fake.writes, [])
            os.remove(self.env["NOTION_FIXER_STATE"])

    def test_a_kill_after_a_long_block_was_copied_is_still_put_back(self):
        manifest, policy, fake = long_world()
        before = [(b["id"], fixer._text(b)) for b in fake.kids[ident(2)]]
        fake.kill = (3, True)
        with self.assertRaises(Killed):
            self.run_on(manifest, policy, fake)
        fake.kill, fake.writes = None, []
        self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"split_put_back": 1})
        self.assertEqual([(b["id"], fixer._text(b)) for b in fake.kids[ident(2)]], before)

    def test_a_dead_link_with_no_replacement_is_kept_and_listed_for_jim(self):
        manifest, policy, fake = world()
        del manifest["pages"][ident(5)]
        manifest["pages"][ident(2)]["chars"] = 0
        manifest["pages"][ident(6)] = {**manifest["pages"][ident(3)], "title_key": "k-none"}  # 404 when opened
        fake.pages[ident(3)]["properties"] = {"Name": {"type": "title", "title": [text("Old part")]}}
        for n, target in enumerate((ident(3), ident(6))):
            linked = text("words")
            linked["text"]["link"] = {"url": f"https://www.notion.so/{target}"}
            fake.kids[ident(4)].append(block(21 + n, "paragraph", linked))
        before = copy.deepcopy(fake.kids[ident(4)])
        report = []
        summary = fixer.run(manifest, policy, fake, True, self.env, report=report, fill_seconds=60)
        self.assertEqual((fake.writes, fake.kids[ident(4)]), ([], before))
        self.assertEqual(summary["for_jim"], {"for_jim_dead_link": 1})
        kept = next(row["links"] for row in report if "links" in row)
        self.assertEqual({(k["title"], k["state"].split(" (")[0]) for k in kept},
                         {("Old part", "still in the Trash, can be restored"), ("", "cannot be opened")})
        manifest, policy, fake = world()
        manifest["pages"][ident(2)]["chars"] = 0
        fake.pages[ident(5)]["in_trash"] = True  # the replacement went to the trash after the scan
        self.assertEqual(self.run_on(manifest, policy, fake)["for_jim"], {"for_jim_dead_link": 1})
        self.assertEqual(fake.writes, [])
        renamed = {"properties": {"title": {"type": "title", "title": [text("Something else")]}}}
        for since_the_scan in (renamed, {"parent": {"type": "page_id", "page_id": ident(2)}}):  # renamed, or moved
            manifest, policy, fake = world()
            manifest["pages"][ident(2)]["chars"] = 0
            fake.pages[ident(5)].update(since_the_scan)
            self.assertEqual(self.run_on(manifest, policy, fake)["for_jim"], {"for_jim_dead_link": 1})
            self.assertEqual(fake.writes, [])
        manifest, policy, fake = world()  # both under one block that the scan never traced to its page
        manifest["pages"][ident(2)]["chars"] = 0
        for n in (3, 5):
            manifest["pages"][ident(n)].update(parent=["block_id", ident(50)], parent_page="")
        fake.pages[ident(5)]["parent"] = {"type": "block_id", "block_id": ident(50)}
        self.assertEqual(self.run_on(manifest, policy, fake)["for_jim"], {"for_jim_dead_link": 1})
        self.assertEqual(fake.writes, [])

    def test_a_system_page_holds_itself_and_not_the_pages_below_it(self):
        manifest, policy, fake = world()
        policy["system"] = {ident(1): "the root page", ident(2): "a rule page"}
        self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"relinked": 1})  # below the root, not held
        self.assertEqual([fixer._text(b) for b in fake.kids[ident(2)]], ["One", "first", "Two", "second"])
        fake.pages[ident(40)] = {"parent": {"type": "data_source_id", "data_source_id": ident(41)}}
        fake.pages[ident(41)] = {"parent": {"type": "database_id", "database_id": ident(42)}}  # the listed database
        with self.assertRaises(fixer.Skip) as held:
            fixer._fresh(fake, ident(40), {}, fixer.Holds((), {ident(42)}))
        self.assertEqual(held.exception.reason, "protected_or_creative")

    def test_a_subpage_lost_by_a_change_is_brought_back_and_the_change_undone(self):
        manifest, policy, fake = world()
        manifest["pages"][ident(2)]["chars"] = 0
        fake.kids[ident(4)].append({"id": ident(30), "type": "child_page", "has_children": True,
                                    "child_page": {"title": "Part"}})
        fake.pages[ident(30)] = {"parent": {"type": "page_id", "page_id": ident(4)}}
        before = copy.deepcopy(fake.kids[ident(4)])
        real = fake.call

        def trashes_the_part(method, path, body=None, tries=4):
            if method == "PATCH" and path.startswith("/blocks/"):
                fake.pages[ident(30)].setdefault("in_trash", True)
            return real(method, path, body, tries)

        fake.call = trashes_the_part
        self.assertEqual(self.run_on(manifest, policy, fake)["changed"], {"put_back": 1})
        self.assertFalse(fake.pages[ident(30)]["in_trash"])
        self.assertEqual(fixer._lines([{"block": b, "kids": []} for b in fake.kids[ident(4)]]),
                         fixer._lines([{"block": b, "kids": []} for b in before]))
        fake.call, fake.writes, fake.drop = real, [], ("PATCH", 1)  # a title is set and the reply is lost
        fake.pages[ident(30)]["in_trash"] = True
        plan = {"action": "title_from_heading", "pages": [ident(4)], "page": {"properties": {}}, "title": "New",
                "trees": [{"block": fake.kids[ident(4)][-1], "kids": []}]}
        self.assertEqual(fixer._change(fake, plan), "put_back")
        self.assertEqual(fixer.page_title(fake.pages[ident(4)]), "")
        self.assertFalse(fake.pages[ident(30)]["in_trash"])


class SplitRuleTests(unittest.TestCase):
    """One test per rule, and one for a page outside the work areas."""

    def split(self, blocks, areas=True):
        manifest, policy, fake = split_only()
        if areas:
            policy["work_areas"] = {ident(1): "Product & Development"}
        fake.kids[ident(2)] = list(blocks)
        where = tempfile.mkdtemp()
        os.mkdir(os.path.join(where, "saved"))
        env = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": os.path.join(where, "saved"),
               "NOTION_FIXER_STATE": os.path.join(where, "state.json")}
        report = []
        fixer.run(manifest, policy, fake, False, env, report=report, fill_seconds=60)
        would = next((r for r in report if "rule" in r), {})
        summary = fixer.run(manifest, policy, fake, True, env, fill_seconds=60)
        return fake, would, summary

    def check(self, blocks, rule, headings, intro):
        fake, would, summary = self.split(blocks)
        self.assertEqual((would.get("rule"), would.get("parts"), would.get("headings")), (rule, len(headings), headings))
        self.assertEqual(summary["changed"], {"split": 1})
        self.assertEqual(main_page(fake), intro + [row for h in headings for row in (h, f"[{h}]")])
        self.assertEqual([fixer._line(b) for b in blocks[len(intro):]], [fixer._line(b) for b in subpages(fake)])

    def test_headings_keep_the_text_before_them_as_introduction_and_number_repeats(self):
        blocks = [block(10, "paragraph", text("why this exists")), block(11, "heading_2", text("Notes")),
                  block(12, "paragraph", text("first")), block(13, "heading_2", text("Notes")),
                  block(14, "paragraph", text("second"))]
        self.check(blocks, "headings", ["Notes (1)", "Notes (2)"], ["why this exists"])

    def test_the_pages_own_marks_become_the_headings(self):
        bold = lambda words: {**text(words), "annotations": {"bold": True}}  # noqa: E731
        blocks = [block(10, "paragraph", text("intro")), block(11, "paragraph", bold("Where we are")),
                  block(12, "paragraph", text("first")), block(13, "paragraph", bold("What is next")),
                  block(14, "paragraph", text("second"))]
        self.check(blocks, "marks", ["Where we are", "What is next"], ["intro"])
        kinds = [fixer._mark_kind(block(1, kind, text(words))) for kind, words in (
            ("paragraph", "2. Scope"), ("paragraph", "March 3, 2026 — call"), ("toggle", "Details"),
            ("callout", "Note"), ("paragraph", "Marathon 3"), ("paragraph", "1. We did it."))]
        self.assertEqual(kinds + [fixer._mark_kind(block(1, "divider"))],
                         ["numbered", "date", "toggle", "callout", "", "", "divider"])

    def test_a_page_without_marks_is_cut_by_size_and_never_inside_a_list(self):
        blocks = [block(10, "paragraph", text("alpha " * 500)),
                  *[block(11 + n, "bulleted_list_item", text("item " * 600)) for n in range(4)],
                  block(15, "paragraph", text("omega " * 1500))]
        headings = [f"Part 1 of 2: {' '.join(['alpha'] * 8)}", f"Part 2 of 2: {' '.join(['omega'] * 8)}"]
        fake, would, summary = self.split(blocks)
        self.assertEqual((would["rule"], would["headings"], summary["changed"]), ("size", headings, {"split": 1}))
        self.assertEqual([len(fake.kids[b["id"]]) for b in fake.kids[ident(2)] if b["type"] == "child_page"], [10, 5])  # long blocks cut too
        runs = lambda found: fixer._runs([{"block": b, "kids": []} for b in found])  # noqa: E731
        self.assertEqual(runs(blocks), runs(subpages(fake)))

    def test_one_line_and_one_very_long_code_block_is_cut_inside_the_block(self):
        lines = "".join(f"[step_{n}] = run(value)\\nthen check the result\n" for n in range(1000))[:50_000]
        code = block(11, "code", *[text(lines[n:n + 2000]) for n in range(0, len(lines), 2000)])
        code["code"]["language"] = "python"
        blocks = [block(10, "paragraph", text("the prompt")), code]
        fake, would, summary = self.split(blocks)
        self.assertEqual((would["rule"], would["parts"], summary["changed"]), ("size", 4, {"split": 1}))
        for heading in would["headings"]:
            self.assertRegex(heading, r"^Part \d of 4: \w")
            self.assertLessEqual(len(heading), 60)
            self.assertNotIn("\\", heading)
        pages = [fake.kids[b["id"]] for b in fake.kids[ident(2)] if b["type"] == "child_page"]
        self.assertLessEqual(max(sum(len(fixer._text(b)) for b in page) for page in pages), fixer.PART_CHARS)
        copies = [b for b in subpages(fake) if b["type"] == "code"]
        self.assertEqual({b["code"]["language"] for b in copies}, {"python"})
        self.assertEqual("".join(fixer._text(b) for b in copies), lines)
        self.assertTrue(all(fixer._ends_line(fixer._text(b)) for b in copies[:-1]))

    def test_a_split_that_would_leave_a_part_too_long_is_not_made(self):
        blocks = [block(10 + n, "bulleted_list_item", text("item " * 300)) for n in range(30)]
        blocks.append(block(50, "paragraph", text("after the list " * 100)))
        fake, would, summary = self.split(blocks)
        self.assertEqual((would, fake.writes, summary["for_jim"]), ({}, [], {"for_jim_part_too_long": 1}))

    def test_a_long_page_outside_the_work_areas_is_left_and_asked_about(self):
        blocks = [block(10, "paragraph", text("chapter " * 2000)), block(11, "paragraph", text("more " * 2000))]
        fake, would, summary = self.split(blocks, areas=False)
        self.assertEqual((would, fake.writes, summary["changed"]), ({}, [], {}))
        self.assertEqual(summary["for_jim"], {"for_jim_ask_creative": 1})


def split_only():
    manifest, policy, fake = world()
    manifest["pages"][ident(4)]["links"] = []
    return manifest, policy, fake


class KilledSplitTests(unittest.TestCase):
    def setUp(self):
        self.manifest, self.policy, _ = split_only()
        self.original = self.page(split_only()[2])

    def page(self, fake):
        return [(b["id"], fixer._line(b)) for b in fake.kids[ident(2)]]

    def start(self):
        where = tempfile.mkdtemp()
        os.mkdir(os.path.join(where, "saved"))
        self.env = {fixer.SWITCH: "on", "NOTION_FIXER_BACKUP_DIR": os.path.join(where, "saved"),
                    "NOTION_FIXER_STATE": os.path.join(where, "state.json")}
        return split_only()[2]

    def run_on(self, fake):
        fake.kill_done = True
        return fixer.run(self.manifest, self.policy, fake, True, self.env, fill_seconds=60)

    def killed(self, kill):
        fake = self.start()
        fake.kill = kill
        with self.assertRaises(Killed):
            self.run_on(fake)
        fake.kill, fake.writes = None, []
        return fake

    def open_entry(self):
        return os.path.exists(self.env["NOTION_FIXER_STATE"] + ".journal")

    def test_a_kill_at_every_write_is_settled_or_stops_and_nothing_is_doubled(self):
        fake = self.start()
        self.assertEqual(self.run_on(fake)["changed"], {"split": 1})
        writes = list(fake.writes)
        self.assertEqual(sorted(set(writes)), ["DELETE", "PATCH", "POST"])
        for nth, method in enumerate(writes, 1):
            for after in (False, True):
                with self.subTest(nth=nth, method=method, after=after):
                    fake = self.killed((nth, after))
                    state = json.loads(Path(self.env["NOTION_FIXER_STATE"]).read_text())
                    self.assertEqual((state["changed"], self.open_entry()), (3, True))  # the page and its two new ones
                    summary = self.run_on(fake)
                    # a page, or the heading appended before it, was made and its id never came back: a person looks
                    if after and (method == "POST" or writes[nth:nth + 1] == ["POST"]):
                        self.assertEqual((summary["why"], fake.writes), ("unknown_block_on_page", []))
                        self.assertEqual(self.page(fake)[:4], self.original)
                        self.assertEqual(self.run_on(fake)["reason"], "split_not_settled")
                        self.assertEqual(fake.writes, [])
                        self.assertEqual(fixer.checked(self.env["NOTION_FIXER_STATE"])["result"], "closed")
                        self.assertNotIn("split_at_headings", self.run_on(fake)["would_change"])
                    else:
                        self.assertEqual(summary["changed"], {"split_put_back": 1})
                        self.assertNotIn("POST", fake.writes)  # not tried again in the run that settles it
                        self.assertEqual((self.page(fake), self.open_entry()), (self.original, False))

    def test_a_kill_while_settling_is_settled_by_the_run_after(self):
        fake = self.start()
        self.run_on(fake)
        last = len(fake.writes)  # every new page made and every block removed
        fake = self.killed((last, True))
        self.assertEqual(self.run_on(fake)["changed"], {"split_put_back": 1})
        for nth in range(1, len(fake.writes) + 1):
            with self.subTest(nth=nth):
                fake = self.killed((last, True))
                fake.kill = (nth, True)
                with self.assertRaises(Killed):
                    self.run_on(fake)
                fake.kill, fake.writes = None, []
                self.assertEqual(self.run_on(fake)["changed"], {"split_put_back": 1})
                self.assertEqual(self.page(fake), self.original)

    def test_words_added_after_a_kill_are_kept_and_nothing_more_is_changed(self):
        for edit, why in (("copy", "copy_was_edited"), ("page", "page_was_edited")):
            fake = self.killed((3, True))  # one new page made and filled, the source not yet touched
            child = next(b["id"] for b in fake.kids[ident(2)] if b["type"] == "child_page")
            target = fake.kids[child][1] if edit == "copy" else fake.kids[ident(2)][1]
            target["paragraph"]["rich_text"].append(text(" and more"))
            self.assertEqual((self.run_on(fake)["why"], fake.writes), (why, []))


if __name__ == "__main__":
    unittest.main()
