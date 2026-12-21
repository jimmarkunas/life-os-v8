#!/usr/bin/env python3
"""Scan tracked source text for credential and privacy patterns."""

import argparse
import re
import subprocess
import sys


def rules():
    # Split sensitive prefixes so this source file does not match its own rules.
    return {
        "secrets": [
            ("aws_access_key_id", re.compile(r"\bA" + r"KIA[A-Z0-9]{16}\b")),
            ("github_token", re.compile(r"\bg" + r"h[pousr]_[A-Za-z0-9_]{20,}\b|\bgithub" + r"_pat_[A-Za-z0-9_]{20,}\b")),
            ("pem_private_key", re.compile(r"\x2d\x2d\x2d\x2d\x2dBEGIN [A-Z ]*KEY\x2d\x2d\x2d\x2d\x2d")),
            ("slack_token", re.compile(r"\bxox" + r"[baprs]-[A-Za-z0-9-]{10,}")),
            ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
        ],
        "privacy": [
            ("email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
            ("notion_hex_id", re.compile(r"\b[0-9a-fA-F]{32}\b")),
            ("uuid", re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")),
            ("absolute_home_path", re.compile(r"/(?:Users|home)/[^/\s]+/")),
            ("tailscale_ipv4", re.compile(r"\b100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\b")),
            ("phone_number", re.compile(r"(?<!\w)(?:\+?1[ .-]?)?\(?[2-9][0-9]{2}\)?[ .-][2-9][0-9]{2}[ .-][0-9]{4}(?!\w)")),
        ],
    }


def allowed_email(value):
    domain = value.rsplit("@", 1)[-1].lower()
    return domain in {"example.com", "example.org", "users.noreply.github.com"}


def tracked_files():
    result = subprocess.run(["git", "ls-files", "-z"], check=True, stdout=subprocess.PIPE)
    return [path for path in result.stdout.decode().split("\0") if path]


def changed_lines(commit_range):
    result = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--unified=0", "--no-color", commit_range],
        check=True, stdout=subprocess.PIPE, text=True,
    )
    current = None
    line_number = None
    selected = {}
    for line in result.stdout.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif line.startswith("+++ "):
            current = None
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))? @@", line)
            line_number = int(match.group(1)) if match else None
        elif line.startswith("+") and not line.startswith("+++"):
            if current is not None and line_number is not None:
                selected.setdefault(current, []).append((line_number, line[1:]))
                line_number += 1
        elif line.startswith(" ") and line_number is not None:
            line_number += 1
    return selected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("secrets", "privacy"), required=True)
    parser.add_argument("--range", dest="commit_range")
    args = parser.parse_args()
    selected_rules = rules()[args.mode]
    findings = 0

    if args.commit_range:
        files = changed_lines(args.commit_range)
        inputs = ((path, entries) for path, entries in files.items())
    else:
        inputs = ((path, list(enumerate(open(path, encoding="utf-8", errors="replace"), 1))) for path in tracked_files())

    for path, entries in inputs:
        for line_number, content in entries:
            for name, pattern in selected_rules:
                for match in pattern.finditer(content):
                    if name == "email_address" and allowed_email(match.group(0)):
                        continue
                    print(f"{path}:{line_number}: {name}")
                    findings += 1
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
