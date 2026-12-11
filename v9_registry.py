# -*- coding: utf-8 -*-
"""Append-only audit registries for Lucky Jet V9 Adaptive IA.

The module is deliberately additive: it never rewrites or migrates legacy
pickle memories. PostgreSQL is the durable primary store when DATABASE_URL is
configured; JSONL is retained as a local append-only recovery copy.
"""
from __future__ import annotations
import datetime as _dt
import hashlib as _hashlib
import json as _json
import os as _os
import threading as _threading
import uuid as _uuid
from pathlib import Path as _Path

try:
    import psycopg as _psycopg
except Exception:
    _psycopg = None

class EventRegistry:
    TYPES = {"round", "prediction", "outcome", "model"}
    def __init__(self, data_dir: str, database_url: str = "", on_local_change=None):
        self.root = _Path(data_dir) / "registries"
        self.root.mkdir(parents=True, exist_ok=True)
        self.database_url = str(database_url or "").strip()
        self.on_local_change = on_local_change
        self._lock = _threading.RLock()
        self._schema_ready = False
        self._seen_ids = {}

    @staticmethod
    def _now():
        return _dt.datetime.now(_dt.timezone.utc).isoformat()

    def _connect(self):
        if not self.database_url:
            return None
        if _psycopg is None:
            raise RuntimeError("psycopg absent alors que DATABASE_URL est configuré")
        return _psycopg.connect(self.database_url, connect_timeout=10)

    def _ensure_schema(self):
        if not self.database_url or self._schema_ready:
            return
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS public.lj_event_registry (
                    registry_type TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    payload JSONB NOT NULL,
                    PRIMARY KEY (registry_type, event_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS lj_event_registry_created_idx ON public.lj_event_registry (registry_type, created_at)")
        self._schema_ready = True

    def append(self, registry_type: str, payload: dict) -> dict:
        if registry_type not in self.TYPES:
            raise ValueError("Type de registre inconnu")
        if not isinstance(payload, dict):
            raise TypeError("payload doit être un dictionnaire")
        record = dict(payload)
        record.setdefault("event_id", _uuid.uuid4().hex)
        record.setdefault("recorded_at", self._now())
        # JSON round-trip ensures the same portable representation in both stores.
        encoded = _json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._lock:
            path = self.root / f"{registry_type}.jsonl"
            seen = self._seen_ids.setdefault(registry_type, set())
            if not seen and path.exists():
                with path.open("r", encoding="utf-8") as existing:
                    for line in existing:
                        try:
                            old_record = _json.loads(line)
                            if isinstance(old_record, dict) and old_record.get("event_id"):
                                seen.add(str(old_record["event_id"]))
                        except Exception:
                            continue
            if str(record["event_id"]) in seen:
                return {**record, "duplicate": True}
            with path.open("a", encoding="utf-8") as f:
                f.write(encoded + "\n")
                f.flush()
                _os.fsync(f.fileno())
            seen.add(str(record["event_id"]))
            if self.on_local_change is not None:
                try:
                    self.on_local_change(str(self.root.parent))
                except Exception:
                    # Registry append must remain available if local backup is temporarily down.
                    pass
            if self.database_url:
                self._ensure_schema()
                with self._connect() as conn:
                    conn.execute("""
                        INSERT INTO public.lj_event_registry(registry_type,event_id,created_at,payload)
                        VALUES (%s,%s,%s,%s::jsonb)
                        ON CONFLICT (registry_type,event_id) DO NOTHING
                    """, (registry_type, record["event_id"], record["recorded_at"], encoded))
        return record

    def record_round_batch(self, values, source: str, mode: str, depth: int):
        batch_id = _uuid.uuid4().hex
        observed_at = self._now()
        seq = []
        for value in values or []:
            try:
                x = float(str(value).replace(",", ".").lower().replace("x", "").strip())
                if not (0 < x < float("inf")):
                    continue
            except Exception:
                continue
            seq.append(x)
        fingerprint = _hashlib.sha256(",".join(f"{x:.4f}" for x in seq).encode()).hexdigest()
        records = []
        for index, value in enumerate(seq):
            stable_id = _hashlib.sha256(
                f"{source or 'unknown'}|{fingerprint}|{index}|{value:.4f}".encode()
            ).hexdigest()
            records.append(self.append("round", {
                "event_id": "batch_" + stable_id,
                "batch_id": batch_id, "batch_fingerprint": fingerprint,
                "batch_index": index, "round_external_id": None,
                "multiplier_raw": value, "multiplier_normalized": value,
                "observed_at": observed_at, "source": source or "unknown",
                "acquisition_mode": "automatic" if source in ("GameData365", "Parse.bot") else "user_supplied",
                "mode_requested": mode, "requested_depth": int(depth or 0),
                "verification_status": "source_observed_not_independently_verified",
                "deduplication_status": "no_external_round_id_batch_fingerprint_only",
            }))
        return {"batch_id": batch_id, "count": len(records), "fingerprint": fingerprint}

    def record_prediction(self, prediction: dict):
        return self.append("prediction", prediction)

    def record_outcome(self, outcome: dict):
        return self.append("outcome", outcome)

    def record_model_snapshot(self, models: list):
        return self.append("model", {"registry_version": 1, "models": models})

    def sync_local_to_postgres(self) -> dict:
        """Safely backfill JSONL events missing from PostgreSQL.

        Existing database rows are never overwritten. The operation is
        idempotent and is intended for startup recovery after transient DB
        failures; malformed JSONL lines are skipped and remain on disk.
        """
        if not self.database_url:
            return {"status": "database_disabled", "scanned": 0, "inserted": 0}
        self._ensure_schema()
        scanned = inserted = 0
        pending = []
        for registry_type in sorted(self.TYPES):
            path = self.root / f"{registry_type}.jsonl"
            if not path.exists():
                continue
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = _json.loads(line)
                        if not isinstance(item, dict) or not item.get("event_id"):
                            continue
                        created_at = item.get("recorded_at") or self._now()
                        encoded = _json.dumps(item, ensure_ascii=False, separators=(",", ":"), default=str)
                    except Exception:
                        continue
                    scanned += 1
                    pending.append((registry_type, str(item["event_id"]), created_at, encoded))
        if pending:
            with self._connect() as conn:
                for row in pending:
                    cursor = conn.execute(
                        """INSERT INTO public.lj_event_registry
                           (registry_type,event_id,created_at,payload)
                           VALUES (%s,%s,%s,%s::jsonb)
                           ON CONFLICT (registry_type,event_id) DO NOTHING
                           RETURNING event_id""", row)
                    if cursor.fetchone() is not None:
                        inserted += 1
        return {"status": "ok", "scanned": scanned, "inserted": inserted}

    def read_all(self, registry_type: str):
        """Read registry events without changing either storage backend."""
        if registry_type not in self.TYPES:
            raise ValueError("Type de registre inconnu")
        records = {}
        path = self.root / f"{registry_type}.jsonl"
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = _json.loads(line)
                        if isinstance(item, dict):
                            records[str(item.get("event_id") or _hashlib.sha256(line.encode()).hexdigest())] = item
                    except Exception:
                        continue
        if self.database_url:
            self._ensure_schema()
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT event_id, payload FROM public.lj_event_registry WHERE registry_type=%s",
                    (registry_type,),
                ).fetchall()
            for event_id, payload in rows:
                if isinstance(payload, str):
                    try:
                        payload = _json.loads(payload)
                    except Exception:
                        continue
                if isinstance(payload, dict):
                    records[str(event_id)] = payload
        return list(records.values())
