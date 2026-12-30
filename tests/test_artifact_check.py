from __future__ import annotations

import importlib.util
import io
import struct
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_checker():
    """Load `scripts/check_artifacts_ship_addon.py` by path: `scripts/` is not a
    package, so loading by path needs no `sys.path` insertion and no lint
    suppression."""
    path = REPO_ROOT / "scripts" / "check_artifacts_ship_addon.py"
    spec = importlib.util.spec_from_file_location("check_artifacts_ship_addon", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK = _load_checker()

TRACKED = {
    "AutodeskFusionMCP.manifest": b'{"version": "0.7.3"}',
    "AutodeskFusionMCP.py": b"import os\n",
    "server/__init__.py": b"",
    "server/hints.py": b"X = 1\n",
}


def test_a_shipped_set_matching_the_tracked_set_is_clean():
    assert CHECK.shipped_findings(dict(TRACKED), TRACKED) == []


def test_a_missing_file_is_named():
    shipped = {k: v for k, v in TRACKED.items() if k != "server/hints.py"}

    (finding,) = CHECK.shipped_findings(shipped, TRACKED)

    assert "server/hints.py" in finding
    assert "missing" in finding


def test_an_extra_file_is_named():
    shipped = {**TRACKED, "server/stale.py": b""}

    (finding,) = CHECK.shipped_findings(shipped, TRACKED)

    assert "server/stale.py" in finding
    assert "extra" in finding


def test_a_byte_difference_is_named():
    shipped = {**TRACKED, "server/hints.py": b"X = 2\n"}

    (finding,) = CHECK.shipped_findings(shipped, TRACKED)

    assert "server/hints.py" in finding
    assert "differ" in finding


def test_a_tracked_file_outside_the_whitelist_is_a_finding():
    tracked = {**TRACKED, "icon.svg": b"<svg/>"}

    findings = CHECK.shipped_findings(dict(tracked), tracked)

    assert any("icon.svg" in f and "installer would not copy" in f for f in findings)


def test_a_tracked_nested_manifest_is_a_finding():
    """Only the root manifest names and ships the add-in; a nested one is data the
    installer skips, so its presence in the wheel is the silent case."""
    tracked = {**TRACKED, "server/Other.manifest": b"{}"}

    (finding,) = CHECK.shipped_findings(dict(tracked), tracked)

    assert "server/Other.manifest" in finding
    assert "installer would not copy" in finding


def _wheel(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(f"autodesk_fusion_mcp/addon/{name}", data)
    return path


def _sdist(path: Path, entries: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(f"pkg-0.7.3/addon/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _addon_zip(
    path: Path, entries: dict[str, bytes], folder: str = "AutodeskFusionMCP"
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(f"{folder}/{name}", data)
    return path


def test_a_wheel_is_read_under_its_package_prefix(tmp_path: Path):
    path = _wheel(tmp_path / "a.whl", TRACKED)

    assert CHECK.read_artifact(path) == TRACKED


def test_an_sdist_is_read_under_its_distribution_directory(tmp_path: Path):
    path = _sdist(tmp_path / "a.tar.gz", TRACKED)

    assert CHECK.read_artifact(path) == TRACKED


def test_a_zip_is_read_under_its_add_in_folder(tmp_path: Path):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)

    assert CHECK.read_artifact(path) == TRACKED


def test_a_zip_with_a_missing_file_is_a_finding(tmp_path: Path, monkeypatch, capsys):
    path = _addon_zip(
        tmp_path / "addon.zip",
        {k: v for k, v in TRACKED.items() if k != "server/hints.py"},
    )
    monkeypatch.setattr(CHECK, "tracked_add_on", lambda _root: TRACKED)

    assert CHECK.main([str(path)]) == 1

    stderr = capsys.readouterr().err
    assert f"{path}: server/hints.py is missing from the artifact" in stderr


def test_a_zip_with_an_extra_file_is_a_finding(tmp_path: Path, monkeypatch, capsys):
    path = _addon_zip(tmp_path / "addon.zip", {**TRACKED, "server/stale.py": b""})
    monkeypatch.setattr(CHECK, "tracked_add_on", lambda _root: TRACKED)

    assert CHECK.main([str(path)]) == 1

    stderr = capsys.readouterr().err
    assert f"{path}: server/stale.py is extra" in stderr


def test_a_zip_with_a_byte_difference_is_a_finding(tmp_path: Path, monkeypatch, capsys):
    path = _addon_zip(tmp_path / "addon.zip", {**TRACKED, "server/hints.py": b"X"})
    monkeypatch.setattr(CHECK, "tracked_add_on", lambda _root: TRACKED)

    assert CHECK.main([str(path)]) == 1

    stderr = capsys.readouterr().err
    assert f"{path}: server/hints.py differs from the tracked file" in stderr


def _replace_first_entry(
    path: Path, *, local_offset: int, central_offset: int, value: int
) -> None:
    """Patch one header byte of the first zip entry and its central-directory copy."""
    data = bytearray(path.read_bytes())
    data[data.index(b"PK\x03\x04") + local_offset] = value
    data[data.index(b"PK\x01\x02") + central_offset] = value
    path.write_bytes(bytes(data))


def _duplicate_wheel(path: Path, name: str, entries: dict[str, bytes]) -> Path:
    with (
        pytest.warns(UserWarning, match="Duplicate name"),
        zipfile.ZipFile(path, "w") as archive,
    ):
        for data in entries.values():
            archive.writestr(f"autodesk_fusion_mcp/addon/{name}", data)
    return path


def _duplicate_sdist(path: Path, name: str, entries: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for data in entries.values():
            info = tarfile.TarInfo(f"pkg-0.7.3/addon/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_a_wheel_with_a_repeated_entry_is_refused(tmp_path: Path, capsys):
    path = _duplicate_wheel(
        tmp_path / "addon.whl",
        "server/hints.py",
        {"first": b"X = 1\n", "second": b"X = 2\n"},
    )

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "repeats entry" in stderr
    assert "server/hints.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_an_sdist_with_a_repeated_entry_is_refused(tmp_path: Path, capsys):
    path = _duplicate_sdist(
        tmp_path / "addon.tar.gz",
        "server/hints.py",
        {"first": b"X = 1\n", "second": b"X = 2\n"},
    )

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "repeats entry" in stderr
    assert "server/hints.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_folder_not_named_after_its_manifest_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED, folder="WrongName")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "WrongName" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_files_outside_the_add_in_folder_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("README.md", b"stray")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "README.md is outside the add-in folder" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_an_empty_zip_is_refused(tmp_path: Path, capsys):
    path = tmp_path / "addon.zip"
    with zipfile.ZipFile(path, "w"):
        pass

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "add-in folder" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_without_a_manifest_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(
        tmp_path / "addon.zip",
        {k: v for k, v in TRACKED.items() if not k.endswith(".manifest")},
    )

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "must hold one manifest" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_two_manifests_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", {**TRACKED, "Other.manifest": b"{}"})

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "Other.manifest" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_without_its_entry_point_is_refused(tmp_path: Path, capsys):
    entries = {k: v for k, v in TRACKED.items() if k != "AutodeskFusionMCP.py"}
    path = _addon_zip(tmp_path / "addon.zip", {**entries, "Other.py": b""})

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "AutodeskFusionMCP.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_directory_entries_reads_its_files(tmp_path: Path):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("AutodeskFusionMCP/", b"")
        archive.writestr("AutodeskFusionMCP/server/", b"")

    assert CHECK.read_artifact(path) == TRACKED


def test_root_manifests_ignores_hidden_and_nested_manifests():
    names = [
        ".Hidden.manifest",
        "Nested/Addon.manifest",
        "AutodeskFusionMCP.manifest",
    ]

    assert CHECK.root_manifests(names) == ["AutodeskFusionMCP.manifest"]


def test_a_zip_with_a_traversal_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("AutodeskFusionMCP/../escape.py", b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert "escape.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_a_traversal_directory_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("AutodeskFusionMCP/../evil/", b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_a_drive_qualified_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("C:/evil.py", b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_a_backslash_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("AutodeskFusionMCP/evil.py", b"")
    # zipfile normalises a backslash while writing, so patch the stored name in place.
    patch = path.read_bytes().replace(
        b"AutodeskFusionMCP/evil.py", b"AutodeskFusionMCP\\evil.py"
    )
    path.write_bytes(patch)

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_a_control_character_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("AutodeskFusionMCP/a\x01b.py", b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


@pytest.mark.parametrize(
    "entry",
    [
        "AutodeskFusionMCP/./evil.py",
        "AutodeskFusionMCP//evil.py",
        "AutodeskFusionMCP/evil.py.",
        "AutodeskFusionMCP/evil.py ",
        "AutodeskFusionMCP/CON.txt",
        "AutodeskFusionMCP/COM¹.txt",
        "AutodeskFusionMCP/\x80evil.py",
    ],
)
def test_a_zip_with_an_unsafe_entry_is_refused(tmp_path: Path, capsys, entry):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(entry, b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "unsafe entry" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_a_repeated_entry_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with (
        pytest.warns(UserWarning, match="Duplicate name"),
        zipfile.ZipFile(path, "a") as archive,
    ):
        archive.writestr("AutodeskFusionMCP/server/hints.py", b"X = 1\n")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "server/hints.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_duplicate_entry_refusal_is_one_line_on_the_cli(tmp_path: Path):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with (
        pytest.warns(UserWarning, match="Duplicate name"),
        zipfile.ZipFile(path, "a") as archive,
    ):
        archive.writestr("AutodeskFusionMCP/server/hints.py", b"X = 1\n")

    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "check_artifacts_ship_addon.py"),
            str(path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 2
    assert "repeats entry" in completed.stderr
    assert "server/hints.py" in completed.stderr
    assert len(completed.stderr.strip().splitlines()) == 1, completed.stderr


def test_a_corrupt_zip_is_refused_not_a_traceback(tmp_path: Path, capsys):
    path = tmp_path / "addon.zip"
    path.write_bytes(b"not a zip")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_truncated_zip_is_refused_not_a_traceback(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    path.write_bytes(path.read_bytes()[:-10])

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_an_encrypted_zip_is_refused_not_a_traceback(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    _replace_first_entry(path, local_offset=6, central_offset=8, value=1)

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_unsupported_compression_is_refused_not_a_traceback(
    tmp_path: Path, capsys
):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    _replace_first_entry(path, local_offset=8, central_offset=10, value=99)

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_malformed_utf8_entry_name_is_refused_not_a_traceback(
    tmp_path: Path, capsys
):
    path = tmp_path / "addon.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in TRACKED.items():
            archive.writestr(f"AutodeskFusionMCP/{name}", content)
    old = b"AutodeskFusionMCP/AutodeskFusionMCP.manifest"
    new = b"AutodeskFusionMCP/\xffutodeskFusionMCP.manifest"
    assert len(old) == len(new)
    data = bytearray(path.read_bytes().replace(old, new))
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        index = bytes(data).find(signature)
        flags = int.from_bytes(data[index + offset : index + offset + 2], "little")
        data[index + offset : index + offset + 2] = (flags | 0x800).to_bytes(
            2, "little"
        )
    path.write_bytes(bytes(data))

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "cannot be read as an artifact" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_corrupt_lzma_data_is_refused_not_a_traceback(
    tmp_path: Path, capsys
):
    path = tmp_path / "addon.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_LZMA) as archive:
        for name, content in TRACKED.items():
            archive.writestr(f"AutodeskFusionMCP/{name}", content)
    data = bytearray(path.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", data, 26)
    payload = 30 + name_length + extra_length
    for offset in range(4, 8):
        data[payload + offset] ^= 0xFF
    path.write_bytes(bytes(data))

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "cannot be read as an artifact" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_with_two_top_level_folders_is_refused(tmp_path: Path, capsys):
    path = _addon_zip(tmp_path / "addon.zip", TRACKED)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("Extra/file.py", b"")

    with pytest.raises(SystemExit) as refused:
        CHECK.read_artifact(path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "Extra" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_zip_is_checked_alone_and_its_match_is_printed(tmp_path: Path, capsys):
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    path = _addon_zip(tmp_path / "AutodeskFusionMCP-v0.22.0.zip", tracked)

    assert CHECK.main([str(path)]) == 0

    matched = f"{len(tracked)} add-on files match addon/"
    assert capsys.readouterr().out.splitlines() == [f"{path}: {matched}"]


def test_an_unreadable_artifact_is_refused_not_guessed(tmp_path: Path):
    with pytest.raises(SystemExit) as exc:
        CHECK.read_artifact(tmp_path / "notes.txt")

    assert exc.value.code == 2


def test_the_usage_names_the_zip_as_an_artifact(capsys):
    assert CHECK.main([]) == 2
    assert ".zip" in capsys.readouterr().err


def test_a_missing_artifact_is_cannot_check_not_a_finding(tmp_path: Path):
    with pytest.raises(SystemExit) as exc:
        CHECK.read_artifact(tmp_path / "absent.whl")

    assert exc.value.code == 2


def test_absent_git_is_cannot_check_not_a_finding(monkeypatch, tmp_path: Path):
    def no_git(*_args: object, **_kwargs: object):
        raise FileNotFoundError("git")

    monkeypatch.setattr(CHECK.subprocess, "run", no_git)

    with pytest.raises(SystemExit) as exc:
        CHECK.tracked_add_on(tmp_path)

    assert exc.value.code == 2


def test_a_tracked_file_gone_from_the_tree_is_cannot_check(
    monkeypatch, tmp_path: Path, capsys
):
    """`git ls-files` names the index, not the working tree, so a file deleted after
    being tracked is listed and cannot be read.  That is cannot check - the same
    answer absent git and an unreadable artifact get - not a finding, and not a
    traceback that exits 1 as if it were one."""
    listed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"addon/gone.py\0", stderr=b""
    )
    monkeypatch.setattr(CHECK.subprocess, "run", lambda *_args, **_kwargs: listed)

    with pytest.raises(SystemExit) as refused:
        CHECK.tracked_add_on(tmp_path)

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "gone.py" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_main_names_the_artifact_a_finding_came_from(tmp_path: Path, capsys):
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    clean = _wheel(tmp_path / "clean.whl", tracked)
    stale = _sdist(tmp_path / "stale.tar.gz", {**tracked, "server/hints.py": b""})

    assert CHECK.main([str(clean), str(stale)]) == 1

    stderr = capsys.readouterr().err
    assert f"{stale}: server/hints.py differs from the tracked file" in stderr
    assert f"{clean}:" not in stderr


def test_a_directory_argument_is_expanded_to_the_artifacts_it_holds(
    tmp_path: Path, capsys
):
    """PowerShell and cmd do not expand `dist/*.whl`, so the check expands it.

    The documented command names the directory for exactly this reason: a literal glob
    reaching `read_artifact` would be refused rather than checked.  The order is the
    directory's, sorted - `clean.tar.gz` before `clean.whl` - not wheels first.  A
    directory is a build output, so both artifacts have to be in it.
    """
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    wheel = _wheel(tmp_path / "clean.whl", tracked)
    sdist = _sdist(tmp_path / "clean.tar.gz", tracked)

    assert CHECK.main([str(tmp_path)]) == 0

    matched = f"{len(tracked)} add-on files match addon/"
    assert capsys.readouterr().out.splitlines() == [
        f"{sdist}: {matched}",
        f"{wheel}: {matched}",
    ]


def test_a_directory_holding_no_artifact_is_cannot_check_and_names_itself(
    tmp_path: Path, capsys
):
    """Checking nothing must not read as a clean run - an unbuilt `dist/` is common."""
    empty = tmp_path / "dist"
    empty.mkdir()

    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(empty)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert str(empty) in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_directory_picks_up_only_the_two_artifact_suffixes(tmp_path: Path, capsys):
    """`dist/` also collects signatures, notes and an SBOM; only artifacts are read.

    Pinned as ignoring them rather than refusing: a directory is the build output a
    maintainer points at, not a list of files to check one by one, so anything the
    release would publish beside the artifacts must not fail the check.
    """
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    wheel = _wheel(tmp_path / "clean.whl", tracked)
    sdist = _sdist(tmp_path / "clean.tar.gz", tracked)
    (tmp_path / "sbom.cdx.json").write_text("{}\n", encoding="utf-8")

    assert CHECK.main([str(tmp_path)]) == 0

    matched = f"{len(tracked)} add-on files match addon/"
    out = capsys.readouterr().out
    assert out.splitlines() == [f"{sdist}: {matched}", f"{wheel}: {matched}"]
    assert "sbom.cdx.json" not in out


def test_a_directory_holding_only_a_wheel_is_cannot_check(tmp_path: Path, capsys):
    """`uv build` producing one artifact must fail the gate, not pass over the half
    that exists: the release publishes both, and a missing sdist would go unnoticed."""
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    _wheel(tmp_path / "clean.whl", tracked)

    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(tmp_path)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert str(tmp_path) in stderr
    assert ".tar.gz" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_directory_named_like_an_artifact_is_not_counted(tmp_path: Path, capsys):
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    _wheel(tmp_path / "clean.whl", tracked)
    (tmp_path / "fake.tar.gz").mkdir()

    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(tmp_path)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert ".tar.gz" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_no_tracked_add_on_files_is_cannot_check(tmp_path: Path, monkeypatch, capsys):
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    wheel = _wheel(tmp_path / "clean.whl", tracked)
    monkeypatch.setattr(CHECK, "tracked_add_on", lambda _root: {})

    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(wheel)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert "tracks no files" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_directory_holding_only_an_sdist_is_cannot_check(tmp_path: Path, capsys):
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    _sdist(tmp_path / "clean.tar.gz", tracked)

    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(tmp_path)])

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert str(tmp_path) in stderr
    assert ".whl" in stderr
    assert len(stderr.strip().splitlines()) == 1, stderr


def test_a_file_argument_is_checked_alone(tmp_path: Path, capsys):
    """A maintainer naming one artifact asked for that one, not for a build output."""
    tracked = CHECK.tracked_add_on(REPO_ROOT)
    wheel = _wheel(tmp_path / "clean.whl", tracked)
    sdist = _sdist(tmp_path / "clean.tar.gz", tracked)

    assert CHECK.main([str(wheel)]) == 0
    assert CHECK.main([str(sdist)]) == 0

    matched = f"{len(tracked)} add-on files match addon/"
    assert capsys.readouterr().out.splitlines() == [
        f"{wheel}: {matched}",
        f"{sdist}: {matched}",
    ]


def test_a_path_that_is_neither_a_file_nor_a_directory_is_still_cannot_check(
    tmp_path: Path,
):
    """Expanding directories must not turn a missing artifact into a clean run."""
    with pytest.raises(SystemExit) as refused:
        CHECK.main([str(tmp_path / "absent.whl")])

    assert refused.value.code == 2


def test_a_refusal_message_is_one_stderr_line_whatever_it_is_handed(capsys):
    """`_refuse` promises one line, and a tracked file's own name now reaches it.

    A name containing a newline is legal on POSIX and arrives here through
    `tracked_add_on`, so collapsing in the one place that prints a refusal makes the
    promise the caller's to hold rather than each message's.
    """
    with pytest.raises(SystemExit) as refused:
        CHECK._refuse("addon/a\nb.py: cannot be read")

    assert refused.value.code == 2
    stderr = capsys.readouterr().err
    assert stderr.strip().splitlines() == ["addon/a b.py: cannot be read"]


def test_a_finding_naming_an_awkward_file_stays_one_line(
    monkeypatch, tmp_path: Path, capsys
):
    """`shipped_findings` embeds a tracked path, and a newline in one is legal on POSIX.

    Findings are a list, so a name must not turn one finding into two lines - the same
    reason `_refuse` collapses its message.
    """
    monkeypatch.setattr(CHECK, "tracked_add_on", lambda _root: {"gone\nfile.py": b"x"})
    monkeypatch.setattr(CHECK, "read_artifact", lambda _path: {})
    wheel = tmp_path / "clean.whl"
    wheel.write_bytes(b"")

    assert CHECK.main([str(wheel)]) == 1

    stderr = capsys.readouterr().err
    assert stderr.strip().splitlines() == [
        f"{wheel}: gone file.py is missing from the artifact"
    ]


def test_the_repository_tracks_every_add_on_file():
    tracked = CHECK.tracked_add_on(REPO_ROOT)

    assert set(tracked) == {
        "AutodeskFusionMCP.manifest",
        "AutodeskFusionMCP.py",
        "server/__init__.py",
        "server/cam_tool.py",
        "server/command_handler.py",
        "server/dispatch.py",
        "server/event_bridge.py",
        "server/fusion_api.py",
        "server/handler_assembly.py",
        "server/handler_base.py",
        "server/handler_cam.py",
        "server/handler_export.py",
        "server/handler_features.py",
        "server/handler_primitives.py",
        "server/handler_scene.py",
        "server/handler_sketch.py",
        "server/handler_surface.py",
        "server/hints.py",
        "server/hole_geometry.py",
        "server/http_server.py",
        "server/mcp_surface.py",
        "server/mutation_commands.py",
        "server/parameter_units.py",
        "server/reporting.py",
        "server/reporting_draft.py",
        "server/reporting_filing.py",
        "server/reporting_journal.py",
        "server/reporting_scrub.py",
        "server/reporting_surface.py",
        "server/rules.py",
        "server/schema_gate.py",
        "server/token.py",
        "server/tools.py",
    }
