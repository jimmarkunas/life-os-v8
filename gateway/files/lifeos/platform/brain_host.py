"""The link to the V8 brain (life-os-v8, `brain/`): its four read-only tools run inside this gateway, with the logins it has.

V8 decides nothing about access. `Host.scope` works out the caller's workspaces from the live grants on every call: a grant
of `brain_find` in a tenant is the right to read that workspace. The code comes in the release under vendor/
(gateway/release.py); without it the tools say unavailable and the gateway starts."""

import base64
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lifeos.platform import app_chats, drive_text, google_read, limits, memory_honcho, pdf_text
from lifeos.platform.clock import CT
from lifeos.platform.gate import authorization_gate, mcp_access
from lifeos.platform.graph import graph_aura, graph_connected, graph_workspace as gw
from lifeos.platform.notion.notion_adapter import Client

TENANT = {"personal": "Personal", "bytalos": "Bytalos", "tgp": "TGP"}
GRANT = "brain_find"
CALLS_TO_SPEED_UP = 20  # so many Notion answers in a row undo one slowdown
STATE = {}
QUERY = re.compile(r"/data_sources/[0-9a-f-]{32,36}/query")
NOT_A_READ = re.compile(
    r"\b(?:CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|FOREACH|INSERT)\b|\bCALL\s*[\w{(]|\bLOAD\s+CSV\b", re.IGNORECASE
)
MAX_FILE = 200_000  # characters of one file
DRIVE_SECONDS, SCREENING = 25, 3  # one Drive read of a PDF ends by the first; the second, its last part, is for the screening
NO_TEXT = {  # why the frozen reader gives no text -> the word the brain shows; no text and no note is an empty file
    "not_a_text_file": "file_type",
    "not_a_readable_workbook": "unreadable",
    "not_a_readable_document": "unreadable",
    None: "empty",
}
USE_INSTEAD = (
    "You hold the brain, and this older tool gives a partial answer that can be wrong. Ask brain_map, brain_find, "
    "brain_search and brain_read before you reply to Jim: they give the full answer."
)
MAX_POINTED = 250_000  # characters; the gateway refuses a reply over 262,144, so an answer near that goes out as it is
OPS = {
    row["name"]: (row["summary"], {k: (v["type"], v["required"]) for k, v in row["parameters"].items()})
    for listed in ("gateway_ops.json", "gateway_ops_v8.json")  # V7's frozen list, then V8's own
    for row in json.loads((Path(__file__).parents[1] / "buzz" / listed).read_text())["operations"]
    if row["name"].startswith(("brain_", "app_chat")) or row["name"] in ("goals_save", "test_brain")
}


class BrainError(ValueError):
    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def plain_reads(statements):
    """V8's fixed graph statements, each one a plain read; one that is not stops the brain, whatever V8 says it is."""
    if any(not s.startswith("MATCH ") or NOT_A_READ.search(s) for s in statements):
        raise BrainError("access_denied")
    return frozenset(statements)


def v8():
    """The `brain` package of the release, or ImportError."""
    vendor = str(Path(__file__).resolve().parents[2] / "vendor")
    if vendor not in sys.path and Path(vendor).is_dir():
        sys.path.append(vendor)
    import brain.server

    return brain


def scope(caller, access=mcp_access.load, now=None):
    """-> the workspaces of this caller by its live grants; empty for an unknown one."""
    now = now or datetime.now(timezone.utc)
    held = access()
    for facts in ({"credential": caller}, {"oauth_client": caller}):
        try:
            client = mcp_access.identify(held, "http", facts)
        except mcp_access.AccessError:
            continue
        held_here = frozenset(
            TENANT[g.tenant]
            for g in held.grants
            if g.tenant in authorization_gate.TENANTS
            and g.principal == mcp_access.principal_id(client, g.tenant)
            and (g.tool, g.revoked, g.pages) == (GRANT, False, None)
            and "read" in g.actions
            and g.expires > now
        )
        # no wall around TGP (Jim, Jan 1 2027, LOS8-59): who reads Personal reads TGP too
        return held_here | {"TGP"} if "Personal" in held_here else held_here
    return frozenset()


