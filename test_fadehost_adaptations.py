import ast
import hashlib
import json
import math
from pathlib import Path

import v9_app_storage
from v9_registry import EventRegistry

ROOT = Path(__file__).parent


def test_event_registry_deduplicates_stable_batch_ids(tmp_path):
    registry = EventRegistry(str(tmp_path / "data"))
    first = registry.record_round_batch([1.2, 2.3, 1.4, 4.5, 2.1], "GameData365", "all", 5)
    second = registry.record_round_batch([1.2, 2.3, 1.4, 4.5, 2.1], "GameData365", "all", 5)
    rows = registry.read_all("round")
    assert first["count"] == 5
    assert second["count"] == 5
    assert len(rows) == 5
    assert len({x["event_id"] for x in rows}) == 5


def test_fadehost_snapshot_flush_and_restore_only_missing(tmp_path, monkeypatch):
    data = tmp_path / "data_v9"
    backups = tmp_path / "backups"
    data.mkdir()
    (data / "ai_state.json").write_text('{"fresh":true}', encoding="utf-8")
    monkeypatch.setattr(v9_app_storage, "_BACKUP_DIR", backups)
    result = v9_app_storage.flush_snapshot(str(data))
    assert result["status"] == "ok"
    (data / "ai_state.json").unlink()
    restored = v9_app_storage.restore_latest_snapshot(str(data))
    assert restored["restored"] == 1
    assert json.loads((data / "ai_state.json").read_text()) == {"fresh": True}


def test_fadehost_snapshot_rejects_tampered_archive(tmp_path, monkeypatch):
    data = tmp_path / "data_v9"
    backups = tmp_path / "backups"
    data.mkdir()
    (data / "one.txt").write_text("one", encoding="utf-8")
    monkeypatch.setattr(v9_app_storage, "_BACKUP_DIR", backups)
    result = v9_app_storage.flush_snapshot(str(data))
    archive = backups / result["backup"]
    archive.write_bytes(archive.read_bytes() + b"tamper")
    (data / "one.txt").unlink()
    restored = v9_app_storage.restore_latest_snapshot(str(data))
    assert restored["status"] == "no_valid_fadehost_backup"
    assert not (data / "one.txt").exists()


def _extract_function(name, env):
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(module, "main.py", "exec"), env)
    return env[name]


def test_ultra_prediction_is_not_sample_gated():
    env = {
        "math": math,
        "_v9_ultra_calibration_rows": lambda source=None: [],
        "_safe_float": lambda value, default=0.0: float(value) if value is not None else default,
        "_v6_percentile": lambda values, q: None,
    }
    fn = _extract_function("_v9_ultra_calibration_status", env)
    result = fn()
    assert result["unlocked"] is True
    assert result["required"] == 0
    assert result["count"] == 0
    assert result["evidence_level"] == "insufficient"


