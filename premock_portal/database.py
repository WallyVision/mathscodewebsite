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
    paper_count INTEGER,  -- 2 or 3; empty means the level's usual number
    UNIQUE (name, level)
);

CREATE TABLE IF NOT EXISTS students (
    id           INTEGER PRIMARY KEY,
    candidate_no TEXT,
    matricule    TEXT,
    name         TEXT NOT NULL,
    sex          TEXT,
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

-- Teachers who mark only some papers of a class/subject. A paper with no
-- row here is marked by the assignment's (whole-subject) teacher.
CREATE TABLE IF NOT EXISTS assignment_papers (
    id            INTEGER PRIMARY KEY,
    assignment_id INTEGER NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    paper         TEXT NOT NULL CHECK (paper IN ('p1', 'p2', 'p3')),
    teacher_id    INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    UNIQUE (assignment_id, paper, teacher_id)
);

-- A teacher who marked a paper out of something other than its official
-- maximum (e.g. Paper 2 out of 60 instead of 100). Marks are stored on the
-- official scale; the marks page shows and accepts them on this scale.
CREATE TABLE IF NOT EXISTS assignment_paper_scale (
    assignment_id INTEGER NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    paper         TEXT NOT NULL CHECK (paper IN ('p1', 'p2', 'p3')),
    out_of        REAL NOT NULL CHECK (out_of > 0),
    PRIMARY KEY (assignment_id, paper)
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

# Standard subject lists, loaded with one button on the Subjects page.
# (name, code); maximum marks and weights start at 100 and 1 per paper.
STANDARD_SUBJECTS = {
    "O": [
        ("English Language", "ENG"), ("French", "FRE"), ("Mathematics", "MAT"), ("Additional Mathematics", "AMA"),
        ("Physics", "PHY"), ("Chemistry", "CHE"), ("Biology", "BIO"), ("Human Biology", "HBI"),
        ("Computer Science", "CSC"), ("Geography", "GEO"), ("History", "HIS"), ("Economics", "ECO"),
        ("Literature in English", "LIT"), ("Citizenship", "CIT"),
    ],
    "A": [
        ("Pure Mathematics with Mechanics", "PMM"), ("Pure Mathematics with Statistics", "PMS"),
        ("Further Mathematics", "FMA"), ("Physics", "PHY"), ("Chemistry", "CHE"), ("Biology", "BIO"),
        ("Computer Science", "CSC"), ("Economics", "ECO"), ("Geography", "GEO"), ("History", "HIS"),
    ],
}

# Default paper setup for new subjects: (max, weight) per paper.
# O Level: Paper 1 out of 50 counts 40%, Paper 2 out of 100 counts 60%.
DEFAULT_PAPERS = {
    "O": {"p1": (50, 40), "p2": (100, 60)},
    # A Level: Paper 1 out of 50 counts 40%, Papers 2 and 3 out of 100 count 30% each.
    "A": {"p1": (50, 40), "p2": (100, 30), "p3": (100, 30)},
}

DEFAULT_SETTINGS = {
    # Letterhead, laid out as on the school's own documents:
    # French on the left, logo in the middle, English on the right.
    "republic_fr": "REPUBLIQUE DU CAMEROUN",
    "motto_fr": "Paix-Travail-Patrie",
    "ministry_fr": "MINISTERE DES ENSEIGNEMENTS SECONDAIRES",
    "school_name_fr": "LYCEE BILINGUE DE NYOM II",
    "school_motto_fr": "DISCIPLINE-TRAVAIL-SUCCES",
    "registration_fr": "MATRICULE 5LC1GSFD100673113",
    "address_fr": "BP 5433, NYOM II, YAOUNDE",
    "republic_en": "REPUBLIC OF CAMEROON",
    "motto_en": "Peace-Work-Fatherland",
    "ministry_en": "MINISTRY OF SECONDARY EDUCATION",
    "school_name_en": "G.B.H SCHOOL NYOM II",
    "school_motto_en": "DISCIPLINE-WORK-SUCCES",
    "registration_en": "REGISTER 5LC1GSFD100673113",
    "address_en": "PO Box 5433, NYOM II, YAOUNDE",
    "phone": "",
    "footer_name": "GBHS NYOM II",
    "footer_credit": "Developed at WallyvisionLab",
    "contact_line": "",
    "academic_year": "2026/2027",
    "exam_title_en": "PRE-MOCK EXAMINATION",
    "exam_title_fr": "EXAMEN PRÉ-MOCK",
    "min_subjects_pass": "4",
    "min_subjects_pass_O": "",  # empty: use min_subjects_pass
    "min_subjects_pass_A": "",
    "sig_hod": "HOD / Exam Board",
    "sig_vp": "Vice Principal",
    "sig_principal": "Principal",
}


# Placeholder letterhead values from the first release. A database still
# holding one gets the school's real value on the next start.
OLD_PLACEHOLDERS = {
    "republic_fr": "RÉPUBLIQUE DU CAMEROUN",
    "motto_en": "Peace - Work - Fatherland",
    "motto_fr": "Paix - Travail - Patrie",
    "ministry_fr": "MINISTÈRE DES ENSEIGNEMENTS SECONDAIRES",
    "school_name_en": "YOUR SCHOOL NAME",
    "school_name_fr": "NOM DE VOTRE ÉTABLISSEMENT",
    "address_en": "P.O. Box 000, Town",
    "address_fr": "B.P. 000, Ville",
    "contact_line": "Tel: +237 000 000 000  |  Email: school@example.com",
}


def _sentence(text):
    text = (text or "").strip()
    return text.rstrip(".") + "." if text else ""


def footer_text(values, label):
    """Left part of every exported page's footer, e.g.
    'GBHS NYOM II. Pre-Mock O Level Result Sheet.'"""
    parts = [values.get("footer_name") or values.get("school_name_en"), label]
    return " ".join(_sentence(p) for p in parts if p and p.strip())


def footer_credit(values):
    """Centre part of the footer, e.g. 'Developed at WallyvisionLab.'"""
    return _sentence(values.get("footer_credit"))


def letterhead_lines(values):
    """The letterhead's lines as (french, english, bold) tuples, shared by
    the PDF, Word and Excel exports so all three match."""
    v = values
    phone = v.get("phone") or "-"
    year = v.get("academic_year", "")
    lines = [
        (v.get("republic_fr"), v.get("republic_en"), True),
        (v.get("motto_fr"), v.get("motto_en"), False),
        (v.get("ministry_fr"), v.get("ministry_en"), True),
        (v.get("school_name_fr"), v.get("school_name_en"), True),
        (v.get("school_motto_fr"), v.get("school_motto_en"), False),
        (v.get("registration_fr"), v.get("registration_en"), False),
        (v.get("address_fr"), v.get("address_en"), False),
        (f"Année scolaire: {year} · Tél. {phone}", f"School year: {year} · Tel. {phone}", False),
    ]
    return [(fr or "", en or "", bold) for fr, en, bold in lines if fr or en]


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
        # Columns added after the first release.
        student_cols = {r[1] for r in conn.execute("PRAGMA table_info(students)")}
        if "sex" not in student_cols:
            conn.execute("ALTER TABLE students ADD COLUMN sex TEXT")
        subject_cols = {r[1] for r in conn.execute("PRAGMA table_info(subjects)")}
        if "paper_count" not in subject_cols:
            conn.execute("ALTER TABLE subjects ADD COLUMN paper_count INTEGER")
        # A Level subjects still on the first placeholder papers (all out of
        # 100, equal weights) move to the school's rule. P1 marks already
        # entered keep their value: 60/100 becomes 30/50.
        old_a = [r[0] for r in conn.execute(
            "SELECT id FROM subjects WHERE level = 'A' AND p1_max = 100 AND p1_weight = 1 "
            "AND p2_max = 100 AND p2_weight = 1 AND p3_max = 100 AND p3_weight = 1"
        )]
        for sid in old_a:
            conn.execute("UPDATE marks SET p1 = p1 * 50.0 / 100 WHERE subject_id = ? AND p1 IS NOT NULL", (sid,))
            conn.execute(
                "UPDATE subjects SET p1_max = 50, p1_weight = 40, p2_weight = 30, p3_weight = 30 WHERE id = ?", (sid,)
            )
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        if "level" not in user_cols:
            # For a VP: 'O' or 'A' limits them to that level; empty = both levels.
            conn.execute("ALTER TABLE users ADD COLUMN level TEXT")
        if "must_change" not in user_cols:
            # 1 = the password was handed out on a login sheet; ask for a new one at sign-in.
            conn.execute("ALTER TABLE users ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")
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
        conn.executemany(
            "UPDATE settings SET value = ? WHERE key = ? AND value = ?",
            [(DEFAULT_SETTINGS[k], k, old) for k, old in OLD_PLACEHOLDERS.items()],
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