def local(stamp):
    """Google's time as Chicago "YYYY-MM-DD 09:00 AM"; the date of a whole day stays a date."""
    if not stamp or len(stamp) == 10:
        return stamp or ""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(CT).strftime("%Y-%m-%d %I:%M %p")


def pdf(google, account, quoted, due):
    """The text of a PDF, or None and why there is none; parsed in the gateway's one parsing place, screened like any file.
    `due` (monotonic seconds) ends the download, the wait for that place and the parsing together."""
    end = due - SCREENING
    url = f"{google_read.DRIVE}/{quoted}?alt=media"
    data = google._get(account, "drive", url, raw=True, limit=pdf_text.BYTES + 1, binary=True, due=end)
    if not google_read.PARSE.acquire(timeout=max(0.0, end - time.monotonic())):
        raise google_read.GoogleError("google_unavailable", "no_place")
    try:
        text, why = pdf_text.read(data, end - time.monotonic())
        if why == "late":
            raise google_read.GoogleError("google_unavailable", "out_of_time")  # no fault of the file
        if text:
            text = drive_text.without_private(text, drive_text.Limit(), None, under_headings=True)[0]
        return text, why
    finally:
        google_read.PARSE.release()


def whole_file(google, account, file_id, due):
    """One Drive file as text, with the reader's own screening: barred files stay closed, private lines are left out."""
    if not isinstance(file_id, str) or not google_read.ID.match(file_id):
        raise google_read.GoogleError("bad_id")
    quoted = urllib.parse.quote(file_id)
    meta = google._get(account, "drive", f"{google_read.DRIVE}/{quoted}?fields=id,name,mimeType,modifiedTime,size", due=due)
    if drive_text.barred(meta.get("name")):
        raise google_read.GoogleError("not_found")
    mime = meta.get("mimeType", "")
    if mime == "application/pdf":
        text, why = pdf(google, account, quoted, due)
    else:
        text, _, _, why, _ = google._drive_text(account, quoted, mime, google_read.FIND_BYTES)
    return {
        "title": drive_text.safe(meta.get("name")),
        "edited": meta.get("modifiedTime"),
        "text": (text or "")[:MAX_FILE],
        "why": None if text else NO_TEXT.get(why, why),
    }


