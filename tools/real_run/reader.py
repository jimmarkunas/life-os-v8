"""The only way out of a real run. The release under test has no network and no login: its requests come here over one socket, this program lets
plain reads through, puts the login in, and counts the rows that come back. Only root can write those counts, so the release cannot claim them.

  reader.py <socket> <counts file>       # logins from the environment and $CREDENTIALS_DIRECTORY
  reader.py given                        # what the release gets in their place

The Google logins that can write are not given to a run at all, so the calendar is not read. Graph, Jira and Honcho have no read-only login; for
them this list is what keeps a run read only.

No TGP in a run: a graph read and a memory read name their workspace, and only Personal and Bytalos pass. A Jira, Notion or Drive request does not say
whose it is (one Jira project holds tickets of several workspaces), so there only the scope in ask.py and the brain's own filing keep TGP out."""

import base64
import json
import os
import re
import socketserver
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GRAPH, JIRA, HONCHO, OLLAMA = "graph.databases.neo4j.io", "jira.invalid", "honcho.invalid", "127.0.0.1:11434"  # made-up hosts for what is private
GIVEN = {"NEO4J_AURA_FREE_URI": f"neo4j+s://{GRAPH}", "NEO4J_AURA_FREE_USERNAME": "none", "NEO4J_AURA_FREE_PASSWORD": "none", "JIRA_EMAIL": "none",
         "JIRA_BASE_URL": f"https://{JIRA}", "JIRA_API_TOKEN": "none", "HONCHO_URL": f"http://{HONCHO}", "HONCHO_MEMORY_TOKEN": "none",
         "NOTION_READONLY_TOKEN": "none", "GOOGLE_READ_CLIENT_ID": "none", "GOOGLE_READ_CLIENT_SECRET": "none",
         **{name: name for name in ("GOOGLE_READ_PERSONAL_DRIVE_REFRESH", "GOOGLE_READ_BYTALOS_DRIVE_REFRESH")}}  # all that the release gets
WORKSPACES = ("Personal", "Bytalos")  # all that a run may read; never TGP
LOAD = "MATCH (m:WsLoad) WHERE m.ns IN $ns RETURN m.ns AS ns, m.load AS load"  # no record, so it names no workspace
STATEMENTS = (  # brain/contract.py's own, word for word: one that is not here could carry the right workspace and not use it
    LOAD,
    "MATCH (n:WsRecord) WHERE n.ns = $ns AND n.ws = $ws AND n.suppressed = false AND n.id > $after "
    "RETURN properties(n) AS p ORDER BY n.id LIMIT $limit",
    "MATCH (a:WsRecord)-[r]->(b:WsRecord) WHERE r.ns = $ns AND r.ws = $ws AND r.suppressed = false AND a.ns = $ns "
    "AND b.ns = $ns AND a.ws = $ws AND b.ws = $ws AND a.suppressed = false AND b.suppressed = false "
    "AND type(r) <> 'MAY_RELATE_TO' AND r.id > $after "
    "RETURN type(r) AS type, a.id AS src, b.id AS dst, properties(r) AS p ORDER BY r.id LIMIT $limit",
)
NOTION = re.compile(r"/v1/(?:search|(?:databases|data_sources)/[0-9a-f-]{32,36}/query)")
MEMORY = re.compile(r"/v3/workspaces/(?:personal|bytalos)/conclusions/(?:query|list)")
MOST = 64_000_000  # bytes of one body


class NotARead(ValueError):
    pass


def basic(name, secret):
    return "Basic " + base64.b64encode(f"{name}:{secret}".encode()).decode()


