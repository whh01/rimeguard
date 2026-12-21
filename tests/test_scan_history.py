"""Exercise the history check against disposable repositories only."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-c",
            "user.name=Tests",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        text=True,
    )


def check(repo: Path, expected: int) -> str:
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts/scan_history.py")],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == expected, (run.stdout, run.stderr)
    return run.stdout + run.stderr


def test_deleted_secret_and_commit_message(tmp_path: Path) -> None:
    git(tmp_path, "init")
    git(tmp_path, "commit", "--allow-empty", "-m", "initial")
    check(tmp_path, 0)
    path = tmp_path / ".env.private-filename"
    token = "ghp_" + "x" * 36
    path.write_bytes(b"." * (1024 * 1024 - 5) + token.encode())
    git(tmp_path, "add", "-f", path.name)
    home = "/Users/" + "private-name/secret"
    git(tmp_path, "commit", "-m", home)
    git(tmp_path, "rm", path.name)
    git(tmp_path, "commit", "-m", "remove")
    output = check(tmp_path, 1)
    assert "github-token" in output and "home-path" in output
    assert "sensitive-filename" in output
    assert token not in output and path.name not in output and home not in output


def test_shallow_clone_fails_closed(tmp_path: Path) -> None:
    git(tmp_path, "init")
    git(tmp_path, "commit", "--allow-empty", "-m", "initial")
    git(tmp_path, "clone", "--depth=1", tmp_path.as_uri(), "shallow")
    assert "full clone" in check(tmp_path / "shallow", 2)


@pytest.mark.skipif(not (ROOT / ".gitignore").exists(), reason="source archive without .gitignore")
def test_report_ignore_patterns(tmp_path: Path) -> None:
    git(tmp_path, "init")
    (tmp_path / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    ignored = ["report.md", "report.json", "demo/networked_report.md", "reports/out.json"]
    assert git(tmp_path, "check-ignore", *ignored, "docs/SAMPLE_REPORT.md").splitlines() == ignored
