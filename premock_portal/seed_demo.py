"""Demo data so the portal can be tried end to end.

Run with:  flask --app app seed-demo
Refuses to run when students already exist, so it never touches real data.
"""
import random

from werkzeug.security import generate_password_hash

from database import get_db

O_SUBJECTS = [
    ("English Language", "ENG"), ("French", "FRE"), ("Mathematics", "MAT"), ("Additional Mathematics", "AMA"),
    ("Physics", "PHY"), ("Chemistry", "CHE"), ("Biology", "BIO"), ("Computer Science", "CSC"),
    ("Geography", "GEO"), ("History", "HIS"), ("Economics", "ECO"), ("Literature in English", "LIT"),
]
A_SUBJECTS = [
    ("Pure Mathematics with Mechanics", "PMM"), ("Pure Mathematics with Statistics", "PMS"),
    ("Further Mathematics", "FMA"), ("Physics", "PHY"), ("Chemistry", "CHE"), ("Biology", "BIO"),
    ("Computer Science", "CSC"), ("Economics", "ECO"), ("Geography", "GEO"), ("History", "HIS"),
]
FIRST = ["Ngozi", "Brenda", "Kevin", "Ayuk", "Fon", "Clarisse", "Divine", "Elvis", "Gladys", "Hans", "Ines", "Joel",
         "Kelly", "Lionel", "Mirabel", "Nadege", "Oscar", "Prisca", "Rodrigue", "Sandrine", "Tabi", "Ulrich", "Vanessa", "Yannick"]
LAST = ["Tabe", "Nkeng", "Fomba", "Mbah", "Achu", "Ndi", "Eyong", "Tanyi", "Ngwa", "Atanga", "Bate", "Che", "Ebai", "Fru", "Musa"]


def seed():
    db = get_db()
    if db.execute("SELECT 1 FROM students LIMIT 1").fetchone():
        return "Students already exist: demo data not added."
    rng = random.Random(2026)
    pw = generate_password_hash("Teacher!2026")
    teachers = []
    for i, name in enumerate(["Mr. Achu Peter", "Mrs. Ebai Grace", "Mr. Fru Daniel", "Ms. Ngwa Linda"], 1):
        cur = db.execute(
            "INSERT OR IGNORE INTO users (username, full_name, password_hash, role) VALUES (?, ?, ?, 'teacher')",
            (f"teacher{i}", name, pw),
        )
        teachers.append(cur.lastrowid or db.execute("SELECT id FROM users WHERE username = ?", (f"teacher{i}",)).fetchone()[0])

    def add_subjects(level, items):
        ids = []
        for order, (name, code) in enumerate(items):
            if level == "A":
                db.execute(
                    "INSERT OR IGNORE INTO subjects (name, code, level, p1_max, p2_max, p3_max, p1_weight, p2_weight, p3_weight, sort_order) "
                    "VALUES (?, ?, 'A', 50, 100, 50, 1, 2, 1, ?)",
                    (name, code, order),
                )
            else:
                db.execute(
                    "INSERT OR IGNORE INTO subjects (name, code, level, p1_max, p2_max, p1_weight, p2_weight, sort_order) "
                    "VALUES (?, ?, 'O', 50, 100, 1, 1, ?)",
                    (name, code, order),
                )
            ids.append(db.execute("SELECT id FROM subjects WHERE name = ? AND level = ?", (name, level)).fetchone()[0])
        return ids

    o_ids = add_subjects("O", O_SUBJECTS)
    a_ids = add_subjects("A", A_SUBJECTS)
    cand = {"O": 10001, "A": 20001}
    summary = []
    for cname, level, subj_ids, size, take in [
        ("Form 5 A", "O", o_ids, 22, (8, 11)), ("Form 5 B", "O", o_ids, 18, (7, 10)),
        ("Upper Sixth Science", "A", a_ids, 16, (3, 5)), ("Upper Sixth Arts", "A", a_ids, 12, (3, 4)),
    ]:
        cid = db.execute("INSERT INTO classes (name, level) VALUES (?, ?)", (cname, level)).lastrowid
        for k, sid in enumerate(subj_ids):
            db.execute(
                "INSERT OR IGNORE INTO assignments (teacher_id, class_id, subject_id) VALUES (?, ?, ?)",
                (teachers[k % len(teachers)], cid, sid),
            )
        maxes = {r[0]: r[1:] for r in db.execute("SELECT id, p1_max, p2_max, p3_max FROM subjects WHERE level = ?", (level,))}
        for _ in range(size):
            name = f"{rng.choice(LAST).upper()} {rng.choice(FIRST)}"
            sid_ = db.execute(
                "INSERT INTO students (candidate_no, matricule, name, class_id) VALUES (?, ?, ?, ?)",
                (f"{cand[level]}", f"MAT{level}{cand[level]:05d}"[-9:], name, cid),
            ).lastrowid
            cand[level] += 1
            ability = rng.uniform(0.3, 0.9)
            for subj in rng.sample(subj_ids, rng.randint(*take)):
                if rng.random() < 0.03:
                    db.execute("INSERT INTO marks (student_id, subject_id, absent) VALUES (?, ?, 1)", (sid_, subj))
                    continue
                vals = []
                for mx in maxes[subj]:
                    if mx is None:
                        vals.append(None)
                    else:
                        vals.append(round(max(0, min(mx, rng.gauss(ability, 0.15) * mx))))
                db.execute(
                    "INSERT INTO marks (student_id, subject_id, p1, p2, p3) VALUES (?, ?, ?, ?, ?)",
                    (sid_, subj, *vals),
                )
        summary.append(f"{cname}: {size} students")
    db.commit()
    return "Demo data added (" + "; ".join(summary) + "). Teacher logins teacher1-teacher4, password Teacher!2026."
