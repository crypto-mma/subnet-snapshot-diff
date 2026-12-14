#!/usr/bin/env python3
"""Fail on identity leaks, local paths, and banned copy in the repository and its history.

Scans every tracked or new (not ignored) text file, every file path, every commit
author, committer and message reachable from HEAD, and the remote URLs. The
patterns are assembled at runtime so this file never contains what it bans.
"""

import codecs
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDENTITY = "crypto-mma"
EMAIL = "crypto-mma@users.noreply.github.com"


def _hidden(*encoded):
    return "|".join(re.escape(codecs.decode(text, "rot13")) for text in encoded)


RULES = [
    ("previous repository owner", re.compile(_hidden("s-yno"), re.I)),
    ("personal handle", re.compile(_hidden("fhcrefj", "ffnat1105"), re.I)),
    ("personal name", re.compile(_hidden("fnatjbb", "puba8613"), re.I)),
    ("local absolute path", re.compile("/" + "Users" + "/|/" + "home" + "/[a-z]|[A-Za-z]:" + re.escape("\\") + "Users")),
    ("em dash", re.compile(chr(0x2014))),
    ("misread row check", re.compile(r"256\s+of\s+256\s+(rows\s+)?" + "match" + "ed", re.I)),
]
CREDENTIAL_URL = re.compile(r"https?://[^/\s@]+@")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)


def scan_text(label, text, findings):
    for number, line in enumerate(text.splitlines(), 1):
        for rule, pattern in RULES:
            if pattern.search(line):
                findings.append(f"{label}:{number}: {rule}")


def repo_files():
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed.returncode != 0:
        sys.exit("lint-hygiene: not a git repository")
    return sorted({name for name in listed.stdout.split("\0") if name})


def scan_files(findings):
    count = 0
    for name in repo_files():
        scan_text(f"path {name}", name, findings)
        path = ROOT / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        scan_text(name, text, findings)
        count += 1
    return count


def scan_history(findings):
    if git("rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        return 0
    log = git("log", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%P%x1f%B%x1e", "HEAD")
    commits = [entry.strip("\n") for entry in log.stdout.split("\x1e") if entry.strip()]
    for entry in commits:
        sha, author, author_email, committer, committer_email, parents, message = entry.split("\x1f", 6)
        label = f"commit {sha[:10]}"
        # Merge refs that CI creates for pull requests carry the forge's committer identity.
        if len(parents.split()) < 2:
            if (author, committer) != (IDENTITY, IDENTITY) or (author_email, committer_email) != (EMAIL, EMAIL):
                findings.append(f"{label}: author or committer is not {IDENTITY} <{EMAIL}>")
        scan_text(f"{label} identity", " ".join([author, author_email, committer, committer_email]), findings)
        scan_text(f"{label} message", message, findings)
    return len(commits)


def scan_remotes(findings):
    for line in git("remote", "-v").stdout.splitlines():
        if CREDENTIAL_URL.search(line):
            findings.append(f"remote: credentials embedded in URL ({line.split()[0]})")
        scan_text("remote", line, findings)


def main():
    findings = []
    files = scan_files(findings)
    commits = scan_history(findings)
    scan_remotes(findings)
    for finding in findings:
        print(finding)
    print(f"lint-hygiene: {files} text files, {commits} commits, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
