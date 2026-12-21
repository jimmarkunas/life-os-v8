#!/usr/bin/env python3
"""Check every outgoing commit for added-line, identity, and message policy."""

import argparse
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.scan import allowed_email, rules


ISSUE_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-[0-9]+\b")


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def commits_in_range(commit_range):
    return git("rev-list", "--reverse", commit_range).splitlines()


def historical_issue_keys(base):
    messages = git("log", "--format=%B", base)
    return set(ISSUE_KEY.findall(messages))


def commit_metadata(commit):
    return git("show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", commit).split("\0", 4)


def added_lines(commit):
    diff = git("diff", "--no-ext-diff", "--unified=0", "--no-color", f"{commit}^", commit)
    path = None
    line_number = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:]
        elif line.startswith("+++ "):
            path = None
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))? @@", line)
            line_number = int(match.group(1)) if match else None
        elif line.startswith("+") and not line.startswith("+++"):
            if path is not None and line_number is not None:
                yield path, line_number, line[1:]
                line_number += 1
        elif line.startswith(" ") and line_number is not None:
            line_number += 1


def check_text(commit, path, line_number, content, rule_map, findings):
    for group in ("secrets", "privacy"):
        for name, pattern in rule_map[group]:
            for match in pattern.finditer(content):
                if name == "email_address" and allowed_email(match.group(0)):
                    continue
                findings.append(f"{commit}:{path}:{line_number}:{name}")


def scan_range(commit_range):
    base, _, _head = commit_range.partition("..")
    if not base or not _head:
        raise ValueError("range must have form A..B")
    allowed_keys = historical_issue_keys(base) | {"LOS8-6"}
    rule_map = rules()
    findings = []
    for commit in commits_in_range(commit_range):
        author_name, author_email, committer_name, committer_email, message = commit_metadata(commit)
        del author_name, committer_name
        for label, email in (("author_email", author_email), ("committer_email", committer_email)):
            if not email.lower().endswith("@users.noreply.github.com"):
                findings.append(f"{commit}:metadata:1:{label}")
        for path, line_number, content in added_lines(commit):
            check_text(commit, path, line_number, content, rule_map, findings)
        for line_number, content in enumerate(message.splitlines(), 1):
            check_text(commit, "commit_message", line_number, content, rule_map, findings)
            for issue_key in ISSUE_KEY.findall(content):
                if issue_key not in allowed_keys:
                    findings.append(f"{commit}:commit_message:{line_number}:unapproved_issue_key")
    return findings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("commit_range", help="commit range in A..B form")
    args = parser.parse_args()
    try:
        findings = scan_range(args.commit_range)
    except (subprocess.CalledProcessError, ValueError) as error:
        print(f"scan_outgoing:error:1:{type(error).__name__}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
