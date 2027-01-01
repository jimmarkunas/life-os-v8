"""What GitHub, and Jira through the Edge Gateway, say now. Only ever reads, but for the ticket check it asks for and the Buzz message of a stop."""

import datetime
import json
import time
import zoneinfo
from pathlib import Path

from connector import store

FRESH = 300  # seconds an answer about Jira counts as read now
PR_FIELDS = "number,title,state,isDraft,isCrossRepository,mergeable,updatedAt,headRefName,headRefOid,mergeCommit,commits,statusCheckRollup,files,changedFiles"


def github(*words):
    """Pull requests as GitHub has them now, or None when they cannot be read. Only ever reads."""
    return store.parsed(store.ran(["gh", "pr", *words, "--json", PR_FIELDS], 30, cwd=store.ORCA_REPO))


def github_field(path, field):
    """One field of a GitHub answer about this repository, or None."""
    return (store.parsed(store.ran(["gh", "api", "repos/{owner}/{repo}/" + path, "--jq", "{" + field + "}"], 30, cwd=store.ORCA_REPO)) or {}).get(field)


def edge(operation, **asked):
    """One call of the Edge Gateway -> its data and "", or {} and why there is none. After its restart it answers no read before buzz_capabilities was
    called: then that is called, and the read repeated once."""
    said, why = asked_edge(operation, asked)
    if why == "startup_required" and not asked_edge("buzz_capabilities", {})[1]:
        said, why = asked_edge(operation, asked)
    return said, why


def asked_edge(operation, asked):
    """One call, over the bridge this Mac's Claude chats are set up with; the bridge keeps its credential to itself."""
    servers = (store.parsed((Path.home() / ".claude.json").read_text(encoding="utf-8")) or {}).get("mcpServers") or {}
    bridge = servers.get("lifeos-buzz") or {}
    if not any(str(word).endswith("/lifeos_mcp_stdio.py") for word in bridge.get("args") or []):
        return {}, "this Mac has no bridge to the Edge Gateway"
    call = {"operation": operation, "arguments": asked, **({"community": "buzz-production"} if operation in ("agent_dispatch", "message") else {})}
    call = {"name": operation, "arguments": {}} if operation == "buzz_capabilities" else {"name": "buzz_publish" if operation == "message" else "buzz_read", "arguments": call}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    try:
        said = json.loads(json.loads(store.ran([bridge["command"], *bridge["args"]], 40, input=json.dumps(call) + "\n") or "")["result"]["content"][0]["text"])
        return (said["data"], "") if said.get("ok") is True else ({}, str(said.get("error") or "refused")[:80])
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {}, "the Edge Gateway did not answer"


def ticket_now(key, **asked):
    """Jira's own record of one ticket, read now. -> the record and "", or {} and why it does not count."""
    seen, why = edge("jira_ticket", ticket=key, **asked)
    if why:
        return {}, f"{key} could not be read in Jira ({why})"
    source = seen.get("provenance") or {}
    try:
        read_at = datetime.datetime.strptime(source["fetched_at"], "%b %d %Y, %I:%M %p CT").replace(tzinfo=zoneinfo.ZoneInfo("America/Chicago")).timestamp()
    except (KeyError, TypeError, ValueError):
        read_at = 0
    if (seen.get("key"), source.get("key"), source.get("source")) != (key, key, "jira") or not isinstance(seen.get("blocked_by"), list) or not seen.get("status"):
        return {}, f"the answer about {key} is not its Jira record"
    if abs(time.time() - read_at) > FRESH:
        return {}, f"the Jira record of {key} is not a fresh one"
    return seen, ""