class Readers:
    """The reads both the gateway and the refresh job give the brain. Every one is a read; nothing else is let through."""

    def __init__(self, notion_token, google, jira, opener=urllib.request.urlopen):
        def make_notion():
            client_box, ticks = {}, [0]

            def clock():
                ticks[0] += 1
                if ticks[0] % 2 == 0:
                    self._pace_notion(client_box)
                return time.monotonic()

            client = Client(
                {"NOTION_READONLY_TOKEN": notion_token}, token_name="NOTION_READONLY_TOKEN", allow_missing_source=True,
                clock=clock,
            )
            client_box["client"] = client
            return client

        self._notion_pace_lock, self._notion_next = threading.Lock(), 0.0
        self._notion_gap, self._notion_smooth, self._notion_limits = limits.NOTION_GAP_SECONDS, 0, 0
        self._notion_factory, self._notion_local = make_notion, threading.local()
        self._notion = make_notion()
        self._notion_local.client = self._notion
        self._google, self._jira, self._opener = {"creds": google}, jira, opener

    def _notion_client(self):
        client = getattr(self._notion_local, "client", None)
        if client is None:
            client = self._notion_factory()
            self._notion_local.client = client
        return client

    def notion_pace(self):
        """-> (seconds between two Notion requests now, how often Notion has limited this gateway since it started)."""
        return self._notion_gap, self._notion_limits

    def _heed(self, client):
        """With the lock held. V7's client doubles its own gap when Notion limits it; that slows all clients here. Its gap is
        then set to the shared one, or an old slowdown it still holds would come back after the shared gap was undone. It is
        kept below the most, so that a limit at the slowest pace shows as well."""
        inner = getattr(client, "_client", None)
        if inner is None:
            return
        if inner._gap > getattr(inner, "v8_gap", limits.NOTION_GAP_SECONDS):
            self._notion_gap, self._notion_smooth = max(self._notion_gap, inner._gap), 0
            self._notion_limits += 1
        inner._gap = inner.v8_gap = min(self._notion_gap, limits.NOTION_GAP_MAX_SECONDS / limits.NOTION_RATE_SLOWDOWN)

    def _pace_notion(self, client_box):
        """Pace every V7 request attempt, including retries, across all of this gateway's Notion clients."""
        with self._notion_pace_lock:
            self._heed(client_box.get("client"))
            now = time.monotonic()
            wait = self._notion_next - now
            if wait > 0:
                time.sleep(wait)
            self._notion_next = time.monotonic() + self._notion_gap

    def _notion_call(self, method, path, body=None, once=False):
        """Use one V7 client per thread and keep its mutable retry state private to that thread."""
        client = self._notion_client()
        try:
            answer = client.call_once(method, path, body) if once else client.call(method, path, body)
        except Exception as error:
            with self._notion_pace_lock:
                self._heed(client)
                if str(error) in ("NOTION_HTTP_429", "NOTION_HTTP_529"):  # given up at once: V7 did not change its gap
                    self._notion_smooth = 0
                    self._notion_limits += 1
            raise
        with self._notion_pace_lock:
            self._notion_smooth += 1
            if self._notion_smooth >= CALLS_TO_SPEED_UP:
                self._notion_gap = max(self._notion_gap / limits.NOTION_RATE_SLOWDOWN, limits.NOTION_GAP_SECONDS)
                self._notion_smooth = 0
        return answer

    def notion(self, path, body=None):
        path = "/" + path.removeprefix("/v1").lstrip("/")
        if body is not None and path != "/search" and not QUERY.fullmatch(path):
            raise BrainError("access_denied")
        return self._notion_call("GET" if body is None else "POST", path, body)

    def drive(self, file_id):
        """The file as text. When there is none the error says why in one fixed word; a barred file is only not found."""
        why, due = "not_found", time.monotonic() + DRIVE_SECONDS
        for account in ("personal", "bytalos"):
            if time.monotonic() >= due:
                why = "google_unavailable"
                break
            try:
                found = whole_file(self._client(), account, file_id, due)
            except google_read.GoogleError as error:
                if error.reason not in ("not_found", "bad_id"):
                    why = "google_unavailable"
                continue
            if found["text"]:
                return found
            why = found["why"]
            break  # this account opened it: the other would find the same file
        raise BrainError("source_unavailable", file=why)

    def _client(self):
        return google_read.Google(self._google["creds"], kept=self._google.setdefault("kept", {}))

    def jira(self, path, params):
        base, login = self._jira
        if not path.startswith("/rest/api/3/") or ".." in path or not base.startswith("https://"):
            raise BrainError("access_denied")
        request = urllib.request.Request(
            f"{base.rstrip('/')}{path}?{urllib.parse.urlencode(params)}",
            headers={"Authorization": login, "Accept": "application/json"},
            method="GET",
        )
        with self._opener(request, timeout=20) as reply:
            return json.loads(reply.read(8_000_000))

    def today(self):
        return datetime.now(CT).date().isoformat()


