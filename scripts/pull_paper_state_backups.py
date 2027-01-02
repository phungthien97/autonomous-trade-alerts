"""Pull verified Paper-state backup archives from the VPS to this machine.

This is a recovery-copy utility, not a trading process. It uses the existing
operator SSH key, downloads to temporary files, verifies archive size and
SHA-256 against the remote manifest before renaming, and prunes only archives
matching the backup tool's naming contract in the dedicated local directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ARCHIVE_RE = re.compile(r"^paper-state-\d{8}T\d{6}Z\.tar\.gz$")
LATEST_MANIFEST_NAME = "latest-manifest.json"


def valid_archive_name(name: str) -> bool:
    return bool(ARCHIVE_RE.fullmatch(str(name)))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_expectations(manifest_path: Path, archive_name: str) -> tuple[int, str]:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    archive_meta = manifest.get("archive") or {}
    expected_sha = str(archive_meta.get("sha256") or "")
    expected_bytes = int(archive_meta.get("bytes") or 0)
    if manifest.get("archive_name") != archive_name or not expected_sha or expected_bytes <= 0:
        raise ValueError(f"manifest is incomplete or mismatched for {archive_name}")
    return expected_bytes, expected_sha


def parse_remote_archive_listing(text: str) -> list[str]:
    names: list[str] = []
    for raw in str(text).splitlines():
        name = raw.strip()
        if not name:
            continue
        if not valid_archive_name(name):
            raise ValueError(f"unexpected remote archive name: {name!r}")
        names.append(name)
    return sorted(set(names))


def prune_local_archives(local_dir: Path, *, retention_count: int) -> list[str]:
    """Remove only oldest backup-tool archives/manifests in a dedicated directory."""
    keep = max(0, int(retention_count))
    archives = sorted(
        (
            path
            for path in Path(local_dir).glob("paper-state-*.tar.gz")
            if path.is_file() and valid_archive_name(path.name)
        ),
        key=lambda path: path.name,
    )
    excess = max(0, len(archives) - keep)
    removed: list[str] = []
    for archive in archives[:excess]:
        manifest = archive.with_name(archive.name + ".manifest.json")
        archive.unlink()
        manifest.unlink(missing_ok=True)
        removed.append(archive.name)
    valid_names = {path.name for path in archives[excess:]}
    for manifest in Path(local_dir).glob("paper-state-*.tar.gz.manifest.json"):
        archive_name = manifest.name[: -len(".manifest.json")]
        if valid_archive_name(archive_name) and archive_name not in valid_names:
            manifest.unlink(missing_ok=True)
    return removed


def _run(command: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def _require_success(result: subprocess.CompletedProcess[str], description: str) -> str:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:1200]
        raise RuntimeError(f"{description} failed with exit {result.returncode}: {detail}")
    return result.stdout


def _scp_download(
    *,
    scp_command: str,
    identity_file: Path,
    connect_timeout: int,
    remote_spec: str,
    local_path: Path,
) -> None:
    result = _run(
        [
            scp_command,
            "-q",
            "-i",
            str(identity_file),
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={int(connect_timeout)}",
            remote_spec,
            str(local_path),
        ],
        timeout=max(120, int(connect_timeout) + 180),
    )
    _require_success(result, f"download {remote_spec}")


def pull_backups(
    *,
    host: str,
    user: str,
    identity_file: Path,
    remote_dir: str,
    local_dir: Path,
    retention_count: int,
    connect_timeout: int,
    ssh_command: str,
    scp_command: str,
) -> dict[str, Any]:
    local_dir = Path(local_dir)
    local_dir.mkdir(parents=True, exist_ok=True)
    identity_file = Path(identity_file)
    if not identity_file.is_file():
        raise FileNotFoundError(f"SSH identity file does not exist: {identity_file}")
    remote = f"{user}@{host}"
    list_command = (
        f"cd {remote_dir} 2>/dev/null && ls paper-state-*.tar.gz 2>/dev/null || true"
    )
    listing = _run(
        [
            ssh_command,
            "-i",
            str(identity_file),
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={int(connect_timeout)}",
            remote,
            list_command,
        ],
        timeout=max(30, int(connect_timeout) + 15),
    )
    names = parse_remote_archive_listing(_require_success(listing, "remote backup listing"))

    copied: list[str] = []
    skipped_existing: list[str] = []
    verified_existing: list[str] = []
    for name in names:
        archive_path = local_dir / name
        manifest_name = name + ".manifest.json"
        manifest_path = local_dir / manifest_name
        if archive_path.exists() and manifest_path.exists():
            try:
                expected_bytes, expected_sha = manifest_expectations(manifest_path, name)
                if archive_path.stat().st_size == expected_bytes and sha256_file(archive_path) == expected_sha:
                    skipped_existing.append(name)
                    verified_existing.append(name)
                    continue
            except (OSError, ValueError, json.JSONDecodeError):
                pass

        token = uuid.uuid4().hex
        temp_archive = local_dir / f".{name}.{token}.download"
        temp_manifest = local_dir / f".{manifest_name}.{token}.download"
        try:
            _scp_download(
                scp_command=scp_command,
                identity_file=identity_file,
                connect_timeout=connect_timeout,
                remote_spec=f"{remote}:{remote_dir}/{manifest_name}",
                local_path=temp_manifest,
            )
            expected_bytes, expected_sha = manifest_expectations(temp_manifest, name)
            _scp_download(
                scp_command=scp_command,
                identity_file=identity_file,
                connect_timeout=connect_timeout,
                remote_spec=f"{remote}:{remote_dir}/{name}",
                local_path=temp_archive,
            )
            actual_bytes = temp_archive.stat().st_size
            actual_sha = sha256_file(temp_archive)
            if actual_bytes != expected_bytes or actual_sha != expected_sha:
                raise ValueError(
                    f"backup integrity mismatch for {name}: "
                    f"bytes {actual_bytes}/{expected_bytes}, sha256 {actual_sha}/{expected_sha}"
                )
            os.replace(temp_archive, archive_path)
            os.replace(temp_manifest, manifest_path)
            copied.append(name)
            verified_existing.append(name)
        except Exception:
            temp_archive.unlink(missing_ok=True)
            temp_manifest.unlink(missing_ok=True)
            raise

    # Copy the latest pointer as diagnostic metadata. It is small and not part
    # of per-archive integrity verification.
    temp_latest = local_dir / f".{LATEST_MANIFEST_NAME}.{uuid.uuid4().hex}.download"
    try:
        _scp_download(
            scp_command=scp_command,
            identity_file=identity_file,
            connect_timeout=connect_timeout,
            remote_spec=f"{remote}:{remote_dir}/{LATEST_MANIFEST_NAME}",
            local_path=temp_latest,
        )
        os.replace(temp_latest, local_dir / LATEST_MANIFEST_NAME)
    except Exception:
        # A missing latest pointer should not invalidate verified archives.
        temp_latest.unlink(missing_ok=True)

    removed = prune_local_archives(local_dir, retention_count=retention_count)
    return {
        "at_utc": datetime.now(timezone.utc).isoformat(),
        "remote_archive_count": len(names),
        "copied": copied,
        "copied_count": len(copied),
        "skipped_existing_count": len(skipped_existing),
        "verified_archive_count": len(verified_existing),
        "pruned": removed,
        "pruned_count": len(removed),
        "local_archive_count": len(list(local_dir.glob("paper-state-*.tar.gz"))),
        "local_dir": str(local_dir),
    }


def append_log(local_dir: Path, payload: dict[str, Any]) -> None:
    path = Path(local_dir) / "pull.log"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pull verified VPS Paper-state backups to this machine")
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="ubuntu")
    parser.add_argument("--identity-file", type=Path, required=True)
    parser.add_argument("--remote-dir", default="/home/ubuntu/autonomous-trade-backups/state-snapshots")
    parser.add_argument("--local-dir", type=Path, required=True)
    parser.add_argument("--retention-count", type=int, default=30)
    parser.add_argument("--connect-timeout", type=int, default=15)
    parser.add_argument("--ssh-command", default="ssh")
    parser.add_argument("--scp-command", default="scp")
    args = parser.parse_args(argv)

    try:
        result = pull_backups(
            host=args.host,
            user=args.user,
            identity_file=args.identity_file,
            remote_dir=args.remote_dir,
            local_dir=args.local_dir,
            retention_count=args.retention_count,
            connect_timeout=args.connect_timeout,
            ssh_command=args.ssh_command,
            scp_command=args.scp_command,
        )
        payload = {"ok": True, **result}
        append_log(args.local_dir, payload)
        print(json.dumps(payload, sort_keys=True))
        return 0
    except Exception as exc:
        payload = {
            "ok": False,
            "at_utc": datetime.now(timezone.utc).isoformat(),
            "error": str(exc),
            "local_dir": str(args.local_dir),
        }
        try:
            args.local_dir.mkdir(parents=True, exist_ok=True)
            append_log(args.local_dir, payload)
        except Exception:
            pass
        print(json.dumps(payload, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
