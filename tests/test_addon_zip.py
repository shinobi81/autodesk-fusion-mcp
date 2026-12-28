from __future__ import annotations

import importlib.util
import json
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


def _git_tree(
    tmp_path: Path,
    entries: dict[str, str] | None = None,
    *,
    manifests: tuple[str, ...] = ("Addon",),
) -> Path:
    """A temporary git repo whose index tracks the add-on files under `addon/`."""
    root = tmp_path / "repo"
    addon = root / "addon"
    addon.mkdir(parents=True)
    all_entries = dict(entries or {})
    for stem in manifests:
        all_entries.setdefault(f"{stem}.manifest", '{"version": "0.22.0"}\n')
        all_entries.setdefault(f"{stem}.py", "x = 1\n")
    for relative, text in all_entries.items():
        path = addon / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "addon"], check=True)
    return root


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


def test_the_zip_bytes_are_reproducible(tmp_path):
    root = _git_tree(tmp_path)
    outputs = [tmp_path / "first.zip", tmp_path / "second.zip", tmp_path / "third.zip"]
    assert BUILD.build(outputs[0], root) == 0
    for stamp, output in ((1_000_000, outputs[1]), (2_000_000, outputs[2])):
        for path in (root / "addon").rglob("*"):
            if path.is_file():
                # Different mtimes, so only fixed zip metadata can keep bytes equal.
                os.utime(path, (stamp, stamp))
        assert BUILD.build(output, root) == 0

    assert len({output.read_bytes() for output in outputs}) == 1


def test_the_zip_entries_carry_fixed_unix_metadata(tmp_path):
    output = tmp_path / "addon.zip"
    assert BUILD.main([str(output)]) == 0

    with zipfile.ZipFile(output) as archive:
        for info in archive.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            assert info.external_attr == 0o100644 << 16


def test_the_builder_creates_the_output_directory(tmp_path):
    output = tmp_path / "not-yet" / "addon.zip"

    assert BUILD.main([str(output)]) == 0
    assert output.is_file()


