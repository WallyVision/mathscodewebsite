"""Scoring, grading and result compilation.

A subject score is a weighted percentage of the paper marks:

    score = sum(weight_i * mark_i / max_i) / sum(weight_i) * 100

The grade is the highest grade in the level's scale whose min_score the
score reaches. A grade's place in the hierarchy (A best) follows its
min_score, so "highest" and "lowest" grades are worked out from the scale,
never alphabetically.
"""
import re

from database import get_setting, query

LEVELS = {
    "O": {"code": "O", "name_en": "Ordinary Level", "name_fr": "Niveau Ordinaire", "slug": "o-level", "papers": ("p1", "p2")},
    "A": {"code": "A", "name_en": "Advanced Level", "name_fr": "Niveau Avancé", "slug": "a-level", "papers": ("p1", "p2", "p3")},
}


def papers_for(level):
    """The usual papers of a level (O: P1-P2, A: P1-P3)."""
    return LEVELS[level]["papers"]


def subject_papers(subject):
    """The papers of one subject. O Level: always P1-P2. A Level: its own
    paper_count (2 or 3) when set, otherwise all three."""
    if subject["level"] == "O":
        return papers_for("O")  # O Level always has Paper 1 and Paper 2
    count = subject["paper_count"] if "paper_count" in subject.keys() else None
    if count in (2, 3):
        return ("p1", "p2", "p3")[:count]
    return papers_for(subject["level"])


def pass_threshold(level):
    """Subjects needed to count as passing: per level, else the shared value."""
    value = get_setting(f"min_subjects_pass_{level}") or get_setting("min_subjects_pass") or "4"
    try:
        return int(value)
    except ValueError:
        return 4


def load_scale(level):
    """Grades for a level, best first."""
    rows = query(
        "SELECT grade, min_score, is_pass FROM grade_scale WHERE level = ? ORDER BY min_score DESC, grade",
        (level,),
    )
    return [dict(r) for r in rows]


def grade_for(score, scale):
    for g in scale:
        if score >= g["min_score"] - 1e-9:
            return g
    return scale[-1] if scale else {"grade": "?", "min_score": 0, "is_pass": 0}


def mark_status(mark, papers):
    """'absent', 'empty', 'partial' or 'complete' for one mark row (or None).
    `papers` is the subject's papers, e.g. ("p1", "p2")."""
    if mark is None:
        return "empty"
    if mark["absent"]:
        return "absent"
    values = [mark[p] for p in papers]
    if all(v is None for v in values):
        return "empty"
    if any(v is None for v in values):
        return "partial"
    return "complete"


def subject_score(subject, mark, level=None):
    """Weighted percentage, or None when a paper is missing."""
    total_weight = 0.0
    acc = 0.0
    for p in subject_papers(subject):
        value = mark[p]
        if value is None:
            return None
        maximum = subject[f"{p}_max"] or 0
        weight = subject[f"{p}_weight"]
        weight = 1.0 if weight is None else float(weight)
        if maximum <= 0 or weight <= 0:
            continue
        acc += weight * float(value) / float(maximum)
        total_weight += weight
    if total_weight <= 0:
        return None
    return round(acc / total_weight * 100, 2)


def natural_key(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text or "")]


