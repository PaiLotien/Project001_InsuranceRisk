"""Local structured explanation history, separate from the answer cache."""
import json
import sqlite3
import time
from pathlib import Path
from src.alerts.lifecycle import DEFAULT_DB


class ExplanationArchive:
    def __init__(self, path=None):
        self.path = Path(path or DEFAULT_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE IF NOT EXISTS advisor_explanations (ref TEXT, fingerprint TEXT, created REAL, payload TEXT, PRIMARY KEY(ref,fingerprint))")
        return db

    def save(self, ref, fingerprint, payload):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO advisor_explanations VALUES (?,?,?,?)",
                       (ref, fingerprint, time.time(), json.dumps(payload, ensure_ascii=False, default=str)))

    def list(self, ref):
        with self.connect() as db:
            rows = db.execute("SELECT fingerprint,created,payload FROM advisor_explanations WHERE ref=? ORDER BY created DESC", (ref,)).fetchall()
        return [(key, stamp, json.loads(payload)) for key, stamp, payload in rows]