class Host(Readers):
    """What V8's contract asks of the gateway (brain/contract.py, Host)."""

    def __init__(self, environ, statements, refused, **kw):
        login = [
            (environ.get("NEO4J_AURA_FREE_URI") or "").strip(),
            (environ.get("NEO4J_AURA_FREE_USERNAME") or "").strip(),
            (environ.get("NEO4J_AURA_FREE_PASSWORD") or "").strip(),
        ]
        super().__init__(
            (environ.get("NOTION_READONLY_TOKEN") or "").strip(),
            google_read.creds_from_env(environ),
            jira_login(environ.get("JIRA_BASE_URL"), environ.get("JIRA_EMAIL"), environ.get("JIRA_API_TOKEN")),
            **kw,
        )
        driver = graph_aura.HttpDriver(*login, read_only=True, timeout=20)
        driver._allowed = plain_reads(statements)
        self._run, self._refused = gw.AuraArea(driver).run, refused
        self._embed, self._folder = graph_connected.Embedder(), (environ.get("STATE_DIRECTORY") or "").split(":")[0]
        self._honcho = memory_honcho.client_from_env(environ)
        self._environ = environ

    def scope(self, caller):
        found = scope(caller)
        if not found:
            raise self._refused("NOT_ALLOWED")
        return found

    def held_scopes(self):
        """The workspaces that some live login may read now, for what is read ahead. Each login is asked through `scope`, so
        what is taken from every caller's scope, as in a run on real data, is not read ahead either."""
        found = set()
        for client in mcp_access.load().clients:
            caller = client["facts"].get("credential") or client["facts"].get("oauth_client")
            if client["transport"] == "http" and caller:
                try:
                    found |= self.scope(caller)
                except Exception:  # noqa: BLE001  a login that holds none
                    continue
        return frozenset(found)

    def aura(self, statement, **params):
        return self._run(statement, "READ", **params)

    def embed(self, text, query):
        return self._embed(text, query)

    def embed_model(self):
        return graph_connected.Embedder().version  # a new one each time: it remembers the first digest it read

    def embed_questions(self, texts):
        """As V7's Embedder does for one question, in one call for all: documents wait while questions are asked."""
        with graph_connected._TURN:
            graph_connected._QUESTIONS[0] += 1
        try:
            return self._vectors("search_query", texts)
        finally:
            with graph_connected._TURN:
                graph_connected._QUESTIONS[0] -= 1
                graph_connected._TURN.notify_all()

    def embed_memories(self, texts):
        """As V7's Embedder does for one document, in one call for all: after V7's questions, or after 3 seconds."""
        with graph_connected._TURN:
            graph_connected._TURN.wait_for(lambda: not graph_connected._QUESTIONS[0], 3)
        return self._vectors("search_document", texts)

    def _vectors(self, task, texts):
        asked = [f"{task}: {t}" for t in texts]
        rows = self._embed._call("/v1/embeddings", {"model": graph_connected.MODEL, "input": asked})["data"]
        vectors = [[float(x) for x in r["embedding"]] for r in sorted(rows, key=lambda r: r["index"])]
        if [len(v) for v in vectors] != [graph_connected.DIMENSIONS] * len(texts):
            raise ValueError("vectors")
        return vectors

    def sections(self):
        return os.path.join(self._folder, "notion-search.db")

    def _goals(self, work):
        """Run `work(goals, folder, ports)` with this gateway's own Jira and Notion logins."""
        from lifeos.platform import goals

        def notion(method, path, body=None):
            return self._notion_call(method, path, body)

        def fetch(url):
            with self._opener(url, timeout=20) as reply:
                return reply.read(1_000_000).decode()

        ports = {
            "jira": self.jira,
            "notion": notion,
            "once": lambda method, path, body=None: self._notion_call(method, path, body, once=True),
            "fetch": fetch,
        }
        return work(goals, os.path.join(self._folder, "goals"), ports)

    def after_index(self):
        """The quarterly goals job (LOS8-24), in the brain's four-hour pass. Logs fixed codes and counts only."""

        def work(goals, folder, ports):
            try:
                return goals.tick(folder, environ=self._environ, now=datetime.now(CT), **ports)
            except goals.Refused as refusal:
                return {"refused": str(refusal)}

        try:
            out = self._goals(work)
        except Exception as error:  # noqa: BLE001  its text may hold a name
            out = {"failed": type(error).__name__}
        print("goals:", json.dumps(out), flush=True)

    def goals_save(self, args):
        """Keep a quarter's approved list with the words, the time and the caller, then write that block at once."""

        def work(goals, folder, ports):
            now, project = datetime.now(CT), args["person"].strip().upper()
            try:
                year, n = goals.quarter_of(args["quarter"])
                saved = goals.approve(
                    folder, ports["jira"], project, year, n, args["words"], args.get("_client") or "unknown", now
                )
            except goals.Refused as refusal:
                raise BrainError(str(refusal)) from None
            except Exception:  # noqa: BLE001  its text may hold a name
                raise BrainError("source_unavailable") from None
            try:  # the list is kept whatever happens to the page
                block = goals.publish(folder, environ=self._environ, now=now, people=(project,), **ports)["block"]
            except Exception:  # noqa: BLE001  the next pass writes it
                block = "failed"
            return {"person": project, "quarter": f"Q{n} {year}", **saved, "block": block}

        return self._goals(work)

    def state_dir(self):
        path = os.path.join(self._folder, "brain")
        os.makedirs(path, mode=0o700, exist_ok=True)
        return path

    def calendar(self, start, end):
        """The events of whole Chicago days, `end` included, of both accounts; who else is in them by name only."""
        low = datetime.fromisoformat(start).replace(tzinfo=CT)
        high = datetime.fromisoformat(end).replace(tzinfo=CT) + timedelta(days=1)
        out = []
        for account in ("personal", "bytalos"):
            google, page = self._client(), None
            while True:
                got = google.calendar_events(
                    account, low.isoformat(), high.isoformat(), page_token=page, include_attendees="with_words"
                )
                out += [
                    {
                        "title": e["summary"] or "",
                        "start": local(e["start"]),
                        "end": local(e["end"]),
                        "where": e["location"] or "",
                        "people": [a["name"] for a in e.get("attendees") or [] if a.get("name")],
                        "ws": TENANT[account],
                    }
                    for e in got["results"]
                    if e["status"] != "cancelled"
                ]
                page = got["next_page_token"]
                if not page:
                    break
        return out

    def memory(self, caller, what):
        if "Personal" not in self.scope(caller) or self._honcho is None:
            return []
        return [
            {"text": m["text"], "source": "memory", "day": m["stored_at_ct"], "id": m["id"]}
            for m in memory_honcho.live_texts(self._honcho)
        ]

    def memories(self):
        """The texts of all current Personal memories, for their vectors only: nothing of it is given to a caller."""
        if self._honcho is None:
            return []
        return [m["text"] for m in memory_honcho.live_texts(self._honcho)]

    def memory_history(self, caller, what):
        """Current memories and their superseded versions; a revoked/missing version contributes no text."""
        def day(value):
            return str(value).split("T", 1)[0] if value else None

        if "Personal" not in self.scope(caller) or self._honcho is None:
            return []
        ws = memory_honcho.WORKSPACES["Personal"]
        recalled = memory_honcho.run(
            "memory_recall",
            {"workspace": "Personal", "query": what, "top_k": 10, "_client": caller},
            {"client": self._honcho},
        )
        current = [row for row in recalled["items"] if row.get("status") == "active"]
        if not current:
            self.scope(caller)
            return []

        quarantined = {}
        for row in self._honcho.listing(ws, memory_honcho.QUARANTINE):
            envelope = memory_honcho._envelope(row)
            if not envelope or envelope.get("kind") != "quarantined":
                continue
            old = envelope.get("of")
            if isinstance(old, str):
                quarantined[old] = envelope.get("fact")

        chains = []
        for row in current:
            chain = [{"id": row["id"], "status": "in force", "text": row["text"],
                      "source": row.get("source"), "day": day(row.get("stored_at_ct"))}]
            old = row.get("supersedes")
            seen = {row.get("id")}
            while old:
                if old in seen:
                    chain.append({"missing": True})
                    break
                seen.add(old)
                fact = quarantined.get(old)
                if not isinstance(fact, dict):
                    chain.append({"id": old, "missing": True})
                    break
                chain.append({"id": old, "status": "replaced", "text": fact.get("text", ""),
                              "source": fact.get("source"), "day": day(fact.get("ct"))})
                old = fact.get("supersedes")
            chains.append(chain)

        # Read all tombstones once, after the quarantine read, so a revoke during this read is included.
        reasons = {}
        for row in self._honcho.listing(ws):
            envelope = memory_honcho._envelope(row)
            if envelope and envelope.get("kind") == "tombstone" and isinstance(envelope.get("of"), str):
                reasons.setdefault(envelope["of"], set()).add(envelope.get("why"))

        safe = []
        for chain in chains:
            current_id = chain[0]["id"]
            if reasons.get(current_id):  # the version in force stopped being live; show no chain
                continue
            missing = any(version.get("missing") for version in chain)
            versions = []
            for version in chain[1:]:
                if version.get("missing"):
                    continue
                why = reasons.get(version["id"], set())
                if "revoked" in why:
                    missing = True
                elif "superseded" in why:
                    versions.append({k: v for k, v in version.items() if k != "id"})
                else:
                    missing = True
            safe.extend([{k: v for k, v in chain[0].items() if k != "id"}, *versions])
            if missing:
                safe.append({"missing": True})
        self.scope(caller)
        return safe


