"""Project discovery, strict configuration parsing and portable globs."""

from pathlib import Path

import pytest

from rimeguard.config import is_excluded, load_config, validate_excludes


def test_discovery_is_local_and_does_not_merge_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_config() == {}
    pyproject = Path("pyproject.toml")
    pyproject.write_text('[project]\nname = "demo"', encoding="utf-8")
    assert load_config() == {}
    with pytest.raises(ValueError, match="Missing"):
        load_config(pyproject)
    pyproject.write_text("[tool.rimeguard]\nsmt = true", encoding="utf-8")
    assert load_config() == {"smt": True}
    Path("rimeguard.toml").write_text("verbose = false", encoding="utf-8")
    assert load_config() == {"verbose": False}
    assert load_config(pyproject) == {"smt": True}
    assert load_config(disabled=True) == {}
    with pytest.raises(ValueError, match="mutually exclusive"):
        load_config(pyproject, disabled=True)
    Path("lua").mkdir()
    monkeypatch.chdir("lua")
    assert load_config() == {}


def test_paths_relative_to_explicit_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("ci").mkdir()
    config = Path("ci/check.toml")
    config.write_text(
        """
        format = "SARIF"
        baseline = "accepted.json"
        rules = "audit.yaml"
        assume_absent = ["optional"]
        exclude = ["vendor/", "mod/**/demo.lua"]
        fail_on_new = true
        """,
        encoding="utf-8",
    )
    assert load_config(config) == {
        "format": "sarif",
        "baseline": tmp_path / "ci/accepted.json",
        "rules": tmp_path / "ci/audit.yaml",
        "assume_absent": ["optional"],
        "exclude": ["vendor/", "mod/**/demo.lua"],
        "fail_on_new": True,
    }
    with pytest.raises(FileNotFoundError):
        load_config(Path("absent.toml"))


@pytest.mark.parametrize(
    "text",
    [
        "smt = 1",
        "smt = false\nsmt = true",
        "smt = ",
        'format = "xml"',
        "format = []",
        'out = "file.json"',
        'write_baseline = "b.json"',
        'rules = " "',
        "baseline = 5",
        'assume_absent = "foo"',
        'exclude = [""]',
        'exclude = ["../etc"]',
        "fail_on_violation = true\nfail_on_new = true",
    ],
)
def test_invalid_config_does_not_fall_back(tmp_path, monkeypatch, text):
    monkeypatch.chdir(tmp_path)
    Path("rimeguard.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_config()


@pytest.mark.parametrize("text", ["tool = 1", "[tool]\nrimeguard = true"])
def test_tables_required_in_pyproject(tmp_path, text):
    path = tmp_path / "pyproject.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="table"):
        load_config(path)


@pytest.mark.parametrize("pattern", ["", ".", "a/./b", "a/../b", "a//b", "/etc", "C:/x", r"a\b"])
def test_exclusion_must_be_relative_posix(pattern):
    with pytest.raises(ValueError, match="relative POSIX"):
        validate_excludes([pattern])


@pytest.mark.parametrize(
    ("pattern", "relative", "expected"),
    [
        ("vendor/", "src/vendor/a.lua", True),
        ("vendor", "vendors/a.lua", False),
        ("*.lua/", "test.lua", False),
        ("*.tmp.lua", "arch/x.tmp.lua", True),
        ("lib/*.lua", "src/lib/a.lua", False),
        ("lib/*.lua", "lib/a/b.lua", False),
        ("lib/**/a.lua", "lib/a.lua", True),
        ("lib/**/a.lua", "lib/c/d/a.lua", True),
        ("src/**", "src/lib/a.lua", True),
        ("**/gen?/test[12].lua", "gen1/test2.lua", True),
        ("**/gen?/test[12].lua", "Gen1/test2.lua", False),
        ("nested/path/", "nested/path/b.lua", True),
        ("nested/path/", "x/nested/path/b.lua", False),
    ],
)
def test_glob(pattern, relative, expected):
    validate_excludes([pattern])
    assert is_excluded(relative, ["never", pattern]) is expected