def test_the_builder_packs_only_tracked_files(tmp_path):
    root = _git_tree(tmp_path)
    (root / "addon" / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    output = tmp_path / "addon.zip"

    assert BUILD.build(output, root) == 0

    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == [
            "Addon/Addon.manifest",
            "Addon/Addon.py",
        ]


def test_an_untracked_manifest_does_not_name_the_folder_or_ship(tmp_path):
    root = _git_tree(tmp_path)
    (root / "addon" / "Extra.manifest").write_text(
        '{"version": "9.9.9"}\n', encoding="utf-8"
    )
    output = tmp_path / "addon.zip"

    assert BUILD.build(output, root) == 0

    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == [
            "Addon/Addon.manifest",
            "Addon/Addon.py",
        ]


def test_the_builder_refuses_a_tree_without_a_tracked_manifest(tmp_path, capsys):
    root = _git_tree(tmp_path, {"server/__init__.py": ""}, manifests=())

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "manifest" in stderr


def test_the_builder_refuses_two_tracked_manifests(tmp_path, capsys):
    root = _git_tree(tmp_path, manifests=("One", "Two"))

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "One.manifest" in stderr
    assert "Two.manifest" in stderr


def test_the_builder_refuses_a_manifest_without_its_entry_point(tmp_path, capsys):
    root = _git_tree(
        tmp_path,
        {
            "Addon.manifest": '{"version": "0.22.0"}\n',
            "Other.py": "x = 1\n",
        },
        manifests=(),
    )

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "Addon.py" in stderr


def test_the_builder_refuses_a_manifest_that_is_not_json(tmp_path, capsys):
    root = _git_tree(
        tmp_path,
        {"Addon.manifest": "{", "Addon.py": "x = 1\n"},
        manifests=(),
    )

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "JSON" in stderr


def test_the_builder_refuses_a_manifest_without_a_version(tmp_path, capsys):
    root = _git_tree(
        tmp_path,
        {"Addon.manifest": "{}\n", "Addon.py": "x = 1\n"},
        manifests=(),
    )

    with pytest.raises(SystemExit) as refused:
        BUILD.build(tmp_path / "out.zip", root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "version" in stderr


def test_the_builder_refuses_a_tag_that_does_not_name_the_manifest_version(
    tmp_path, capsys
):
    root = _git_tree(tmp_path)
    output = tmp_path / "out.zip"

    with pytest.raises(SystemExit) as refused:
        BUILD.build(output, root, tag="v0.23.0")

    assert refused.value.code == 2
    assert not output.exists()
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr
    assert "v0.23.0" in stderr
    assert "0.22.0" in stderr


def test_the_command_line_accepts_a_matching_tag(tmp_path):
    manifest = json.loads(
        (REPO_ROOT / "addon" / "AutodeskFusionMCP.manifest").read_text(encoding="utf-8")
    )
    output = tmp_path / "addon.zip"

    assert BUILD.main(["--tag", f"v{manifest['version']}", str(output)]) == 0
    assert output.is_file()


def test_a_failed_build_removes_the_partial_zip(tmp_path, monkeypatch, capsys):
    root = _git_tree(tmp_path)
    output = tmp_path / "out.zip"

    def failing_writestr(*_args: object, **_kwargs: object):
        raise OSError("disk full")

    monkeypatch.setattr(BUILD.zipfile.ZipFile, "writestr", failing_writestr)

    with pytest.raises(SystemExit) as refused:
        BUILD.build(output, root)

    assert refused.value.code == 2
    assert not output.exists()
    assert not (tmp_path / ".out.zip.tmp").exists()
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_failed_build_preserves_an_existing_output(tmp_path, monkeypatch):
    root = _git_tree(tmp_path)
    output = tmp_path / "out.zip"
    output.write_bytes(b"old")

    def failing_writestr(*_args: object, **_kwargs: object):
        raise OSError("disk full")

    monkeypatch.setattr(BUILD.zipfile.ZipFile, "writestr", failing_writestr)

    with pytest.raises(SystemExit) as refused:
        BUILD.build(output, root)

    assert refused.value.code == 2
    assert output.read_bytes() == b"old"


def test_a_failed_build_survives_a_temp_file_it_cannot_remove(
    tmp_path, monkeypatch, capsys
):
    root = _git_tree(tmp_path)
    output = tmp_path / "out.zip"

    def failing_writestr(*_args: object, **_kwargs: object):
        raise OSError("disk full")

    real_unlink = Path.unlink

    def failing_unlink(self, missing_ok: bool = False):
        if self.name == ".out.zip.tmp":
            raise OSError("locked")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(BUILD.zipfile.ZipFile, "writestr", failing_writestr)
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    with pytest.raises(SystemExit) as refused:
        BUILD.build(output, root)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_built_zip_passes_the_release_check(tmp_path, capsys):
    output = tmp_path / "AutodeskFusionMCP-v0.22.0.zip"
    assert BUILD.main([str(output)]) == 0
    capsys.readouterr()

    assert BUILD.CHECK.main([str(output)]) == 0

    matched = f"{len(_tracked_add_on())} add-on files match addon/"
    assert capsys.readouterr().out.splitlines() == [f"{output}: {matched}"]


def test_the_builder_refuses_an_unnamed_output(capsys):
    with pytest.raises(SystemExit) as refused:
        BUILD.main(["."])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "not a file name" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_builder_refuses_an_unwritable_output(tmp_path, capsys):
    output_is_directory = tmp_path / "output.zip"
    output_is_directory.mkdir()

    with pytest.raises(SystemExit) as refused:
        BUILD.main([str(output_is_directory)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_builder_refuses_when_the_checker_cannot_be_located(monkeypatch, capsys):
    monkeypatch.setattr(
        BUILD.importlib.util, "spec_from_file_location", lambda *_a, **_k: None
    )

    with pytest.raises(SystemExit) as refused:
        BUILD._load_checker()

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "cannot load" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_builder_refuses_when_the_checker_fails_to_import(monkeypatch, capsys):
    class FailingLoader:
        def create_module(self, spec):
            return None

        def exec_module(self, module):
            raise RuntimeError("boom")

    real = BUILD.importlib.util.spec_from_file_location

    def failing_spec(*args, **kwargs):
        spec = real(*args, **kwargs)
        assert spec is not None
        spec.loader = FailingLoader()
        return spec

    monkeypatch.setattr(BUILD.importlib.util, "spec_from_file_location", failing_spec)

    with pytest.raises(SystemExit) as refused:
        BUILD._load_checker()

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "cannot load" in stderr
    assert "boom" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_the_builder_refuses_bad_arguments(capsys):
    assert BUILD.main([]) == 2
    assert "usage" in capsys.readouterr().err
    assert BUILD.main(["--tag"]) == 2
    assert "usage" in capsys.readouterr().err
    assert BUILD.main(["one.zip", "two.zip"]) == 2
    assert "usage" in capsys.readouterr().err