def compile_results(level, class_id=None):
    """Everything the result sheet and statistics sheet need for one level."""
    scale = load_scale(level)
    order = [g["grade"] for g in scale]
    rank = {g: i for i, g in enumerate(order)}
    passing = {g["grade"] for g in scale if g["is_pass"]}
    threshold = pass_threshold(level)

    class_filter = " AND c.id = ?" if class_id else ""
    args = (level, class_id) if class_id else (level,)

    subjects = [dict(r) for r in query("SELECT * FROM subjects WHERE level = ? ORDER BY sort_order, name", (level,))]
    students = [
        dict(r)
        for r in query(
            "SELECT s.id, s.candidate_no, s.matricule, s.name, s.class_id, c.name AS class_name "
            "FROM students s JOIN classes c ON c.id = s.class_id WHERE c.level = ?" + class_filter,
            args,
        )
    ]
    students.sort(key=lambda s: (natural_key(s["candidate_no"]) if s["candidate_no"] else [chr(0x10FFFF)], natural_key(s["name"])))

    marks = {}
    for m in query(
        "SELECT m.* FROM marks m JOIN students s ON s.id = m.student_id "
        "JOIN classes c ON c.id = s.class_id WHERE c.level = ?" + class_filter,
        args,
    ):
        marks[(m["student_id"], m["subject_id"])] = m

    # Subjects each class takes (its assignments): they get a column even
    # before any mark is entered, and a student with no mark yet is blank.
    taken = {
        (r["class_id"], r["subject_id"])
        for r in query(
            "SELECT a.class_id, a.subject_id FROM assignments a JOIN classes c ON c.id = a.class_id "
            "WHERE c.level = ?" + class_filter,
            args,
        )
    }
    taken_subjects = {sid for _cid, sid in taken}

    subject_by_id = {s["id"]: s for s in subjects}
    stats = {
        s["id"]: {"sat": 0, "passed": 0, "absent": 0, "incomplete": 0, "grades": [], "dist": {g: 0 for g in order}}
        for s in subjects
    }

    for st in students:
        st["grades"] = {}
        st["sat_count"] = 0
        st["passed_count"] = 0
        st["incomplete"] = 0
        st["pending"] = 0
        for subj in subjects:
            mark = marks.get((st["id"], subj["id"]))
            status = mark_status(mark, subject_papers(subj))
            sstat = stats[subj["id"]]
            if status == "empty" and (st["class_id"], subj["id"]) in taken:
                st["grades"][subj["id"]] = ""  # takes the subject, mark not entered yet
                st["pending"] += 1
                sstat["pending"] = sstat.get("pending", 0) + 1
            elif status == "absent":
                st["grades"][subj["id"]] = "ABS"
                sstat["absent"] += 1
            elif status == "partial":
                st["grades"][subj["id"]] = "INC"
                st["incomplete"] += 1
                sstat["incomplete"] += 1
            elif status == "complete":
                score = subject_score(subject_by_id[subj["id"]], mark, level)
                if score is None:
                    continue
                grade = grade_for(score, scale)["grade"]
                st["grades"][subj["id"]] = grade
                st["sat_count"] += 1
                sstat["sat"] += 1
                sstat["grades"].append(grade)
                sstat["dist"][grade] = sstat["dist"].get(grade, 0) + 1
                if grade in passing:
                    st["passed_count"] += 1
                    sstat["passed"] += 1
        st["sat"] = st["sat_count"] > 0
        st["passed_4_plus"] = st["passed_count"] >= threshold

    # Only print columns for subjects someone in this cohort registered for.
    shown = [
        s for s in subjects
        if s["id"] in taken_subjects or stats[s["id"]]["sat"] or stats[s["id"]]["absent"] or stats[s["id"]]["incomplete"]
    ]

    subject_stats = []
    for subj in shown:
        s = stats[subj["id"]]
        graded = sorted(s["grades"], key=lambda g: rank.get(g, len(order)))
        subject_stats.append(
            {
                "subject": subj,
                "sat": s["sat"],
                "passed": s["passed"],
                "failed": s["sat"] - s["passed"],
                "absent": s["absent"],
                "incomplete": s["incomplete"],
                "pending": s.get("pending", 0),
                "pass_rate": round(100.0 * s["passed"] / s["sat"], 1) if s["sat"] else 0.0,
                "highest": graded[0] if graded else "-",
                "lowest": graded[-1] if graded else "-",
                "dist": s["dist"],
            }
        )

    sat_total = sum(1 for st in students if st["sat"])
    passed_plus = sum(1 for st in students if st["sat"] and st["passed_4_plus"])
    total_sat_entries = sum(x["sat"] for x in subject_stats)
    total_pass_entries = sum(x["passed"] for x in subject_stats)

    class_name = None
    if class_id:
        row = query("SELECT name FROM classes WHERE id = ?", (class_id,), one=True)
        class_name = row["name"] if row else None

    return {
        "level": LEVELS[level],
        "class_name": class_name,
        "scale": scale,
        "grade_order": order,
        "passing_grades": passing,
        "threshold": threshold,
        "subjects": shown,
        "students": students,
        # Leave the Candidate No. column off the sheets until numbers exist.
        "show_candidate": any(st["candidate_no"] for st in students),
        "stats": subject_stats,
        "summary": {
            "registered": len(students),
            "threshold": threshold,
            "sat": sat_total,
            "passed_plus": passed_plus,
            "passed_plus_pct": round(100.0 * passed_plus / sat_total, 1) if sat_total else 0.0,
            "failed_plus": sat_total - passed_plus,
            "subject_entries": total_sat_entries,
            "subject_passes": total_pass_entries,
            "overall_pass_rate": round(100.0 * total_pass_entries / total_sat_entries, 1) if total_sat_entries else 0.0,
            "incomplete_entries": sum(x["incomplete"] for x in subject_stats),
            "pending_entries": sum(x["pending"] for x in subject_stats),
        },
    }


def subject_label(subject):
    return subject["code"] or subject["name"]