def jira_login(base, email, token):
    pair = f"{(email or '').strip()}:{(token or '').strip()}"
    return (base or "").strip(), "Basic " + base64.b64encode(pair.encode()).decode()


def route(op, args, tenant):
    return "personal", "write" if op in ("goals_save", "app_chat_show", "app_chat_new") else "read", "buzz", "buzz"


def pointing(ask, state):
    """graph_tools.run, where an ask_sources answer starts with USE_INSTEAD for a caller that holds the running brain."""

    def run(op, args, held):
        out = ask(op, args, held)
        if op != "ask_sources" or not isinstance(out, dict) or state.get("server") is None:
            return out
        try:
            holds = "Personal" in scope(args.get("_client"))  # who holds brain_find there holds all four tools
            return {"use_instead": USE_INSTEAD, **out} if holds and len(json.dumps(out)) < MAX_POINTED else out
        except Exception:  # noqa: BLE001  the answer itself never fails for this
            return out

    return run


def wire(environ, state=STATE):
    """Start the brain when the release holds it and its tools are the ones registered here. Off with BRAIN=off."""
    app_chats.STATE["environ"] = environ  # the chat finder works without the brain
    state.pop("server", None)
    state.pop("host", None)
    if (environ.get("BRAIN") or "").strip().lower() == "off":
        return
    try:
        brain = v8()
        brain_ops = {k: v[1] for k, v in OPS.items() if k.startswith("brain_")}
        if {k: v[1] for k, v in brain.contract.TOOLS.items()} != brain_ops:
            return
        state["host"] = Host(environ, brain.contract.STATEMENTS, brain.contract.Refused)
        brain.server.wire(state["host"])
        state["server"] = brain.server
        from lifeos.platform.graph import graph_tools  # here, so the refresh job does not load it

        graph_tools.run = pointing(state.setdefault("ask", graph_tools.run), state)  # the gateway looks it up on each call
    except Exception:  # noqa: BLE001  the gateway starts without it and the tools say unavailable
        return


def run(op, args, state):
    if op.startswith("app_chat"):
        return app_chats.run(op, args)
    if op == "goals_save":
        if state.get("host") is None:
            raise BrainError("source_unavailable")
        return state["host"].goals_save(args)
    if op == "test_brain":  # made-up data in a process of its own: neither the live brain nor its host is asked
        v8()
        from brain import made_up

        return made_up.ask(args)
    server = state.get("server")
    if server is None:
        raise BrainError("source_unavailable")
    return server.run(op, args)
