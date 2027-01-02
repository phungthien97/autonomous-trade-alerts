import hashlib
import json
from pathlib import Path

import pytest

from scripts.pull_paper_state_backups import (
    manifest_expectations,
    parse_remote_archive_listing,
    prune_local_archives,
    sha256_file,
    valid_archive_name,
)


def test_archive_name_validation_is_strict() -> None:
    assert valid_archive_name("paper-state-20270102T175028Z.tar.gz")
    assert not valid_archive_name("../paper-state-20270102T175028Z.tar.gz")
    assert not valid_archive_name("paper-state-20270102T175028Z.tar.gz.extra")
    assert not valid_archive_name("item7-pre-reset-20270101.tar.gz")


def test_parse_remote_archive_listing_sorts_and_rejects_unexpected_names() -> None:
    names = parse_remote_archive_listing(
        "paper-state-20270103T062400Z.tar.gz\n"
        "paper-state-20270102T062400Z.tar.gz\n"
    )
    assert names == [
        "paper-state-20270102T062400Z.tar.gz",
        "paper-state-20270103T062400Z.tar.gz",
    ]
    with pytest.raises(ValueError, match="unexpected remote archive"):
        parse_remote_archive_listing("../bad.tar.gz\n")


def test_manifest_expectations_requires_matching_archive_metadata(tmp_path) -> None:
    name = "paper-state-20270102T175028Z.tar.gz"
    manifest = tmp_path / (name + ".manifest.json")
    manifest.write_text(json.dumps({
        "archive_name": name,
        "archive": {"bytes": 123, "sha256": "abc"},
    }))
    assert manifest_expectations(manifest, name) == (123, "abc")

    manifest.write_text(json.dumps({"archive_name": "other", "archive": {"bytes": 123, "sha256": "abc"}}))
    with pytest.raises(ValueError, match="incomplete or mismatched"):
        manifest_expectations(manifest, name)


def test_sha256_file_matches_hashlib(tmp_path) -> None:
    path = tmp_path / "data.bin"
    payload = b"backup" * 1000
    path.write_bytes(payload)
    assert sha256_file(path) == hashlib.sha256(payload).hexdigest()


def test_prune_local_archives_removes_only_oldest_contract_files(tmp_path) -> None:
    names = [
        "paper-state-20270101T000000Z.tar.gz",
        "paper-state-20270102T000000Z.tar.gz",
        "paper-state-20270103T000000Z.tar.gz",
    ]
    for name in names:
        (tmp_path / name).write_text("archive")
        (tmp_path / (name + ".manifest.json")).write_text("{}")
    unrelated = tmp_path / "important-manual-backup.tar.gz"
    unrelated.write_text("keep")

    removed = prune_local_archives(tmp_path, retention_count=2)

    assert removed == [names[0]]
    assert not (tmp_path / names[0]).exists()
    assert not (tmp_path / (names[0] + ".manifest.json")).exists()
    assert (tmp_path / names[1]).exists()
    assert (tmp_path / names[2]).exists()
    assert unrelated.exists()
