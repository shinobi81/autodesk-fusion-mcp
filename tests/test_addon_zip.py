from __future__ import annotations

import importlib.util
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_builder():
    """Load `scripts/build_addon_zip.py` by path, like the artifact checker tests."""
    path = REPO_ROOT / "scripts" / "build_addon_zip.py"
    spec = importlib.util.spec_from_file_location("build_addon_zip", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = _load_builder()


def _tracked_add_on() -> list[str]:
    completed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--", "addon"],
        capture_output=True,
        check=True,
    )
    prefix = "addon/"
    return sorted(
        entry.removeprefix(prefix)
        for entry in completed.stdout.decode("utf-8").split("\0")
        if entry.startswith(prefix)
    )


def test_the_zip_holds_every_tracked_add_on_file_under_the_add_in_folder(tmp_path):
    output = tmp_path / "assets" / "AutodeskFusionMCP-v0.22.0.zip"

    assert BUILD.main([str(output)]) == 0

    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == [
            f"AutodeskFusionMCP/{relative}" for relative in _tracked_add_on()
        ]
        for relative in _tracked_add_on():
            assert (
                archive.read(f"AutodeskFusionMCP/{relative}")
                == (REPO_ROOT / "addon" / relative).read_bytes()
            )


def _temp_git_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    addon = root / "addon"
    (addon / "server").mkdir(parents=True)
    (addon / "Addon.manifest").write_text("{}\n", encoding="utf-8")
    (addon / "Addon.py").write_text("x = 1\n", encoding="utf-8")
    (addon / "server" / "__init__.py").write_text("", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "addon"], check=True)
    return root


def test_the_zip_bytes_are_reproducible(tmp_path):
    root = _temp_git_tree(tmp_path)
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    assert BUILD.build(first, root) == 0
    for path in (root / "addon").rglob("*"):
        if path.is_file():
            # Different mtimes, so only fixed zip metadata can keep the bytes equal.
            os.utime(path, (1_000_000, 1_000_000))
    assert BUILD.build(second, root) == 0
    for path in (root / "addon").rglob("*"):
        if path.is_file():
            os.utime(path, (2_000_000, 2_000_000))
    third = tmp_path / "third.zip"
    assert BUILD.build(third, root) == 0

    assert first.read_bytes() == second.read_bytes() == third.read_bytes()


def test_the_builder_packs_only_tracked_files(tmp_path):
    root = _temp_git_tree(tmp_path)
    (root / "addon" / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    output = tmp_path / "addon.zip"

    assert BUILD.build(output, root) == 0

    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == [
            "Addon/Addon.manifest",
            "Addon/Addon.py",
            "Addon/server/__init__.py",
        ]


def test_the_zip_entries_carry_a_fixed_timestamp(tmp_path):
    output = tmp_path / "addon.zip"
    assert BUILD.main([str(output)]) == 0

    with zipfile.ZipFile(output) as archive:
        for info in archive.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0)


def test_the_builder_creates_the_output_directory(tmp_path):
    output = tmp_path / "not-yet" / "addon.zip"

    assert BUILD.main([str(output)]) == 0
    assert output.is_file()


def _root_with_manifests(tmp_path: Path, names: list[str]) -> Path:
    addon = tmp_path / "addon"
    addon.mkdir()
    for name in names:
        (addon / name).write_text("{}", encoding="utf-8")
    return tmp_path


def test_the_builder_refuses_a_tree_without_one_manifest(tmp_path, capsys):
    root = _root_with_manifests(tmp_path, [])

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "manifest" in stderr


def test_the_builder_refuses_two_manifests(tmp_path, capsys):
    root = _root_with_manifests(tmp_path, ["One.manifest", "Two.manifest"])

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "One.manifest" in stderr
    assert "Two.manifest" in stderr


def test_the_builder_refuses_a_directory_named_like_a_manifest(tmp_path, capsys):
    root = _root_with_manifests(tmp_path, [])
    (root / "addon" / "Addon.manifest").mkdir()

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "Addon.manifest" in stderr


def test_the_builder_refuses_an_unwritable_output(tmp_path, capsys):
    output_is_directory = tmp_path / "output.zip"
    output_is_directory.mkdir()

    with pytest.raises(SystemExit) as refused:
        BUILD.main([str(output_is_directory)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_builder_refuses_a_missing_argument(capsys):
    assert BUILD.main([]) == 2
    assert "usage" in capsys.readouterr().err
