"""User inputs and previously exported files survive failed CLI writes."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from rimeguard.cli import app

OUTPUTS = [
    ("cfg", "--out"), ("cg", "--out"), ("scan", "--out"), ("scan", "--write-baseline"),
]


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("main.lua").write_bytes(b"return 1")


def refused(command, *args, target="main.lua"):
    result = CliRunner().invoke(app, [command, target, *args])
    assert result.exit_code == 2, (result.output, result.exception)
    assert result.stderr
    assert Path("main.lua").read_bytes() == b"return 1"


@pytest.mark.parametrize(("command", "option"), OUTPUTS)
def test_reject_source_and_hard_link(command, option):
    refused(command, option, "main.lua")
    alias = Path("alias.json")
    alias.hardlink_to("main.lua")
    refused(command, option, str(alias))
    assert alias.samefile("main.lua")


def symlink(link, source):
    try:
        link.symlink_to(source)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")


@pytest.mark.parametrize(("command", "option"), OUTPUTS)
def test_reject_symlink_in_either_direction(command, option):
    symlink(Path("alias.json"), "main.lua")
    refused(command, option, "alias.json")
    assert Path("alias.json").is_symlink()

    Path("real.txt").write_bytes(b"return 2")
    symlink(Path("linked.lua"), "real.txt")
    refused(command, option, "real.txt", target="linked.lua")
    assert Path("real.txt").read_bytes() == b"return 2"


@pytest.mark.parametrize(("command", "option"), OUTPUTS)
def test_atomic_failure_keeps_previous_output(command, option, monkeypatch):
    dest = Path("previous.json")
    dest.write_bytes(b"previous")
    files = set(Path(".").iterdir())

    def fail_replace(self, target):
        assert self.parent.samefile(dest.parent) and self.stat().st_size
        assert target == dest
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    refused(command, option, str(dest))
    assert dest.read_bytes() == b"previous"
    assert set(Path(".").iterdir()) == files


def test_batch_and_config_inputs():
    Path("other.lua").write_bytes(b"return 2")
    refused("cfg", "--out", "main.lua", target=".")
    Path("rules.yaml").write_bytes(b"version: 1")
    refused("cg", "--out", "rules.yaml")
    assert Path("rules.yaml").read_bytes() == b"version: 1"
    Path("policy").write_bytes(b"version: 1")
    refused("scan", "--rules", "policy", "--out", "policy")
    assert Path("policy").read_bytes() == b"version: 1"


def test_check_both_destinations_before_writing():
    refused("scan", "--out", "new.json", "--write-baseline", "main.lua")
    refused("scan", "--out", "new.json", "--write-baseline", "./new.json")
    refused("scan", "--out", "new.json", "--write-baseline", ".")
    assert not Path("new.json").exists()
