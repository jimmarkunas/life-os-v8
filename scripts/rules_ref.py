#!/usr/bin/env python3
"""The shared assistant rules as one reference file with the revision of its source.

build: write docs/assistant-rules.md from the rules text the gateway resolves (stdin) and the revision of the file it came from.
show:  print the reference and say whether it is current, stale, or cannot be judged, by the content_sha256 that the gateway's source_read gives now for the rules file.
The Saturn doctrine is walled: it is only named here, never copied."""

import argparse
import hashlib
import re
import sys
from pathlib import Path

REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "assistant-rules.md"
CANON = re.compile(r"^Canon revision: ([0-9a-f]{8,40})$", re.M)
MARK = re.compile(r"^(source|canon_revision|body_sha256): (.+)$", re.M)
SOURCE = re.compile(r"[0-9a-f]{12,40}")
# Each rule opens a line; a body cut short lacks one of them or its closing generated block.
RULES = ("1", "2", "3", "4", "4a", "4b", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "17")
NOT_COVERED = ("The paths the rules name (docs/agent/assistant-rules.md, docs/agent/canon-first.md, the AGENTS.md section Tool order) are in life-os-v7, not in this repository. ","Hosted chats and the Hermes, OpenClaw and Muse runtimes do not read this file; the gateway sends them the same rules when they connect.",)


def digest(body):
    return hashlib.sha256(body.encode()).hexdigest()


def build(body, source, sha256):
    canon = CANON.search(body)
    if digest(body) != sha256:
        sys.exit("refused: the text is not the one the gateway's content_sha256 names; nothing written")
    if not canon or any(not re.search(rf"^{rule}\. ", body, re.M) for rule in RULES) or "<!-- END GENERATED CANON RULE" not in body:
        sys.exit("refused: the rules text is incomplete (no canon revision or a rule is missing); nothing written")
    if not SOURCE.fullmatch(source):
        sys.exit("refused: give the commit of the file the rules came from")
    return (f"# Assistant rules (generated, do not edit)\nsource: life-os-v7 lifeos/platform/assistant_rules.md at {source}\ncanon_revision: {canon.group(1)}\n"
            f"body_sha256: {digest(body)}\nsaturn_doctrine: named only (Notion page Saturn OS Doctrine); its text is walled and never copied here\n\n"
            f"{body}---\nNot covered: {' '.join(NOT_COVERED)}\n")


def judge(text, live):
    """(verdict, reason). The header runs to the first blank line; the body to the closing line."""
    head, _, rest = text.partition("\n\n")
    marks = dict(MARK.findall(head))
    if {"source", "canon_revision", "body_sha256"} - set(marks) or "\n---\nNot covered:" not in "\n" + rest:
        return "INCOMPLETE", "the header or the closing line is missing"
    body = ("\n" + rest).rsplit("\n---\nNot covered:", 1)[0][1:] + "\n"
    canon = CANON.search(body)
    if digest(body) != marks["body_sha256"] or not canon or canon.group(1) != marks["canon_revision"]:
        return "INCOMPLETE", "the text differs from the one its header describes"
    if not live:
        return "UNVERIFIED", "compare body_sha256 with the content_sha256 of source_read of the rules file (life-os-v7 lifeos/platform/assistant_rules.md)"
    if live != marks["body_sha256"]:
        return "STALE", f"this copy is canon {marks['canon_revision']} but its text differs from the gateway's rules file now; regenerate it"
    return "CURRENT", f"canon {marks['canon_revision']}, text equals the gateway's"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build").add_argument("--source", required=True, help="commit of the rules file in its repository")
    sub.choices["build"].add_argument("--sha256", required=True, help="content_sha256 that source_read gave for that file")
    sub.choices["build"].add_argument("--out", default=str(REFERENCE))
    show = sub.add_parser("show")
    show.add_argument("--live", default="", help="content_sha256 that source_read gives now for the rules file")
    show.add_argument("--file", default=str(REFERENCE))
    args = parser.parse_args()
    if args.cmd == "build":
        Path(args.out).write_text(build(sys.stdin.read(), args.source, args.sha256))
        return
    path = Path(args.file)
    text = path.read_text() if path.exists() else ""
    verdict, why = judge(text, args.live) if text else ("INCOMPLETE", "the reference file is missing")
    print(f"RULES {verdict}: {why}")
    print(text)


if __name__ == "__main__":
    main()
