"""SQLite access helpers, schema and default data."""
import sqlite3

from flask import current_app, g
from werkzeug.security import generate_password_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name     TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('teacher', 'vp', 'admin')),
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS classes (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL,
    level TEXT NOT NULL CHECK (level IN ('O', 'A')),
    UNIQUE (name, level)
);

CREATE TABLE IF NOT EXISTS subjects (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    code       TEXT,
    level      TEXT NOT NULL CHECK (level IN ('O', 'A')),
    p1_max     REAL NOT NULL DEFAULT 100,
    p2_max     REAL NOT NULL DEFAULT 100,
    p3_max     REAL,
    p1_weight  REAL NOT NULL DEFAULT 1,
    p2_weight  REAL NOT NULL DEFAULT 1,
    p3_weight  REAL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE (name, level)
);

CREATE TABLE IF NOT EXISTS students (
    id           INTEGER PRIMARY KEY,
    candidate_no TEXT,
    matricule    TEXT,
    name         TEXT NOT NULL,
    class_id     INTEGER NOT NULL REFERENCES classes (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS assignments (
    id         INTEGER PRIMARY KEY,
    teacher_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
    class_id   INTEGER NOT NULL REFERENCES classes (id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects (id) ON DELETE CASCADE,
    locked     INTEGER NOT NULL DEFAULT 0,
    locked_at  TEXT,
    locked_by  INTEGER REFERENCES users (id) ON DELETE SET NULL,
    UNIQUE (class_id, subject_id)
);

-- Raw paper marks: kept for calculation and audit, never printed on the
-- result sheet.
CREATE TABLE IF NOT EXISTS marks (
    id         INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects (id) ON DELETE CASCADE,
    p1         REAL,
    p2         REAL,
    p3         REAL,
    absent     INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER REFERENCES users (id) ON DELETE SET NULL,
    updated_at TEXT,
    UNIQUE (student_id, subject_id)
);

CREATE TABLE IF NOT EXISTS grade_scale (
    id        INTEGER PRIMARY KEY,
    level     TEXT NOT NULL CHECK (level IN ('O', 'A')),
    grade     TEXT NOT NULL,
    min_score REAL NOT NULL,
    is_pass   INTEGER NOT NULL,
    UNIQUE (level, grade)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER,
    action     TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_students_class ON students (class_id);
CREATE INDEX IF NOT EXISTS idx_marks_subject ON marks (subject_id);
"""

# Score is a weighted percentage (0-100). A grade applies from min_score up.
DEFAULT_GRADE_SCALES = {
    "O": [("A", 70, 1), ("B", 60, 1), ("C", 50, 1), ("D", 45, 0), ("E", 40, 0), ("U", 0, 0)],
    "A": [("A", 80, 1), ("B", 70, 1), ("C", 60, 1), ("D", 50, 1), ("E", 40, 1), ("F", 0, 0)],
}

DEFAULT_SETTINGS = {
    "republic_en": "REPUBLIC OF CAMEROON",
    "motto_en": "Peace - Work - Fatherland",
    "ministry_en": "MINISTRY OF SECONDARY EDUCATION",
    "school_name_en": "YOUR SCHOOL NAME",
    "address_en": "P.O. Box 000, Town",
    "republic_fr": "RÉPUBLIQUE DU CAMEROUN",
    "motto_fr": "Paix - Travail - Patrie",
    "ministry_fr": "MINISTÈRE DES ENSEIGNEMENTS SECONDAIRES",
    "school_name_fr": "NOM DE VOTRE ÉTABLISSEMENT",
    "address_fr": "B.P. 000, Ville",
    "contact_line": "Tel: +237 000 000 000  |  Email: school@example.com",
    "academic_year": "2026/2027",
    "exam_title_en": "PRE-MOCK EXAMINATION",
    "exam_title_fr": "EXAMEN PRÉ-MOCK",
    "min_subjects_pass": "4",
    "sig_hod": "HOD / Exam Board",
    "sig_vp": "Vice Principal",
    "sig_principal": "Principal",
}


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE_PATH"], timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def query(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    cur.close()
    return (rows[0] if rows else None) if one else rows


def execute(sql, args=()):
    conn = get_db()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur.lastrowid


def get_settings():
    values = dict(DEFAULT_SETTINGS)
    for row in query("SELECT key, value FROM settings"):
        values[row["key"]] = row["value"]
    return values


def get_setting(key):
    row = query("SELECT value FROM settings WHERE key = ?", (key,), one=True)
    return row["value"] if row else DEFAULT_SETTINGS.get(key)


def set_setting(key, value):
    execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def audit(user_id, action, detail=""):
    execute("INSERT INTO audit_log (user_id, action, detail) VALUES (?, ?, ?)", (user_id, action, detail))


def init_db(app):
    """Create tables and seed defaults. Safe to run on every start and from
    several gunicorn workers at once (all inserts are idempotent)."""
    import os

    os.makedirs(os.path.dirname(app.config["DATABASE_PATH"]) or ".", exist_ok=True)
    conn = sqlite3.connect(app.config["DATABASE_PATH"], timeout=30)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        for level, scale in DEFAULT_GRADE_SCALES.items():
            has_any = conn.execute("SELECT 1 FROM grade_scale WHERE level = ?", (level,)).fetchone()
            if not has_any:
                conn.executemany(
                    "INSERT OR IGNORE INTO grade_scale (level, grade, min_score, is_pass) VALUES (?, ?, ?, ?)",
                    [(level, g_, m, p) for g_, m, p in scale],
                )
        conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", list(DEFAULT_SETTINGS.items())
        )
        if not conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            conn.execute(
                "INSERT OR IGNORE INTO users (username, full_name, password_hash, role) VALUES (?, ?, ?, 'vp')",
                (
                    app.config["INITIAL_VP_USERNAME"],
                    app.config["INITIAL_VP_NAME"],
                    generate_password_hash(app.config["INITIAL_VP_PASSWORD"]),
                ),
            )
        conn.commit()
    finally:
        conn.close()
