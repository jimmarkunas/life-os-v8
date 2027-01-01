#!/usr/bin/env python3
"""The shared assistant rules as one reference file with the revision of its source.

build: write docs/assistant-rules.md from the rules text the gateway resolves (stdin) and the revision of the file it came from.
show:  print the reference and say whether it is current, stale, or cannot be judged, by the canon revision the gateway shows now.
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
# A rule needs its number and its closing generated block; a body cut short lacks one of them.
NEEDED = ("1. ", "17. ", "<!-- END GENERATED CANON RULE")
NOT_COVERED = ("Hosted chats and the Hermes, OpenClaw and Muse runtimes do not read this file; the gateway sends them the same rules when they connect.",)


def digest(body):
    return hashlib.sha256(body.encode()).hexdigest()


def build(body, source):
    canon = CANON.search(body)
    if not canon or any(need not in body for need in NEEDED):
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
        return "UNVERIFIED", f"compare {marks['canon_revision']} with the canon revision the gateway shows now (buzz_capabilities)"
    if live != marks["canon_revision"]:
        return "STALE", f"this copy is canon {marks['canon_revision']}, the gateway shows {live}; regenerate it"
    return "CURRENT", f"canon {live}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build").add_argument("--source", required=True, help="commit of the rules file in its repository")
    sub.choices["build"].add_argument("--out", default=str(REFERENCE))
    show = sub.add_parser("show")
    show.add_argument("--live", default="", help="canon revision the gateway shows now")
    show.add_argument("--file", default=str(REFERENCE))
    args = parser.parse_args()
    if args.cmd == "build":
        Path(args.out).write_text(build(sys.stdin.read().rstrip("\n") + "\n", args.source))
        return
    path = Path(args.file)
    text = path.read_text() if path.exists() else ""
    verdict, why = judge(text, args.live) if text else ("INCOMPLETE", "the reference file is missing")
    print(f"RULES {verdict}: {why}")
    print(text)


if __name__ == "__main__":
    main()
