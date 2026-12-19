"""SQLite storage. Every table that holds user data carries user_id (user-level isolation)."""
import contextlib
import os
import pathlib
import sqlite3


def data_dir() -> pathlib.Path:
    p = pathlib.Path(os.environ.get("SUBAGENT_DATA_DIR", pathlib.Path(__file__).resolve().parent.parent / "data"))
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def conn():
    c = sqlite3.connect(data_dir() / "app.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  preferences TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS uploaded_files(
  file_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  filename TEXT NOT NULL, file_type TEXT NOT NULL, kind TEXT NOT NULL,
  stored_path TEXT, upload_time TEXT NOT NULL, processing_status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS subscriptions(
  subscription_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  service_name TEXT NOT NULL, category TEXT, plan_name TEXT,
  amount REAL NOT NULL, currency TEXT NOT NULL, billing_cycle TEXT NOT NULL,
  renewal_date TEXT, start_date TEXT, purpose TEXT, notes TEXT,
  status TEXT NOT NULL DEFAULT 'active',          -- active | cancelled (user-entered)
  user_decision TEXT,                              -- keep | remind_later | cancelled | NULL
  remind_until TEXT,
  overlap_status TEXT,                             -- confirmed | dismissed | NULL
  data_source TEXT NOT NULL DEFAULT 'extracted',   -- extracted | user_entered
  provenance TEXT NOT NULL DEFAULT '{}',           -- {"inferred":[...],"user_edited":[...]}
  original_values TEXT, source_file_id INTEGER,
  imported_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage_records(
  usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  subscription_id INTEGER NOT NULL REFERENCES subscriptions(subscription_id) ON DELETE CASCADE,
  period_start TEXT, period_end TEXT, period_days INTEGER,
  metric_name TEXT, metric_value REAL NOT NULL, metric_unit TEXT, source_file TEXT);
CREATE TABLE IF NOT EXISTS analysis_runs(
  analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  created_at TEXT NOT NULL, data_snapshot TEXT NOT NULL, totals TEXT NOT NULL,
  data_quality_status TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recommendations(
  recommendation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  subscription_id INTEGER NOT NULL, type TEXT NOT NULL, priority REAL NOT NULL,
  evidence TEXT NOT NULL, estimated_savings REAL, confidence TEXT NOT NULL,
  generated_at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user_actions(
  action_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  subscription_id INTEGER, recommendation_id INTEGER,
  user_choice TEXT NOT NULL, status TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


def init():
    with conn() as c:
        c.executescript(SCHEMA)