def read_only(method, url, headers, body, env):
    """-> the source and the request with its login, or NotARead."""
    at = urllib.parse.urlsplit(url)
    path, get, post = at.path, method == "GET" and not body, method == "POST"
    headers = {key.title(): value for key, value in headers.items() if key.title() in ("Accept", "Content-Type", "Notion-Version")}
    source, rest = None, f"{path}?{at.query}" if at.query else path
    if ".." in urllib.parse.unquote(path) or at.username or at.fragment:
        raise NotARead
    if (at.scheme, at.netloc) == ("https", GRAPH) and post and path == "/db/graph/query/v2":
        asked = json.loads(body)
        statement, given = asked["statement"], asked.get("parameters") or {}
        if statement not in STATEMENTS or given.get("ws") not in WORKSPACES and not (statement == LOAD and "ws" not in given):
            raise NotARead
        host = env["NEO4J_AURA_FREE_URI"].split("://")[-1].split(":")[0].split("/")[0]
        source, url = "graph", f"https://{host}/db/{host.split('.')[0]}/query/v2"
        body = json.dumps({"statement": statement, "parameters": given}).encode()
        headers["Authorization"] = basic(env["NEO4J_AURA_FREE_USERNAME"], env["NEO4J_AURA_FREE_PASSWORD"])
    elif (at.scheme, at.netloc) == ("https", JIRA) and get and path.startswith("/rest/api/3/"):
        source, url = "jira", env["JIRA_BASE_URL"].rstrip("/") + rest
        headers["Authorization"] = basic(env["JIRA_EMAIL"], env["JIRA_API_TOKEN"])
    elif (at.scheme, at.netloc) == ("http", HONCHO) and post and MEMORY.fullmatch(path):
        source, url = "memories", env.get("HONCHO_URL", "http://127.0.0.1:8000").rstrip("/") + rest
        headers["Authorization"] = "Bearer " + env["HONCHO_MEMORY_TOKEN"]
    elif (at.scheme, at.netloc) == ("https", "api.notion.com") and (get and path.startswith("/v1/") or post and NOTION.fullmatch(path)):
        source, headers["Authorization"] = "notion", "Bearer " + env["NOTION_READONLY_TOKEN"]
    elif (at.scheme, at.netloc, rest) == ("https", "oauth2.googleapis.com", "/token") and post:
        name = dict(urllib.parse.parse_qsl(body.decode())).get("refresh_token", "")
        if not name.startswith("GOOGLE_READ_") or GIVEN.get(name) != name:
            raise NotARead
        source, body = "sign-in", urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": env[name], "client_id": env["GOOGLE_READ_CLIENT_ID"],
                                                         "client_secret": env["GOOGLE_READ_CLIENT_SECRET"]}).encode()
    elif (at.scheme, at.netloc) == ("https", "www.googleapis.com") and get and path.startswith("/drive/v3/"):
        source = "drive"  # with the short token that the sign-in above gave, for a login that can only read
    elif (at.scheme, at.netloc) == ("http", OLLAMA) and (get and path == "/api/tags" or post and path == "/v1/embeddings"):
        source = "embedding"
    else:
        raise NotARead
    return source, urllib.request.Request(url, body or None, headers, method=method)


class Straight(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a login never goes on to another address


def rows(source, body):
    found = json.loads(body) if source in ("graph", "memories") else None
    if source == "graph":
        return len(found["data"]["values"])
    return len(found if isinstance(found, list) else found["items"]) if source == "memories" else 0


class Reader(socketserver.ThreadingUnixStreamServer):
    daemon_threads, request_queue_size = True, 64

    def __init__(self, path, counts, env, opener=None):
        self.counts, self.env, self.lock = Path(counts), env, threading.Lock()
        self.seen = {"graph": 0, "memories": 0, "not_a_read": 0}
        self.opener = opener or urllib.request.build_opener(Straight, urllib.request.ProxyHandler({})).open
        self.count("graph", 0)
        super().__init__(str(path), Ask)

    def count(self, name, more):
        with self.lock:
            self.seen[name] = self.seen.get(name, 0) + more
            new = self.counts.with_suffix(".new")
            new.write_text(json.dumps(self.seen))
            os.replace(new, self.counts)

    def answer(self, asked, body):
        """-> (code, headers, body); code 0 when nothing answered, 403 for what is not a read."""
        try:
            source, request = read_only(asked["method"], asked["url"], asked["headers"], body, self.env)
        except (NotARead, KeyError, ValueError, TypeError, AttributeError):
            self.count("not_a_read", 1)
            return 403, {}, b""
        if source == "drive":
            request.add_header("Authorization", {k.title(): v for k, v in asked["headers"].items()}.get("Authorization", ""))
        try:
            with self.opener(request, timeout=min(float(asked["timeout"]), 60)) as reply:
                code, headers, got = reply.status, dict(reply.headers), reply.read(MOST)
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers or {}), error.read(MOST)
        except Exception:  # noqa: BLE001  its text can hold an address
            return 0, {}, b""
        try:
            self.count(source, rows(source, got))
        except (ValueError, KeyError, TypeError):
            pass  # an answer without rows counts as none
        return code, {k: v for k, v in headers.items() if k.title() in ("Content-Type", "Retry-After")}, got


class Ask(socketserver.StreamRequestHandler):
    def handle(self):
        asked = json.loads(self.rfile.readline(1_000_000))
        code, headers, body = self.server.answer(asked, self.rfile.read(min(asked["size"], MOST)))
        self.wfile.write(json.dumps({"code": code, "headers": headers, "size": len(body)}).encode() + b"\n" + body)


if __name__ == "__main__":
    if sys.argv[1:] == ["given"]:
        raise SystemExit(print("\n".join(f"{name}={value}" for name, value in GIVEN.items())))
    held = Path(os.environ["CREDENTIALS_DIRECTORY"]) if "CREDENTIALS_DIRECTORY" in os.environ else None
    logins = dict(os.environ) | {file.name.upper(): file.read_text().strip() for file in (held.iterdir() if held else ())}
    with Reader(sys.argv[1], sys.argv[2], logins) as server:
        os.chmod(sys.argv[1], 0o666)  # the folder around it lets only the run in
        server.serve_forever()
