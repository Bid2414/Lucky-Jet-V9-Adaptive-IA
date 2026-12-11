# -*- coding: utf-8 -*-
"""FadeHost-local, integrity-checked snapshots for Lucky Jet V9.

This intentionally replaces the Replit Object Storage adapter. Backups live
outside DATA_DIR on the same persistent FadeHost volume and are restored only
from snapshots created by this installation. No external/legacy store is read.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile
import threading
import time
import uuid

_LOCK = threading.RLock()
_TIMER_LOCK = threading.Lock()
_TIMER = None
_BACKUP_DIR = Path(os.getenv("LUCKY_JET_V9_BACKUP_DIR", "/data/lucky_jet_v9_fadehost_clean/backups")).resolve()
_KEEP = max(2, int(os.getenv("LUCKY_JET_BACKUP_KEEP", "10")))


def _has_payload(root: Path) -> bool:
    return root.is_dir() and any(p.is_file() for p in root.rglob("*")
                                  if p.name != "migration_manifest_v9.json"
                                  and "temp" not in p.relative_to(root).parts)


def _safe_name(name: str) -> bool:
    p = PurePosixPath(name.replace("\\", "/"))
    return bool(p.parts) and not p.is_absolute() and all(x not in ("", ".", "..") for x in p.parts)


def _latest_manifest():
    manifests = sorted(_BACKUP_DIR.glob("snapshot-*.json"), key=lambda p: p.name, reverse=True)
    for manifest in manifests:
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            archive = (_BACKUP_DIR / str(data["archive"])).resolve()
            if archive.parent != _BACKUP_DIR or not archive.is_file():
                continue
            raw_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
            if raw_hash != data.get("sha256"):
                logging.error("[V9 BACKUP] SHA256 invalide: %s", archive.name)
                continue
            return manifest, archive, data
        except Exception:
            logging.exception("[V9 BACKUP] manifeste illisible: %s", manifest)
    return None, None, None


def restore_latest_snapshot(data_dir: str) -> dict:
    root = Path(data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not _BACKUP_DIR.exists():
        return {"status": "no_fadehost_backup", "restored": 0}
    with _LOCK:
        manifest, archive_path, meta = _latest_manifest()
        if archive_path is None:
            return {"status": "no_valid_fadehost_backup", "restored": 0}
        restored, skipped = [], []
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                if not member.isfile() or not _safe_name(member.name):
                    continue
                parts = PurePosixPath(member.name).parts
                if not parts or parts[0] != root.name or len(parts) < 2 or parts[1] == "temp":
                    continue
                rel = Path(*parts[1:])
                target = (root / rel).resolve()
                if os.path.commonpath([str(root), str(target)]) != str(root):
                    raise ValueError("Chemin de restauration hors du répertoire V9")
                if target.exists():
                    skipped.append(rel.as_posix())
                    continue
                src = archive.extractfile(member)
                if src is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".restore-" + uuid.uuid4().hex)
                with tmp.open("xb") as out:
                    out.write(src.read())
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.link(tmp, target)
                except FileExistsError:
                    skipped.append(rel.as_posix())
                finally:
                    tmp.unlink(missing_ok=True)
                if target.exists():
                    restored.append(rel.as_posix())
        return {"status": "restored" if restored else "already_current",
                "restored": len(restored), "skipped_existing": len(skipped),
                "sha256": meta.get("sha256"), "backup": archive_path.name}


def flush_snapshot(data_dir: str) -> dict:
    root = Path(data_dir).resolve()
    if not _has_payload(root):
        return {"status": "empty_memory", "files": 0}
    _BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
        token = uuid.uuid4().hex[:8]
        archive_name = f"snapshot-{stamp}-{token}.tar.gz"
        archive_path = _BACKUP_DIR / archive_name
        fd, temp_name = tempfile.mkstemp(prefix=".v9-snapshot-", suffix=".tar.gz", dir=_BACKUP_DIR)
        os.close(fd)
        count = 0
        try:
            with tarfile.open(temp_name, "w:gz", compresslevel=5) as tar:
                for path in sorted(root.rglob("*")):
                    if not path.is_file() or path.is_symlink():
                        continue
                    rel = path.relative_to(root)
                    if "temp" in rel.parts:
                        continue
                    tar.add(path, arcname=(root.name + "/" + rel.as_posix()), recursive=False)
                    count += 1
            digest = hashlib.sha256(Path(temp_name).read_bytes()).hexdigest()
            os.replace(temp_name, archive_path)
            manifest = {"version": 1, "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "archive": archive_name, "sha256": digest, "files": count,
                        "data_dir_name": root.name}
            mpath = _BACKUP_DIR / f"snapshot-{stamp}-{token}.json"
            mtmp = mpath.with_suffix(".json.tmp")
            mtmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(mtmp, mpath)
            # Retain only the newest complete snapshots.
            manifests = sorted(_BACKUP_DIR.glob("snapshot-*.json"), key=lambda p: p.name, reverse=True)
            for old in manifests[_KEEP:]:
                try:
                    data = json.loads(old.read_text(encoding="utf-8"))
                    (_BACKUP_DIR / str(data.get("archive", ""))).unlink(missing_ok=True)
                except Exception:
                    pass
                old.unlink(missing_ok=True)
            return {"status": "ok", "files": count, "sha256": digest, "backup": archive_name}
        finally:
            Path(temp_name).unlink(missing_ok=True)


def _timer_flush(data_dir: str):
    global _TIMER
    try:
        result = flush_snapshot(data_dir)
        logging.info("[V9 FADEHOST BACKUP] %s", result)
    except Exception:
        logging.exception("[V9 FADEHOST BACKUP] snapshot différé impossible")
    finally:
        with _TIMER_LOCK:
            _TIMER = None


def schedule_snapshot(data_dir: str, delay_seconds: int = 20) -> None:
    global _TIMER
    with _TIMER_LOCK:
        if _TIMER is not None and _TIMER.is_alive():
            return
        _TIMER = threading.Timer(max(1, int(delay_seconds)), _timer_flush, args=(data_dir,))
        _TIMER.daemon = True
        _TIMER.start()


def cancel_scheduled_snapshot() -> None:
    global _TIMER
    with _TIMER_LOCK:
        if _TIMER is not None:
            _TIMER.cancel()
            _TIMER = None
