"""Offline heuristic check of objects reachable from local Git refs.

Exit 0 for clean, 1 for findings, 2 for incomplete scans. Never print raw hits,
filenames, commit messages or Git errors. Uncommitted files are out of scope.
"""

import os
import re
import subprocess
import sys
from tempfile import TemporaryFile

RULES = {
    "private-key": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "github-token": rb"(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{30,}",
    "aws-key": rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    "pypi-token": rb"pypi-[A-Za-z0-9_-]{40,}",
    "embedded-password": rb"https?://[^/\s:@]{1,100}:[^/\s@]{4,200}@",
    "home-path": rb"(?:/(?:Users|home)/|[A-Za-z]:\\+Users\\+)[^/\\\s]+[/\\]",
}
SENSITIVE_NAME = re.compile(
    rb" (?:\.env(?:\.(?!example\x00)[^\x00]+)?|id_rsa|id_ed25519|[^\x00/]+\.(?:p12|pfx|key))\x00"
)
PATTERNS = {label: re.compile(pattern) for label, pattern in RULES.items()}
ENV = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}


def findings(data: bytes) -> set[str]:
    # A synthetic fixture in tests/test_phase3_analyzers.py.
    data = data.replace(b"/Users/me/notes.txt", b"")
    return {label for label, pattern in PATTERNS.items() if pattern.search(data)}


def scan() -> int:
    shallow = subprocess.check_output(
        ["git", "rev-parse", "--is-shallow-repository"], stderr=subprocess.DEVNULL, env=ENV
    )
    if shallow.strip() != b"false":
        print("Incomplete history. Use a full clone (fetch-depth: 0).", file=sys.stderr)
        return 2

    count = hits = 0
    with TemporaryFile() as ids:
        subprocess.run(
            ["git", "rev-list", "--objects", "--no-object-names", "--all"],
            stdout=ids,
            stderr=subprocess.DEVNULL,
            env=ENV,
            check=True,
        )
        ids.seek(0)
        with subprocess.Popen(
            ["git", "cat-file", "--batch"],
            stdin=ids,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=ENV,
        ) as proc:
            assert proc.stdout is not None
            stream = proc.stdout
            while header := stream.readline():
                oid, kind, size = header.split()
                remaining = int(size)
                labels = set()
                tail = b""
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("Truncated Git object")
                    data = tail + chunk
                    labels.update(findings(data))
                    if kind == b"tree" and SENSITIVE_NAME.search(data):
                        labels.add("sensitive-filename")
                    tail = chunk[-1024:]
                    remaining -= len(chunk)
                if stream.read(1) != b"\n":
                    raise ValueError("Invalid Git object")
                count += 1
                if labels:
                    hits += 1
                    print(oid.decode(), kind.decode(), ", ".join(sorted(labels)))
            if proc.wait() != 0 or not count:
                raise ValueError("Incomplete object list")
    print(f"Scanned {count} Git objects. Flagged {hits}.")
    return int(bool(hits))


if __name__ == "__main__":
    try:
        sys.exit(scan())
    except (OSError, ValueError, subprocess.SubprocessError):
        print("History check failed. Verify Git and the local object database.", file=sys.stderr)
        sys.exit(2)
