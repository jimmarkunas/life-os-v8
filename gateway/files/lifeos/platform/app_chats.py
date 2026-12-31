"""Find, show and start a chat of the Claude app on Jim's Mac. The Mac's connector does the work (life-os-v8 connector/agents.py: chats, show, new)
over the same restricted ssh key as agent_start. Titles are private: nothing here logs, and an error is one fixed word."""

import json
import re
import subprocess

from lifeos.platform import agent_start

WAIT = 25
WORD = re.compile(r"^refused ([a-z_]{3,30})$")
STATE = {"environ": {}}


class AppChatError(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def ask(command, text=""):
    """One command for the Mac, sent once: a second try could change Jim's screen twice. -> its answer."""
    environ = STATE["environ"]
    host, user, known, folder = (str(environ.get(k) or "").strip() for k in ("AGENT_START_HOST", "AGENT_START_USER", "AGENT_START_KNOWN_HOSTS", "CREDENTIALS_DIRECTORY"))
    if not (agent_start.HOST.match(host) and agent_start.USER.match(user) and known.startswith("/") and folder.startswith("/")):
        raise AppChatError("mac_unavailable")
    options = ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=yes", f"UserKnownHostsFile={known}", "ConnectTimeout=4", "LogLevel=ERROR")
    argv = [agent_start.SSH, "-F", "/dev/null", "-i", folder.rstrip("/") + "/agent_start_key", *(part for one in options for part in ("-o", one)),
            f"{user}@{host}", "v" + agent_start.CONTRACT, command]
    try:
        done = subprocess.run(argv, input=text.encode(), capture_output=True, timeout=WAIT, check=False)
    except subprocess.TimeoutExpired:
        raise AppChatError("mac_timeout") from None
    except OSError:
        raise AppChatError("mac_unavailable") from None
    said = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode:
        refused = WORD.match(said)
        raise AppChatError(refused.group(1) if refused else "mac_unavailable")
    return said


def run(op, args):
    if op == "app_chats":
        words = args.get("words") or ""
        if len(words) > 200:
            raise AppChatError("invalid_argument")
        try:
            return json.loads(ask("chats", words))
        except json.JSONDecodeError:
            raise AppChatError("mac_bad_reply") from None
    if len(args["jim_asked"].strip()) < 8:  # Jim's own words, quoted: both change his screen
        raise AppChatError("jim_asked_missing")
    if op == "app_chat_new":
        if "\n" in args["folder"]:
            raise AppChatError("invalid_argument")
        return {"state": ask("new jim_asked", args["folder"] + "\n" + args["text"]), "next": "Jim confirms the folder and presses Enter in the Claude app."}
    if not re.fullmatch(r"local_[0-9a-f-]{36}", args["id"]):
        raise AppChatError("unknown_chat")
    state = ask(f"show {args['id']} jim_asked").split()[0]
    note = {"archived": "This chat is archived and the app did not show it. Jim can restore it in the app.",
            "not_confirmed": "The link was opened, but the app does not say that the chat came on screen."}.get(state)
    return {"state": state, "id": args["id"], **({"note": note} if note else {})}