def test_level_estimates_do_not_force_assurance_below_reliability():
    def clamp(value, low, high):
        return max(low, min(high, value))
    def safe_float(value, default=0.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    env = {
        "math": math,
        "TARGET_RANGES": {"ultra": (5.0, 100.0)},
        "clamp": clamp,
        "safe_float": safe_float,
        "_v6_historical_level_ratios": lambda mode: {
            "status": "calibrated", "n": 100,
            "assurance_ratio": 0.90, "reliability_ratio": 0.20,
        },
        "_v9_absolute_empirical_level_calibration": lambda mode, minimum_samples=60: {
            "status": "insufficient_data", "weight": 0.0, "samples": 0,
        },
    }
    fn = _extract_function("recompute_target_levels", env)
    result = fn({"target": 10, "confidence": .5, "model_agreement": .5,
                 "evidence_confidence": .5, "novelty_score": .5,
                 "magnitude_confidence": .5}, "ultra", {})
    assert result["assurance"] > result["fiabilite"]
    assert result["confidence_levels"]["ordering_enforced"] is False


def test_build_has_no_replit_restore_or_ocr_manual_entry():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "from replit.object_storage" not in source
    assert "data_v8_backup_20261114.zip" not in source
    assert "pytesseract" not in source
    assert "def extract_cotes" not in source
    assert "def handle_text_cotes" not in source
    assert 'request.form.get("cotes"' not in source
    assert 'request.files.get("photo")' not in source
    assert 'OWNER_TELEGRAM_ID = "5898261434"' in source
    assert '"permanent": True' not in source
    assert 'LUCKY_JET_V9_COLLECTOR_INTERVAL_SECONDS' in source
    assert '/api/miniapp/analytics' in source


def test_collector_interval_respects_free_plan_quota():
    from datetime import datetime, timezone
    env = {
        "os": __import__("os"),
        "datetime": __import__("datetime"),
        "logging": __import__("logging"),
        "_COLLECTOR_INTERVAL": 21600,
        "fetch_gamedata365_meta": lambda: {"ok": True, "requests_per_month": 300,
                                           "requests_used": 0, "ends_at": None},
    }
    fn = _extract_function("_configure_collector_interval", env)
    interval = fn()
    assert interval == 21600  # 120 collector calls over a 30-day window.


def test_collector_interval_allows_explicit_verified_override(monkeypatch):
    import os
    monkeypatch.setenv("LUCKY_JET_V9_COLLECTOR_INTERVAL_SECONDS", "30")
    env = {"os": os, "logging": __import__("logging"), "_COLLECTOR_INTERVAL": 21600}
    fn = _extract_function("_configure_collector_interval", env)
    assert fn() == 30


def test_clean_install_does_not_import_legacy_feedback_or_database():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'load_file("feedback_history.pkl"' not in source
    assert 'load_file("pending.pkl"' not in source
    assert '"pending.pkl"' not in source
    assert 'os.getenv("DATABASE_URL"' not in source
    assert 'os.getenv("LUCKY_JET_V9_DATABASE_URL"' in source
    assert '"/data/lucky_jet_v9_fadehost_clean/data_v9"' in source


def test_provider_rounds_are_idempotent_and_use_real_local_timestamp():
    import datetime
    import threading
    import logging

    class Registry:
        def __init__(self):
            self.rows = {}
        def append(self, registry_type, payload):
            key = (registry_type, payload["event_id"])
            if key in self.rows:
                return {**payload, "duplicate": True}
            self.rows[key] = dict(payload)
            return dict(payload)
        def read_all(self, registry_type):
            return [row for (kind, _), row in self.rows.items() if kind == registry_type]

    env = {
        "math": math,
        "hashlib": hashlib,
        "datetime": datetime,
        "logging": logging,
        "safe_float": lambda value, default=None: float(value) if value is not None else default,
        "V9_EVENT_REGISTRY": Registry(),
        "_HIGH_COTE_LOCK": threading.RLock(),
        "high_cote_observations": [],
        "save_file": lambda *args: None,
    }
    _extract_function("_collector_event_id", env)
    _extract_function("_v9_parse_provider_timestamp", env)
    persist = _extract_function("_persist_provider_rounds", env)
    payload = {"round_records": [
        {"multiplier": 33.45, "external_id": "round-1", "provider_timestamp": "2026-12-11T12:00:00Z"},
        {"multiplier": 1.45, "external_id": "round-2", "provider_timestamp": "2026-12-11T12:00:30Z"},
    ]}
    first = persist(payload, "GameData365")
    second = persist(payload, "GameData365")
    assert first["inserted"] == 2
    assert second["inserted"] == 0
    assert second["duplicates"] == 2
    assert env["high_cote_observations"][0]["hour"] == 13  # UTC+1, Africa/Douala


def test_hourly_analytics_never_invents_a_favorable_hour_from_one_day():
    import datetime
    import logging
    base = datetime.datetime(2026, 12, 1, 11, 0, tzinfo=datetime.timezone.utc)
    rows = []
    for i in range(100):
        stamp = (base + datetime.timedelta(seconds=30*i)).isoformat()
        rows.append({"event_id": str(i), "multiplier_normalized": 12.0 if i < 20 else 1.5,
                     "observed_at": stamp})
    env = {
        "math": math,
        "datetime": datetime,
        "logging": logging,
        "safe_float": lambda value, default=None: float(value) if value is not None else default,
        "V9_EVENT_REGISTRY": type("R", (), {"read_all": lambda self, kind: rows})(),
    }
    _extract_function("_v9_parse_provider_timestamp", env)
    _extract_function("_v9_wilson_interval", env)
    analytics = _extract_function("_v9_round_analytics", env)()
    assert analytics["status"] == "ok"
    assert analytics["thresholds"]["10x"]["hits"] == 20
    assert analytics["favorable_windows"] == []
    assert all(hour["status"] == "insufficient_data" for hour in analytics["hours"])


def test_collector_marks_a_missing_history_window():
    import datetime
    import threading
    import logging

    class Registry:
        def __init__(self):
            self.rows = {}
        def append(self, kind, payload):
            key = (kind, payload["event_id"])
            if key in self.rows:
                return {**payload, "duplicate": True}
            self.rows[key] = dict(payload)
            return dict(payload)
        def read_all(self, kind):
            return [row for (row_kind, _), row in self.rows.items() if row_kind == kind]

    registry = Registry()
    start = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=datetime.timezone.utc)
    for i in range(10):
        stamp = (start + datetime.timedelta(seconds=10*i)).isoformat()
        registry.append("round", {"event_id": f"old-{i}", "event_type": "round",
                                   "source": "GameData365", "observed_at": stamp,
                                   "multiplier_normalized": 1.5})
    env = {
        "math": math, "hashlib": hashlib, "datetime": datetime,
        "logging": logging, "np": __import__("numpy"),
        "safe_float": lambda value, default=None: float(value) if value is not None else default,
        "V9_EVENT_REGISTRY": registry, "_HIGH_COTE_LOCK": threading.RLock(),
        "high_cote_observations": [], "save_file": lambda *args: None,
    }
    _extract_function("_collector_event_id", env)
    _extract_function("_v9_parse_provider_timestamp", env)
    persist = _extract_function("_persist_provider_rounds", env)
    later = start + datetime.timedelta(hours=1)
    result = persist({"round_records": [
        {"multiplier": 1.3, "external_id": "new-1", "provider_timestamp": later.isoformat()},
        {"multiplier": 2.1, "external_id": "new-2", "provider_timestamp": (later + datetime.timedelta(seconds=10)).isoformat()},
    ]}, "GameData365")
    assert result["new_gap_markers"] == 1
    gaps = [row for row in registry.read_all("round") if row.get("event_type") == "gap"]
    assert len(gaps) == 1
    assert gaps[0]["estimated_missing"] > 0
