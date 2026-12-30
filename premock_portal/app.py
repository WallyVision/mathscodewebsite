"""Pre-Mock Results & Statistics Portal (GCE O Level & A Level).

Teachers enter Paper 1/2 (O Level) or Paper 1/2/3 (A Level) marks for the
classes and subjects assigned to them. The Vice Principal / Principal tracks
submission, adjusts grading, and downloads separate O Level and A Level
result sheets and subject statistics as PDF, Word and Excel.
"""
import csv
import hmac
import io
import os
import secrets
from datetime import datetime
from functools import wraps

import click
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from database import (
    audit,
    close_db,
    execute,
    get_db,
    get_settings,
    init_db,
    letterhead_lines,
    footer_text,
    footer_credit,
    query,
    set_setting,
    DEFAULT_SETTINGS,
    STANDARD_SUBJECTS,
    DEFAULT_PAPERS,
)
from grading import (
    LEVELS,
    compile_results,
    grade_for,
    load_scale,
    mark_status,
    papers_for,
    pass_threshold,
    subject_papers,
    subject_label,
    subject_score,
)

app = Flask(__name__)
app.config.from_object(Config)
# Railway serves the app behind its proxy: trust its X-Forwarded-Proto/Host
# so links printed on sheets use the public https address.
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.teardown_appcontext(close_db)
init_db(app)

ROLES = {"teacher": "Teacher", "vp": "Vice Principal / Principal", "admin": "Administrator"}
MANAGER_ROLES = ("vp", "admin")


# --------------------------------------------------------------------------
# Auth, CSRF and helpers
# --------------------------------------------------------------------------
@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("user_id")
    if uid:
        user = query("SELECT * FROM users WHERE id = ? AND active = 1", (uid,), one=True)
        if user is None:
            session.clear()
        else:
            g.user = user
    if (
        g.user is not None
        and g.user["must_change"]
        and request.endpoint not in ("change_password", "logout", "static", "logo", "healthz")
    ):
        flash("Please choose your own password before you continue. "
              "The password on the login sheet stops working once you change it.", "info")
        return redirect(url_for("change_password"))
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("csrf_token", "")
        if not expected or not hmac.compare_digest(sent, expected):
            abort(400, "Your form expired. Go back, reload the page and try again.")


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@app.context_processor
def inject_globals():
    return {
        "csrf_token": csrf_token,
        "current_user": g.get("user"),
        "ROLES": ROLES,
        "LEVELS": LEVELS,
        "is_manager": bool(g.get("user") and g.user["role"] in MANAGER_ROLES),
        "subject_label": subject_label,
        "MY_LEVELS": {k: LEVELS[k] for k in managed_levels()},
        "full_manager": full_manager() if g.get("user") else False,
        "subject_papers": subject_papers,
        "PAPER_NAMES": PAPER_NAMES,
        "footer_text": footer_text,
        "footer_credit": footer_credit,
    }


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


manager_required = role_required(*MANAGER_ROLES)


def managed_levels(user=None):
    """Levels a VP/admin manages: a VP limited to 'O' or 'A' manages only that
    level; an administrator or a VP with no level manages both."""
    user = user if user is not None else g.get("user")
    if user is None or user["role"] not in MANAGER_ROLES:
        return []
    if user["role"] == "vp" and user["level"] in LEVELS:
        return [user["level"]]
    return list(LEVELS)


def full_manager(user=None):
    """True for managers of both levels (they also manage the VP accounts)."""
    return len(managed_levels(user)) == len(LEVELS)


def teacher_levels(user_id):
    """Levels where a teacher marks a whole subject or a paper."""
    return {
        r["level"]
        for r in query(
            "SELECT DISTINCT c.level FROM assignments a JOIN classes c ON c.id = a.class_id "
            "WHERE a.teacher_id = ? OR EXISTS (SELECT 1 FROM assignment_papers ap WHERE ap.assignment_id = a.id AND ap.teacher_id = ?)",
            (user_id, user_id),
        )
    }


def require_level(level):
    if level not in managed_levels():
        abort(403)


PAPER_NAMES = {"p1": "P1", "p2": "P2", "p3": "P3"}


def parse_level(value):
    value = (value or "").upper()
    if value not in LEVELS:
        abort(404)
    return value


def to_float(value, default=None):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def logo_path():
    if os.path.exists(app.config["UPLOADED_LOGO"]):
        return app.config["UPLOADED_LOGO"]
    return app.config["STATIC_LOGO"]


def letterhead():
    data = get_settings()
    data["logo_path"] = logo_path()
    data["lines"] = letterhead_lines(data)
    return data


def paper_markers(assignment_ids):
    """{assignment_id: {paper: [(teacher_id, full_name), ...]}} for the
    teachers who mark only some papers."""
    result = {}
    if not assignment_ids:
        return result
    marks = ",".join("?" * len(assignment_ids))
    for r in query(
        f"SELECT ap.assignment_id, ap.paper, u.id AS teacher_id, u.full_name FROM assignment_papers ap "
        f"JOIN users u ON u.id = ap.teacher_id WHERE ap.assignment_id IN ({marks}) ORDER BY ap.paper, u.full_name",
        list(assignment_ids),
    ):
        result.setdefault(r["assignment_id"], {}).setdefault(r["paper"], []).append((r["teacher_id"], r["full_name"]))
    return result


def editable_papers(asg, papers, markers, user=None):
    """Papers `user` may enter for this class/subject. A paper with its own
    markers belongs to them; any other paper to the whole-subject teacher.
    A VP/admin of the level may enter every paper."""
    user = user if user is not None else g.user
    if asg["level"] in managed_levels(user):
        return list(papers)
    mine = []
    for p in papers:
        owners = [tid for tid, _name in markers.get(p, [])]
        if (owners and user["id"] in owners) or (not owners and asg["teacher_id"] == user["id"]):
            mine.append(p)
    return mine


def marker_label(asg, papers, markers):
    """Who marks what, e.g. 'P1: Mr A · P2, P3: Mrs B'."""
    by_name = {}
    for p in papers:
        names = [n for _tid, n in markers.get(p, [])] or ([asg["teacher_name"]] if asg["teacher_name"] else [])
        key = ", ".join(names) or "—"
        by_name.setdefault(key, []).append(PAPER_NAMES[p])
    if len(by_name) == 1:
        return next(iter(by_name))
    return " · ".join(f"{', '.join(ps)}: {name}" for name, ps in by_name.items())


ASSIGNMENT_SQL = (
    "SELECT a.*, c.name AS class_name, c.level, s.name AS subject_name, s.code AS subject_code, "
    "s.paper_count, s.level AS subject_level, u.full_name AS teacher_name FROM assignments a "
    "JOIN classes c ON c.id = a.class_id JOIN subjects s ON s.id = a.subject_id "
    "LEFT JOIN users u ON u.id = a.teacher_id "
)


def assignment_or_404(assignment_id):
    row = query(ASSIGNMENT_SQL + "WHERE a.id = ?", (assignment_id,), one=True)
    if row is None:
        abort(404)
    if g.user["role"] in MANAGER_ROLES:
        require_level(row["level"])
    elif row["teacher_id"] != g.user["id"] and not query(
        "SELECT 1 FROM assignment_papers WHERE assignment_id = ? AND teacher_id = ?", (assignment_id, g.user["id"]), one=True
    ):
        abort(403)
    return row


def _subject_of(row):
    return {"paper_count": row["paper_count"], "level": row["subject_level"]}


def assignment_progress(where="", args=(), user=None):
    """Assignments with counts of students and of entered marks, per paper too."""
    rows = query(
        ASSIGNMENT_SQL.replace("FROM assignments a", ", (SELECT COUNT(*) FROM students st WHERE st.class_id = a.class_id) AS student_count FROM assignments a")
        + where + " ORDER BY c.level DESC, c.name, s.sort_order, s.name",
        args,
    )
    markers_all = paper_markers([r["id"] for r in rows])
    result = []
    for r in rows:
        item = dict(r)
        papers = subject_papers(_subject_of(r))
        markers = markers_all.get(r["id"], {})
        counts = {"complete": 0, "absent": 0, "partial": 0}
        per_paper = {p: 0 for p in papers}
        for m in query(
            "SELECT m.* FROM marks m JOIN students st ON st.id = m.student_id "
            "WHERE st.class_id = ? AND m.subject_id = ?",
            (r["class_id"], r["subject_id"]),
        ):
            status = mark_status(m, papers)
            if status in counts:
                counts[status] += 1
            for p in papers:
                if m["absent"] or m[p] is not None:
                    per_paper[p] += 1
        item.update(counts)
        item["entered"] = counts["complete"] + counts["absent"]
        item["papers"] = papers
        item["per_paper"] = per_paper
        item["markers_label"] = marker_label(r, papers, markers)
        item["split"] = bool(markers)
        if user is not None:
            item["my_papers"] = editable_papers(r, papers, markers, user)
        result.append(item)
    return result


# --------------------------------------------------------------------------
# Login / logout / account
# --------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = query("SELECT * FROM users WHERE username = ?", (username,), one=True)
        if user and user["active"] and check_password_hash(user["password_hash"], password):
            token = session.get("csrf_token")
            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["csrf_token"] = token or secrets.token_urlsafe(32)
            audit(user["id"], "login")
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("index"))
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("login"))


@app.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current = request.form.get("current", "")
        new = request.form.get("new", "")
        confirm = request.form.get("confirm", "")
        if not check_password_hash(g.user["password_hash"], current):
            flash("Your current password is not correct.", "error")
        elif len(new) < 8:
            flash("The new password must have at least 8 characters.", "error")
        elif new != confirm:
            flash("The two new passwords do not match.", "error")
        elif new == current:
            flash("Choose a password different from your current one.", "error")
        else:
            execute("UPDATE users SET password_hash = ?, must_change = 0 WHERE id = ?", (generate_password_hash(new), g.user["id"]))
            audit(g.user["id"], "change_password")
            flash("Password changed.", "success")
            return redirect(url_for("index"))
    return render_template("change_password.html")


@app.route("/")
@login_required
def index():
    if g.user["role"] in MANAGER_ROLES:
        return redirect(url_for("vp_dashboard"))
    return redirect(url_for("teacher_dashboard"))


# --------------------------------------------------------------------------
# Teacher: dashboard and mark entry
# --------------------------------------------------------------------------
@app.route("/teacher")
@login_required
def teacher_dashboard():
    rows = assignment_progress(
        "WHERE a.teacher_id = ? OR EXISTS (SELECT 1 FROM assignment_papers ap WHERE ap.assignment_id = a.id AND ap.teacher_id = ?)",
        (g.user["id"], g.user["id"]),
        user=g.user,
    )
    return render_template("teacher_dashboard.html", assignments=rows)


def paper_out_of(assignment_id, subject, papers):
    """{paper: what the teacher marked it out of} — the official maximum
    unless a different "marked out of" was set for this class/subject."""
    custom = {r["paper"]: r["out_of"] for r in query(
        "SELECT paper, out_of FROM assignment_paper_scale WHERE assignment_id = ?", (assignment_id,))}
    return {p: custom.get(p, subject[f"{p}_max"]) for p in papers}


def to_teacher_scale(value, official_max, out_of):
    """Stored (official) mark -> the number the teacher typed."""
    if value is None:
        return None
    return round(value * out_of / official_max, 2) if out_of != official_max else value


def _fmt_mark(value):
    return "" if value is None else f"{value:g}"


@app.route("/marks/<int:assignment_id>", methods=["GET", "POST"])
@login_required
def enter_marks(assignment_id):
    asg = assignment_or_404(assignment_id)
    level = asg["level"]
    subject = query("SELECT * FROM subjects WHERE id = ?", (asg["subject_id"],), one=True)
    papers = subject_papers(subject)
    markers = paper_markers([assignment_id]).get(assignment_id, {})
    mine = editable_papers(asg, papers, markers)
    students = query("SELECT * FROM students WHERE class_id = ? ORDER BY candidate_no, name", (asg["class_id"],))

    def load_existing():
        return {
            m["student_id"]: m
            for m in query(
                "SELECT m.* FROM marks m JOIN students s ON s.id = m.student_id WHERE s.class_id = ? AND m.subject_id = ?",
                (asg["class_id"], asg["subject_id"]),
            )
        }

    existing = load_existing()
    is_manager = g.user["role"] in MANAGER_ROLES
    can_edit = bool(mine) and (not asg["locked"] or is_manager)
    scale = load_scale(level)
    out_of = paper_out_of(assignment_id, subject, papers)

    def shown(m, p):
        return _fmt_mark(to_teacher_scale(m[p], subject[f"{p}_max"], out_of[p]) if m else None)

    if request.method == "POST" and request.form.get("action") == "set_out_of":
        p = request.form.get("paper")
        new = to_float((request.form.get("out_of") or "").replace(",", "."))
        if not can_edit or p not in mine:
            abort(403)
        if new is None or new <= 0 or new > 1000:
            flash("“Marked out of” must be a number above 0.", "error")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))
        official, old = subject[f"{p}_max"], out_of[p]
        conn = get_db()
        if new == official:
            conn.execute("DELETE FROM assignment_paper_scale WHERE assignment_id = ? AND paper = ?", (assignment_id, p))
        else:
            conn.execute(
                "INSERT INTO assignment_paper_scale (assignment_id, paper, out_of) VALUES (?, ?, ?) "
                "ON CONFLICT (assignment_id, paper) DO UPDATE SET out_of = excluded.out_of",
                (assignment_id, p, new),
            )
        # Keep the numbers already typed: they are now read as out of `new`.
        changed = conn.execute(
            f"UPDATE marks SET {p} = {p} * ? / ? WHERE subject_id = ? AND {p} IS NOT NULL "
            "AND student_id IN (SELECT id FROM students WHERE class_id = ?)",
            (old, new, asg["subject_id"], asg["class_id"]),
        ).rowcount
        conn.commit()
        audit(g.user["id"], "set_out_of", f"assignment {assignment_id} {p}: {old:g} -> {new:g}")
        msg = f"{PAPER_NAMES[p]} is now marked out of {new:g}; it converts automatically to /{official:g}."
        if new == official:
            msg = f"{PAPER_NAMES[p]} is marked out of {official:g} again (no conversion)."
        if changed:
            msg += f" The {changed} mark(s) already entered keep the numbers you typed, now read as out of {new:g}."
        flash(msg, "success")
        return redirect(url_for("enter_marks", assignment_id=assignment_id))

    values = {}
    errors = {}
    if request.method == "POST":
        action = request.form.get("action", "save")
        if not can_edit:
            flash("This subject is locked. Ask the Vice Principal to unlock it.", "error")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))

        # Each box carries the value it showed when the page opened (orig_*).
        # Only boxes this user changed are written, so two markers working on
        # different papers, or the same paper, never wipe each other's marks.
        changes = {}
        for st in students:
            sid = st["id"]
            m = existing.get(sid)
            values[sid] = {"absent": bool(m and m["absent"]), **{p: shown(m, p) for p in papers}}
            change = {}
            absent = request.form.get(f"abs_{sid}") == "1"
            orig_absent = request.form.get(f"orig_abs_{sid}") == "1"
            values[sid]["absent"] = absent if absent != orig_absent else values[sid]["absent"]
            if absent != orig_absent:
                change["absent"] = absent
            for p in mine:
                raw = request.form.get(f"{p}_{sid}", "").strip()
                orig = request.form.get(f"orig_{p}_{sid}", "").strip()
                if raw == orig:
                    continue
                values[sid][p] = raw
                if raw == "":
                    change[p] = None
                    continue
                num = to_float(raw.replace(",", "."))
                maximum = out_of[p]
                if num is None or num < 0 or num > maximum:
                    errors.setdefault(sid, []).append(f"{PAPER_NAMES[p]} must be a number from 0 to {maximum:g}")
                else:
                    # store on the official scale, e.g. 45 out of 60 -> 75 out of 100
                    change[p] = num * subject[f"{p}_max"] / maximum if maximum != subject[f"{p}_max"] else num
            if change:
                changes[sid] = change

        if errors:
            flash("Nothing was saved. Correct the highlighted rows and save again.", "error")
        else:
            conn = get_db()
            now = datetime.utcnow().isoformat(timespec="seconds")
            current = load_existing()  # someone else may have saved meanwhile
            for sid, change in changes.items():
                m = current.get(sid)
                row = {p: (m[p] if m else None) for p in ("p1", "p2", "p3")}
                row["absent"] = bool(m and m["absent"])
                row.update(change)
                if not row["absent"] and all(row[p] is None for p in papers):
                    conn.execute("DELETE FROM marks WHERE student_id = ? AND subject_id = ?", (sid, asg["subject_id"]))
                    continue
                conn.execute(
                    "INSERT INTO marks (student_id, subject_id, p1, p2, p3, absent, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (student_id, subject_id) DO UPDATE SET "
                    "p1 = excluded.p1, p2 = excluded.p2, p3 = excluded.p3, absent = excluded.absent, "
                    "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                    (sid, asg["subject_id"], row["p1"], row["p2"], row["p3"], 1 if row["absent"] else 0, g.user["id"], now),
                )
            conn.commit()
            audit(g.user["id"], "save_marks", f"assignment {assignment_id} papers {','.join(mine)}: {len(changes)} row(s)")

            if action == "submit":
                after = load_existing()
                missing = {p: 0 for p in papers}
                for m in after.values():
                    if mark_status(m, papers) == "partial":
                        for p in papers:
                            if m[p] is None:
                                missing[p] += 1
                if any(missing.values()):
                    detail = ", ".join(f"{PAPER_NAMES[p]}: {n} missing" for p, n in missing.items() if n)
                    flash(
                        f"Your marks are saved. The subject can be submitted only when every paper is entered "
                        f"for every student ({detail}). Enter 0 for a missed paper, or tick ABS for a student "
                        "absent from the subject.",
                        "error",
                    )
                else:
                    execute(
                        "UPDATE assignments SET locked = 1, locked_at = ?, locked_by = ? WHERE id = ?",
                        (now, g.user["id"], assignment_id),
                    )
                    audit(g.user["id"], "lock", f"assignment {assignment_id}")
                    flash("Marks saved and submitted. The subject is now locked.", "success")
                    return redirect(url_for("index"))
            else:
                flash(f"Marks saved ({len(changes)} student(s) changed).", "success")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))
    else:
        for st in students:
            m = existing.get(st["id"])
            values[st["id"]] = {"absent": bool(m and m["absent"]), **{p: shown(m, p) for p in papers}}

    rows = []
    for st in students:
        m = existing.get(st["id"])
        grade = score = None
        if m is not None and mark_status(m, papers) == "complete":
            score = subject_score(subject, m)
            if score is not None:
                grade = grade_for(score, scale)["grade"]
        orig = {"absent": bool(m and m["absent"]), **{p: shown(m, p) for p in papers}}
        rows.append({"student": st, "values": values[st["id"]], "orig": orig, "errors": errors.get(st["id"], []),
                     "score": score, "grade": grade})

    return render_template(
        "enter_marks.html",
        asg=asg,
        subject=subject,
        papers=papers,
        mine=mine,
        out_of=out_of,
        markers_label=marker_label(asg, papers, markers),
        rows=rows,
        can_edit=can_edit,
        scale=scale,
    )


def _marksheet_data(asg):
    """Everything a teacher's mark sheet needs: all papers, score, grade."""
    subject = query("SELECT * FROM subjects WHERE id = ?", (asg["subject_id"],), one=True)
    papers = subject_papers(subject)
    markers = paper_markers([asg["id"]]).get(asg["id"], {})
    scale = load_scale(asg["level"])
    out_of = paper_out_of(asg["id"], subject, papers)
    marks = {
        m["student_id"]: m
        for m in query(
            "SELECT m.* FROM marks m JOIN students s ON s.id = m.student_id WHERE s.class_id = ? AND m.subject_id = ?",
            (asg["class_id"], asg["subject_id"]),
        )
    }
    rows = []
    for st in query("SELECT * FROM students WHERE class_id = ? ORDER BY candidate_no, name", (asg["class_id"],)):
        m = marks.get(st["id"])
        status = mark_status(m, papers)
        score = subject_score(subject, m) if status == "complete" else None
        rows.append({
            "student": st,
            "marks": {p: ("ABS" if status == "absent" else _fmt_mark(to_teacher_scale(m[p], subject[f"{p}_max"], out_of[p]) if m else None)) for p in papers},
            "score": "" if score is None else f"{score:g}",
            "grade": "ABS" if status == "absent" else (grade_for(score, scale)["grade"] if score is not None else ""),
        })
    return {
        "asg": asg,
        "level": LEVELS[asg["level"]],
        "subject": subject,
        "papers": papers,
        "paper_info": [(PAPER_NAMES[p], f"{subject[p + '_max']:g}", f"{subject[p + '_weight']:g}") for p in papers],
        "out_of": out_of,
        "converted": {p: out_of[p] != subject[f"{p}_max"] for p in papers},
        "markers_label": marker_label(asg, papers, markers),
        "my_papers": editable_papers(asg, papers, markers),
        "teacher": g.user["full_name"],
        "rows": rows,
        "entered": sum(1 for r in rows if r["grade"]),
    }


@app.route("/marks/<int:assignment_id>/marksheet.<fmt>")
@login_required
def download_marksheet(assignment_id, fmt):
    """The teacher's own record of the marks for one class/subject."""
    if fmt not in ("pdf", "xlsx"):
        abort(404)
    asg = assignment_or_404(assignment_id)
    data = _marksheet_data(asg)
    lh = letterhead()
    name = "_".join(
        "".join(ch if ch.isalnum() else "-" for ch in part).strip("-")
        for part in ("MarkSheet", asg["subject_name"], asg["class_name"])
    ) + "." + fmt
    if fmt == "pdf":
        from exports.pdf_exporter import render_pdf

        try:
            content = render_pdf("pdf_marksheet.html", data=data, lh=lh, generated="")
        except OSError:
            app.logger.exception("Mark sheet PDF failed")
            flash("The PDF could not be made. Try the Excel download.", "error")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))
    else:
        from exports.excel_exporter import build_marksheet

        content = build_marksheet(data, lh)
    audit(g.user["id"], "download_marksheet", f"assignment {assignment_id} {fmt}")
    return send_file(io.BytesIO(content), mimetype=MIMETYPES[fmt], as_attachment=True, download_name=name)


@app.route("/admin/backup")
@manager_required
def download_backup():
    """A consistent copy of the whole database, for safekeeping before updates."""
    if not full_manager():
        abort(403)
    import sqlite3
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "premock.db")
        dest = sqlite3.connect(path)
        get_db().backup(dest)
        dest.close()
        with open(path, "rb") as fh:
            content = fh.read()
    audit(g.user["id"], "backup")
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    return send_file(io.BytesIO(content), mimetype="application/octet-stream", as_attachment=True,
                     download_name=f"premock_backup_{stamp}.db")


@app.route("/marks/<int:assignment_id>/lock", methods=["POST"])
@manager_required
def toggle_lock(assignment_id):
    asg = assignment_or_404(assignment_id)
    if asg["locked"]:
        execute("UPDATE assignments SET locked = 0, locked_at = NULL, locked_by = NULL WHERE id = ?", (assignment_id,))
        audit(g.user["id"], "unlock", f"assignment {assignment_id}")
        flash(f"{asg['subject_name']} ({asg['class_name']}) unlocked for editing.", "info")
    else:
        execute(
            "UPDATE assignments SET locked = 1, locked_at = ?, locked_by = ? WHERE id = ?",
            (datetime.utcnow().isoformat(timespec="seconds"), g.user["id"], assignment_id),
        )
        audit(g.user["id"], "lock", f"assignment {assignment_id}")
        flash(f"{asg['subject_name']} ({asg['class_name']}) locked.", "info")
    return redirect(request.form.get("back") or url_for("vp_dashboard"))


# --------------------------------------------------------------------------
# Vice Principal dashboard, previews and exports
# --------------------------------------------------------------------------
@app.route("/vp")
@manager_required
def vp_dashboard():
    levels = managed_levels()
    lv_marks = ",".join("?" * len(levels))
    rows = assignment_progress(f"WHERE c.level IN ({lv_marks})", levels)
    summaries = {lv: compile_results(lv)["summary"] for lv in levels}
    classes = {lv: query("SELECT * FROM classes WHERE level = ? ORDER BY name", (lv,)) for lv in levels}
    unassigned = query(
        "SELECT c.name AS class_name, s.name AS subject_name FROM classes c JOIN subjects s ON s.level = c.level "
        f"WHERE c.level IN ({lv_marks}) AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.class_id = c.id AND a.subject_id = s.id) "
        "ORDER BY c.name, s.name LIMIT 50",
        levels,
    )
    locked = sum(1 for r in rows if r["locked"])
    return render_template(
        "vp_dashboard.html",
        assignments=rows,
        summaries=summaries,
        classes=classes,
        locked=locked,
        unassigned=unassigned,
    )


def _class_arg(level):
    cid = request.args.get("class_id", type=int)
    if cid:
        row = query("SELECT id FROM classes WHERE id = ? AND level = ?", (cid, level), one=True)
        if row is None:
            abort(404)
    return cid


@app.route("/vp/preview/<level>/<kind>")
@manager_required
def preview(level, kind):
    level = parse_level(level)
    require_level(level)
    if kind not in ("results", "statistics"):
        abort(404)
    data = compile_results(level, _class_arg(level))
    return render_template("preview.html", data=data, kind=kind, classes=query("SELECT * FROM classes WHERE level = ? ORDER BY name", (level,)))


def _filename(level, kind, data, fmt):
    year = (get_settings().get("academic_year") or "").replace("/", "-")
    parts = ["PreMock", f"{level}-Level", "Results" if kind == "results" else "Statistics"]
    if data["class_name"]:
        parts.append("".join(ch if ch.isalnum() else "-" for ch in data["class_name"]).strip("-"))
    if year:
        parts.append(year)
    return "_".join(parts) + "." + fmt


MIMETYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _export(level, kind, fmt, pdf_template):
    if fmt not in MIMETYPES:
        abort(404)
    require_level(level)
    data = compile_results(level, _class_arg(level))
    lh = letterhead()
    generated = datetime.now().strftime("%d/%m/%Y %H:%M")
    if fmt == "pdf":
        from exports.pdf_exporter import render_pdf

        try:
            content = render_pdf(pdf_template, data=data, lh=lh, generated=generated)
        except OSError:
            app.logger.exception("PDF export failed")
            flash("The PDF could not be made because the server is missing its PDF libraries. "
                  "Word and Excel still work. See the README section on deploying with the Dockerfile.", "error")
            return redirect(url_for("vp_dashboard"))
    elif fmt == "xlsx":
        from exports import excel_exporter

        builder = excel_exporter.build_results if kind == "results" else excel_exporter.build_statistics
        content = builder(data, lh, generated)
    else:
        from exports import docx_exporter

        builder = docx_exporter.build_results if kind == "results" else docx_exporter.build_statistics
        content = builder(data, lh, generated)
    audit(g.user["id"], "export", f"{level} {kind} {fmt}")
    return send_file(
        io.BytesIO(content),
        mimetype=MIMETYPES[fmt],
        as_attachment=True,
        download_name=_filename(level, kind, data, fmt),
    )


# O Level and A Level deliberately have separate routes and templates.
@app.route("/export/o-level/results.<fmt>")
@manager_required
def export_olevel_results(fmt):
    return _export("O", "results", fmt, "pdf_olevel_results.html")


@app.route("/export/o-level/statistics.<fmt>")
@manager_required
def export_olevel_stats(fmt):
    return _export("O", "statistics", fmt, "pdf_olevel_stats.html")


@app.route("/export/a-level/results.<fmt>")
@manager_required
def export_alevel_results(fmt):
    return _export("A", "results", fmt, "pdf_alevel_results.html")


@app.route("/export/a-level/statistics.<fmt>")
@manager_required
def export_alevel_stats(fmt):
    return _export("A", "statistics", fmt, "pdf_alevel_stats.html")


# --------------------------------------------------------------------------
# Management: users
# --------------------------------------------------------------------------
PASSWORD_LETTERS = "abcdefghjkmnpqrstuvwxyz"  # no i, l, o: easy to read off a phone


def _new_password():
    return "".join(secrets.choice(PASSWORD_LETTERS) for _ in range(4)) + "-" + "".join(secrets.choice("23456789") for _ in range(4))


def _login_sheet(user_ids, layout, with_passwords):
    """PDF of logins: name, username, assigned subjects and, if asked,
    a fresh password for each user (the old one stops working)."""
    from exports.pdf_exporter import render_pdf

    marks = ",".join("?" * len(user_ids))
    users = [dict(u) for u in query(f"SELECT * FROM users WHERE id IN ({marks}) ORDER BY full_name", user_ids)]
    for u in users:
        u["subjects"] = []
        for r in assignment_progress(
            "WHERE a.teacher_id = ? OR EXISTS (SELECT 1 FROM assignment_papers ap WHERE ap.assignment_id = a.id AND ap.teacher_id = ?)",
            (u["id"], u["id"]),
            user=u,
        ):
            label = f"{r['subject_name']} ({r['class_name']})"
            if r["my_papers"] and len(r["my_papers"]) < len(r["papers"]):
                label += " " + ", ".join(PAPER_NAMES[p] for p in r["my_papers"])
            u["subjects"].append(label)
        u["password"] = _new_password() if with_passwords else None
    pdf = render_pdf(
        "pdf_login_sheet.html",
        data={"users": users, "layout": layout, "with_passwords": with_passwords, "site": request.host_url.rstrip("/")},
        lh=letterhead(),
        generated=datetime.now().strftime("%d/%m/%Y %H:%M"),
    )
    # Save the new passwords only once the PDF exists, so nobody is left
    # with a password that was never printed.
    if with_passwords:
        conn = get_db()
        for u in users:
            conn.execute(
                "UPDATE users SET password_hash = ?, must_change = 1 WHERE id = ?",
                (generate_password_hash(u["password"]), u["id"]),
            )
        conn.commit()
        audit(g.user["id"], "login_sheet", f"new passwords for {len(users)} user(s)")
    return pdf


@app.route("/admin/users", methods=["GET", "POST"])
@manager_required
def admin_users():
    if request.method == "POST":
        action = request.form.get("action")
        uid = request.form.get("user_id", type=int)
        if action == "login_sheet":
            ids = [i for i in request.form.getlist("sheet_user", type=int) if i != g.user["id"]]
            if not full_manager():
                allowed = {r["id"] for r in query("SELECT id FROM users WHERE role = 'teacher'")}
                ids = [i for i in ids if i in allowed]
            if not ids:
                flash("Tick at least one user for the login sheet.", "error")
                return redirect(url_for("admin_users"))
            with_passwords = request.form.get("with_passwords") == "1"
            layout = "slips" if request.form.get("layout") == "slips" else "list"
            try:
                pdf = _login_sheet(ids, layout, with_passwords)
            except OSError:
                app.logger.exception("Login sheet PDF failed")
                flash("The PDF could not be made because the server is missing its PDF libraries.", "error")
                return redirect(url_for("admin_users"))
            stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
            return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                             download_name=f"PreMock_Marker_Logins_{stamp}.pdf")
        if action == "add":
            username = request.form.get("username", "").strip()
            full_name = request.form.get("full_name", "").strip()
            role = request.form.get("role", "teacher")
            password = request.form.get("password", "")
            vp_level = request.form.get("vp_level") or None
            if role != "vp" or vp_level not in LEVELS:
                vp_level = None
            if role not in ROLES or not username or not full_name:
                flash("Fill in the username, full name and role.", "error")
            elif role in MANAGER_ROLES and not full_manager():
                flash("Only a Vice Principal for both levels, or an administrator, can add Vice Principal accounts.", "error")
            elif role == "admin" and g.user["role"] != "admin" and query("SELECT 1 FROM users WHERE role = 'admin'", one=True):
                flash("Only an administrator can add another administrator.", "error")
            elif len(password) < 8:
                flash("The password must have at least 8 characters.", "error")
            elif query("SELECT 1 FROM users WHERE username = ?", (username,), one=True):
                flash(f"The username {username} is already taken.", "error")
            else:
                execute(
                    "INSERT INTO users (username, full_name, password_hash, role, level, must_change) VALUES (?, ?, ?, ?, ?, 1)",
                    (username, full_name, generate_password_hash(password), role, vp_level),
                )
                audit(g.user["id"], "add_user", username)
                flash(f"Account {username} created. They will choose their own password at first sign-in.", "success")
        elif uid:
            target = query("SELECT * FROM users WHERE id = ?", (uid,), one=True)
            if target is None:
                abort(404)
            if target["role"] in MANAGER_ROLES and uid != g.user["id"] and not full_manager():
                flash("Only a Vice Principal for both levels, or an administrator, can change another Vice Principal's account.", "error")
                return redirect(url_for("admin_users"))
            other_levels = teacher_levels(uid) - set(managed_levels())
            if action in ("toggle", "delete") and target["role"] == "teacher" and other_levels:
                names = " and ".join(LEVELS[lv]["name_en"] for lv in sorted(other_levels))
                flash(f"{target['full_name']} also marks {names}, so only a Vice Principal for both levels can "
                      f"{'deactivate' if action == 'toggle' else 'delete'} this account. "
                      "To stop them marking your level, remove their assignments instead.", "error")
                return redirect(url_for("admin_users"))
            if action == "set_level":
                lv = request.form.get("vp_level") or None
                if target["role"] != "vp" or (lv and lv not in LEVELS) or uid == g.user["id"]:
                    abort(400)
                execute("UPDATE users SET level = ? WHERE id = ?", (lv, uid))
                audit(g.user["id"], "set_vp_level", f"{target['username']}: {lv or 'both'}")
                flash(f"{target['full_name']} now manages {LEVELS[lv]['name_en'] if lv else 'both levels'}.", "success")
            elif action == "reset":
                password = request.form.get("password", "")
                if len(password) < 8:
                    flash("The new password must have at least 8 characters.", "error")
                else:
                    execute("UPDATE users SET password_hash = ?, must_change = ? WHERE id = ?",
                            (generate_password_hash(password), 0 if uid == g.user["id"] else 1, uid))
                    audit(g.user["id"], "reset_password", target["username"])
                    flash(f"Password reset for {target['username']}.", "success")
            elif action == "toggle":
                if uid == g.user["id"]:
                    flash("You cannot deactivate your own account.", "error")
                else:
                    execute("UPDATE users SET active = 1 - active WHERE id = ?", (uid,))
                    flash(f"{target['username']} {'deactivated' if target['active'] else 'reactivated'}.", "info")
            elif action == "delete":
                if uid == g.user["id"]:
                    flash("You cannot delete your own account.", "error")
                else:
                    execute("DELETE FROM users WHERE id = ?", (uid,))
                    audit(g.user["id"], "delete_user", target["username"])
                    flash(f"{target['username']} deleted. Their subjects are now unassigned.", "info")
        return redirect(url_for("admin_users"))
    users = [dict(u) for u in query("SELECT * FROM users ORDER BY role DESC, full_name")]
    for u in users:
        u["levels"] = sorted(teacher_levels(u["id"]), reverse=True) if u["role"] == "teacher" else []
    return render_template("admin_users.html", users=users, can_manage_vps=full_manager())


# --------------------------------------------------------------------------
# Management: classes and students
# --------------------------------------------------------------------------
@app.route("/admin/classes", methods=["GET", "POST"])
@manager_required
def admin_classes():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            name = request.form.get("name", "").strip()
            level = request.form.get("level", "")
            if not name or level not in LEVELS:
                flash("Give the class a name and a level.", "error")
            elif level not in managed_levels():
                abort(403)
            elif query("SELECT 1 FROM classes WHERE name = ? AND level = ?", (name, level), one=True):
                flash("That class already exists.", "error")
            else:
                cid = execute("INSERT INTO classes (name, level) VALUES (?, ?)", (name, level))
                msg = f"Class {name} added."
                if request.form.get("all_subjects") == "1":
                    n = _give_subjects_to_classes(level, class_ids=[cid])
                    msg += f" It takes all {n} {level} Level subjects; choose their teachers on the Assignments page."
                flash(msg, "success")
        elif action == "delete":
            cid = request.form.get("class_id", type=int)
            klass = query("SELECT * FROM classes WHERE id = ?", (cid,), one=True)
            if klass is None:
                abort(404)
            require_level(klass["level"])
            execute("DELETE FROM classes WHERE id = ?", (cid,))
            audit(g.user["id"], "delete_class", str(cid))
            flash("Class deleted, with its students and their marks.", "info")
        return redirect(url_for("admin_classes"))
    levels = managed_levels()
    classes = query(
        "SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id = c.id) AS student_count "
        f"FROM classes c WHERE c.level IN ({','.join('?' * len(levels))}) ORDER BY c.level DESC, c.name",
        levels,
    )
    return render_template("admin_classes.html", classes=classes)


@app.route("/admin/classes/<int:class_id>/students", methods=["GET", "POST"])
@manager_required
def admin_students(class_id):
    klass = query("SELECT * FROM classes WHERE id = ?", (class_id,), one=True)
    if klass is None:
        abort(404)
    require_level(klass["level"])
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            name = request.form.get("name", "").strip()
            if not name:
                flash("The student's name is required.", "error")
            else:
                execute(
                    "INSERT INTO students (candidate_no, matricule, name, sex, class_id) VALUES (?, ?, ?, ?, ?)",
                    (request.form.get("candidate_no", "").strip() or None, request.form.get("matricule", "").strip() or None,
                     name, _sex(request.form.get("sex")), class_id),
                )
                flash(f"{name} added.", "success")
        elif action == "move":
            sid = request.form.get("student_id", type=int)
            target = query("SELECT * FROM classes WHERE id = ? AND level = ?", (request.form.get("to_class", type=int), klass["level"]), one=True)
            student = query("SELECT * FROM students WHERE id = ? AND class_id = ?", (sid, class_id), one=True)
            if target and student:
                execute("UPDATE students SET class_id = ? WHERE id = ?", (target["id"], sid))
                audit(g.user["id"], "move_student", f"{student['name']}: {klass['name']} -> {target['name']}")
                flash(f"{student['name']} moved to {target['name']}. Their marks are kept.", "success")
        elif action == "update":
            sid = request.form.get("student_id", type=int)
            name = request.form.get("name", "").strip()
            if name:
                execute(
                    "UPDATE students SET candidate_no = ?, matricule = ?, name = ?, sex = ? WHERE id = ? AND class_id = ?",
                    (request.form.get("candidate_no", "").strip() or None, request.form.get("matricule", "").strip() or None,
                     name, _sex(request.form.get("sex")), sid, class_id),
                )
                flash("Student updated.", "success")
        elif action == "delete":
            sid = request.form.get("student_id", type=int)
            execute("DELETE FROM students WHERE id = ? AND class_id = ?", (sid, class_id))
            flash("Student removed, with their marks.", "info")
        elif action == "import":
            upload = request.files.get("csv_file")
            try:
                if upload and upload.filename:
                    rows = _read_table(upload.read())
                else:
                    rows = _read_table(request.form.get("csv_text", ""))
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("admin_students", class_id=class_id))
            added, skipped, conflicts = _import_students(rows, class_id)
            if conflicts:
                shown = "; ".join(conflicts[:5]) + (f"; and {len(conflicts) - 5} more" if len(conflicts) > 5 else "")
                flash(f"{len(conflicts)} student(s) not imported because they are already in another class: {shown}. "
                      "A student can only be in one class. If one belongs here, move them from that class's Students page.", "error")
            if skipped:
                flash(f"{skipped} line(s) skipped: the student is already in this class.", "info")
            audit(g.user["id"], "import_students", f"class {class_id}: {added}")
            flash(f"{added} student(s) imported.", "success" if added else "error")
        return redirect(url_for("admin_students", class_id=class_id))
    students = query("SELECT * FROM students WHERE class_id = ? ORDER BY candidate_no, name", (class_id,))
    other_classes = query("SELECT * FROM classes WHERE level = ? AND id != ? ORDER BY name", (klass["level"], class_id))
    return render_template("admin_students.html", klass=klass, students=students, other_classes=other_classes)


def _sex(value):
    value = (value or "").strip().upper()[:1]
    return value if value in ("M", "F") else None


HEADER_ALIASES = {
    "candidate_no": ("candidate no", "candidate no.", "candidate number", "candidate", "n° candidat", "no candidat"),
    "matricule": ("matricule", "matricule / id", "unique id", "id", "student id", "register"),
    "name": ("name", "full name", "student name", "nom", "nom et prénom", "noms et prénoms"),
    "sex": ("sex", "sexe", "gender"),
}


def _cell_text(value):
    """Spreadsheet cell to text: 232734803.0 -> '232734803'."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _read_table(data):
    """Rows from an uploaded or pasted class list. Accepts CSV with commas,
    semicolons (French Excel) or tabs, in UTF-8, UTF-16 ("Unicode text") or
    Windows-1252, and Excel .xlsx workbooks (first sheet)."""
    if isinstance(data, bytes):
        if data[:2] == b"PK":  # .xlsx is a zip file
            from openpyxl import load_workbook

            try:
                wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            except Exception as exc:  # noqa: BLE001 - any unreadable workbook
                raise ValueError("That Excel file could not be read. Save it again as .xlsx or CSV and retry.") from exc
            rows = [[_cell_text(v) for v in row] for row in wb.worksheets[0].iter_rows(values_only=True)]
            return [r for r in rows if any(r)]
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252", errors="replace")
    else:
        text = data
    if data and isinstance(data, bytes) and b"\x00" in data[:2000] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise ValueError("That file is not a CSV or Excel file. Upload the .csv list, or an .xlsx workbook.")
    text = text.replace("\x00", "")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    first = lines[0]
    delimiter = max(",;\t", key=first.count)
    if first.count(delimiter) == 0:
        delimiter = ","
    rows = [[c.strip() for c in r] for r in csv.reader(lines, delimiter=delimiter)]
    return [r for r in rows if any(r)]


def _import_students(rows, class_id):
    """Add students from table rows. With a header row, columns are found by
    name (e.g. "Unique ID, Full name, Sex"); without one they are read as
    Candidate No, Matricule, Name[, Sex]. A student whose matricule (or, with
    no matricule, name) is already in the class is skipped, so the same file
    can be imported twice safely."""
    if not rows:
        return 0, 0
    cols = None
    first = [c.lower() for c in rows[0]]
    found = {key: first.index(alias) for key, aliases in HEADER_ALIASES.items() for alias in aliases if alias in first}
    if "name" in found:
        cols, rows = found, rows[1:]
    conn = get_db()
    # Unique IDs already used in another class at the same level: one
    # student must not appear twice on the level's result sheet.
    elsewhere = {
        r["matricule"]: r["class_name"]
        for r in conn.execute(
            "SELECT s.matricule, c.name AS class_name FROM students s JOIN classes c ON c.id = s.class_id "
            "WHERE c.level = (SELECT level FROM classes WHERE id = ?) AND s.class_id != ? AND s.matricule IS NOT NULL",
            (class_id, class_id),
        )
    }
    conflicts = []
    existing = conn.execute("SELECT matricule, name FROM students WHERE class_id = ?", (class_id,)).fetchall()
    known_ids = {r["matricule"] for r in existing if r["matricule"]}
    known_names = {r["name"].upper() for r in existing}
    added = skipped = 0
    for cells in rows:
        if cols:
            get = lambda key: cells[cols[key]] if key in cols and cols[key] < len(cells) else ""  # noqa: E731
            cand, mat, name, sex = get("candidate_no"), get("matricule"), get("name"), get("sex")
        elif len(cells) == 1:
            cand, mat, name, sex = "", "", cells[0], ""
        elif len(cells) == 2:
            cand, mat, name, sex = cells[0], "", cells[1], ""
        else:
            cand, mat, name = cells[0], cells[1], cells[2]
            sex = cells[3] if len(cells) > 3 else ""
        if not name:
            continue
        if (mat and mat in known_ids) or (not mat and name.upper() in known_names):
            skipped += 1
            continue
        if mat and mat in elsewhere:
            conflicts.append(f"{name} ({mat}) is already in {elsewhere[mat]}")
            continue
        conn.execute(
            "INSERT INTO students (candidate_no, matricule, name, sex, class_id) VALUES (?, ?, ?, ?, ?)",
            (cand or None, mat or None, name, _sex(sex), class_id),
        )
        known_ids.add(mat)
        known_names.add(name.upper())
        added += 1
    conn.commit()
    return added, skipped, conflicts


# --------------------------------------------------------------------------
# Management: subjects
# --------------------------------------------------------------------------
def _give_subjects_to_classes(level, class_ids=None, subject_ids=None):
    """Create (teacher-less) assignments so the classes take the subjects.
    Existing assignments are kept. Returns the number of subjects involved."""
    conn = get_db()
    if class_ids is None:
        class_ids = [r["id"] for r in conn.execute("SELECT id FROM classes WHERE level = ?", (level,))]
    if subject_ids is None:
        subject_ids = [r["id"] for r in conn.execute("SELECT id FROM subjects WHERE level = ?", (level,))]
    for cid in class_ids:
        for sid in subject_ids:
            conn.execute("INSERT OR IGNORE INTO assignments (class_id, subject_id) VALUES (?, ?)", (cid, sid))
    conn.commit()
    return len(subject_ids)


def _subject_form(level):
    vals = {"name": request.form.get("name", "").strip(), "code": request.form.get("code", "").strip() or None}
    vals["sort_order"] = int(to_float(request.form.get("sort_order"), 0))
    count = int(to_float(request.form.get("paper_count"), len(papers_for(level))))
    vals["paper_count"] = count if level == "A" and count in (2, 3) else len(papers_for(level))
    for p in ("p1", "p2", "p3"):
        dmax, dweight = DEFAULT_PAPERS[level].get(p, (100, 1))
        vals[f"{p}_max"] = to_float(request.form.get(f"{p}_max"), dmax)
        vals[f"{p}_weight"] = to_float(request.form.get(f"{p}_weight"), dweight)
        if vals[f"{p}_max"] <= 0 or vals[f"{p}_weight"] < 0:
            return None, "Maximum marks must be above 0 and weights cannot be negative."
    if not vals["name"]:
        return None, "The subject name is required."
    if not any(vals[f"{p}_weight"] > 0 for p in ("p1", "p2", "p3")[: vals["paper_count"]]):
        return None, "At least one paper needs a weight above 0."
    return vals, None


@app.route("/admin/subjects", methods=["GET", "POST"])
@manager_required
def admin_subjects():
    if request.method == "POST":
        action = request.form.get("action")
        if action in ("add", "update"):
            level = request.form.get("level", "")
            if action == "update":
                sid = request.form.get("subject_id", type=int)
                existing = query("SELECT * FROM subjects WHERE id = ?", (sid,), one=True)
                if existing is None:
                    abort(404)
                level = existing["level"]
            if level not in LEVELS:
                flash("Choose a level.", "error")
                return redirect(url_for("admin_subjects"))
            require_level(level)
            vals, err = _subject_form(level)
            if err:
                flash(err, "error")
            elif action == "add":
                if query("SELECT 1 FROM subjects WHERE name = ? AND level = ?", (vals["name"], level), one=True):
                    flash("That subject already exists at this level.", "error")
                else:
                    new_id = execute(
                        "INSERT INTO subjects (name, code, level, p1_max, p2_max, p3_max, p1_weight, p2_weight, p3_weight, sort_order, paper_count) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (vals["name"], vals["code"], level, vals["p1_max"], vals["p2_max"], vals["p3_max"],
                         vals["p1_weight"], vals["p2_weight"], vals["p3_weight"], vals["sort_order"], vals["paper_count"]),
                    )
                    msg = f"{vals['name']} added."
                    if request.form.get("all_classes") == "1":
                        _give_subjects_to_classes(level, subject_ids=[new_id])
                        msg += f" Every {level} Level class now takes it."
                    flash(msg, "success")
            else:
                execute(
                    "UPDATE subjects SET name = ?, code = ?, p1_max = ?, p2_max = ?, p3_max = ?, p1_weight = ?, "
                    "p2_weight = ?, p3_weight = ?, sort_order = ?, paper_count = ? WHERE id = ?",
                    (vals["name"], vals["code"], vals["p1_max"], vals["p2_max"], vals["p3_max"],
                     vals["p1_weight"], vals["p2_weight"], vals["p3_weight"], vals["sort_order"], vals["paper_count"], sid),
                )
                audit(g.user["id"], "update_subject", vals["name"])
                flash(f"{vals['name']} updated.", "success")
        elif action == "standard":
            level = request.form.get("level", "")
            if level not in LEVELS:
                abort(400)
            require_level(level)
            conn = get_db()
            start = conn.execute("SELECT COALESCE(MAX(sort_order) + 1, 0) FROM subjects WHERE level = ?", (level,)).fetchone()[0]
            added = 0
            for i, (name, code) in enumerate(STANDARD_SUBJECTS[level]):
                papers = DEFAULT_PAPERS[level]
                p3 = papers.get("p3", (None, None))
                cur = conn.execute(
                    "INSERT OR IGNORE INTO subjects (name, code, level, p1_max, p1_weight, p2_max, p2_weight, p3_max, p3_weight, sort_order) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (name, code, level, *papers["p1"], *papers["p2"], *p3, start + i),
                )
                added += cur.rowcount
            conn.commit()
            audit(g.user["id"], "standard_subjects", level)
            flash(f"{added} {level} Level subject(s) added. Check each paper's maximum mark and weight below.", "success")
        elif action == "papers_all":
            level = request.form.get("level", "")
            if level not in LEVELS:
                abort(400)
            require_level(level)
            vals = {}
            for p in papers_for(level):
                mx, w = to_float(request.form.get(f"{p}_max")), to_float(request.form.get(f"{p}_weight"))
                if mx is None or mx <= 0 or w is None or w < 0:
                    flash("Maximum marks must be above 0 and weights cannot be negative.", "error")
                    return redirect(url_for("admin_subjects"))
                vals[p] = (mx, w)
            sets = ", ".join(f"{p}_max = ?, {p}_weight = ?" for p in vals)
            n = get_db().execute(
                f"UPDATE subjects SET {sets} WHERE level = ?", [x for pair in vals.values() for x in pair] + [level]
            ).rowcount
            get_db().commit()
            audit(g.user["id"], "papers_all", f"{level}: {vals}")
            flash(f"Paper settings applied to all {n} {level} Level subjects.", "success")
        elif action == "all_classes":
            level = request.form.get("level", "")
            if level not in LEVELS:
                abort(400)
            require_level(level)
            n = _give_subjects_to_classes(level)
            flash(f"Every {level} Level class now takes all {n} {level} Level subjects. Choose teachers on the Assignments page.", "success")
        elif action == "delete":
            sid = request.form.get("subject_id", type=int)
            subj = query("SELECT * FROM subjects WHERE id = ?", (sid,), one=True)
            if subj is None:
                abort(404)
            require_level(subj["level"])
            execute("DELETE FROM subjects WHERE id = ?", (sid,))
            audit(g.user["id"], "delete_subject", str(sid))
            flash("Subject deleted, with its marks.", "info")
        return redirect(url_for("admin_subjects"))
    subjects = {lv: query("SELECT * FROM subjects WHERE level = ? ORDER BY sort_order, name", (lv,)) for lv in managed_levels()}
    return render_template("admin_subjects.html", subjects=subjects, defaults=DEFAULT_PAPERS)


# --------------------------------------------------------------------------
# Management: assignments
# --------------------------------------------------------------------------
def _assignment_in_scope(assignment_id):
    asg = query(ASSIGNMENT_SQL + "WHERE a.id = ?", (assignment_id,), one=True)
    if asg is None:
        abort(404)
    require_level(asg["level"])
    return asg


@app.route("/admin/assignments", methods=["GET", "POST"])
@manager_required
def admin_assignments():
    levels = managed_levels()
    lv_marks = ",".join("?" * len(levels))
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            teacher_id = request.form.get("teacher_id", type=int)
            class_id = request.form.get("class_id", type=int)
            subject_ids = request.form.getlist("subject_id", type=int)
            chosen = [p for p in request.form.getlist("paper") if p in ("p1", "p2", "p3")]
            klass = query("SELECT * FROM classes WHERE id = ?", (class_id,), one=True)
            if not klass or not subject_ids:
                flash("Choose a class and at least one subject.", "error")
                return redirect(url_for("admin_assignments"))
            require_level(klass["level"])
            if chosen and not teacher_id:
                flash("Choose the teacher who marks those papers.", "error")
                return redirect(url_for("admin_assignments"))
            conn = get_db()
            added = skipped = 0
            notes = []
            for sid in subject_ids:
                subj = query("SELECT * FROM subjects WHERE id = ?", (sid,), one=True)
                if not subj or subj["level"] != klass["level"]:
                    skipped += 1
                    continue
                papers = subject_papers(subj)
                some = [p for p in chosen if p in papers]
                whole = not chosen or set(some) == set(papers)
                conn.execute("INSERT OR IGNORE INTO assignments (class_id, subject_id) VALUES (?, ?)", (class_id, sid))
                asg = conn.execute("SELECT * FROM assignments WHERE class_id = ? AND subject_id = ?", (class_id, sid)).fetchone()
                if whole:
                    if asg["teacher_id"] in (None, teacher_id):
                        conn.execute("UPDATE assignments SET teacher_id = ? WHERE id = ?", (teacher_id or None, asg["id"]))
                        added += 1
                    else:
                        skipped += 1
                        notes.append(f"{subj['name']} already has a whole-subject teacher")
                else:
                    if not some:
                        skipped += 1
                        notes.append(f"{subj['name']} has only {len(papers)} papers")
                        continue
                    for p in some:
                        conn.execute(
                            "INSERT OR IGNORE INTO assignment_papers (assignment_id, paper, teacher_id) VALUES (?, ?, ?)",
                            (asg["id"], p, teacher_id),
                        )
                    added += 1
            conn.commit()
            msg = f"{added} assignment(s) saved."
            if skipped:
                msg += f" {skipped} skipped" + (f": {'; '.join(notes)}." if notes else " (a different level).")
            flash(msg, "success" if added else "error")
        elif action == "reassign":
            asg = _assignment_in_scope(request.form.get("assignment_id", type=int))
            execute("UPDATE assignments SET teacher_id = ? WHERE id = ?", (request.form.get("teacher_id", type=int) or None, asg["id"]))
            flash("Teacher changed.", "success")
        elif action == "remove_marker":
            row = query("SELECT * FROM assignment_papers WHERE id = ?", (request.form.get("marker_id", type=int),), one=True)
            if row is None:
                abort(404)
            _assignment_in_scope(row["assignment_id"])
            execute("DELETE FROM assignment_papers WHERE id = ?", (row["id"],))
            flash("Paper marker removed. Marks already entered are kept.", "info")
        elif action == "delete":
            asg = _assignment_in_scope(request.form.get("assignment_id", type=int))
            execute("DELETE FROM assignments WHERE id = ?", (asg["id"],))
            flash("Assignment removed. Marks already entered are kept.", "info")
        return redirect(url_for("admin_assignments"))
    rows = assignment_progress(f"WHERE c.level IN ({lv_marks})", levels)
    marker_rows = {}
    if rows:
        ids = [r["id"] for r in rows]
        for m in query(
            f"SELECT ap.id, ap.assignment_id, ap.paper, u.full_name FROM assignment_papers ap JOIN users u ON u.id = ap.teacher_id "
            f"WHERE ap.assignment_id IN ({','.join('?' * len(ids))}) ORDER BY ap.paper, u.full_name",
            ids,
        ):
            marker_rows.setdefault(m["assignment_id"], []).append(m)
    return render_template(
        "admin_assignments.html",
        assignments=rows,
        marker_rows=marker_rows,
        teachers=query("SELECT * FROM users WHERE active = 1 AND role = 'teacher' ORDER BY full_name"),
        classes=query(f"SELECT * FROM classes WHERE level IN ({lv_marks}) ORDER BY level DESC, name", levels),
        subjects=query(f"SELECT * FROM subjects WHERE level IN ({lv_marks}) ORDER BY level DESC, sort_order, name", levels),
    )


# --------------------------------------------------------------------------
# Management: grading scale and school settings
# --------------------------------------------------------------------------
@app.route("/admin/grading", methods=["GET", "POST"])
@manager_required
def admin_grading():
    if request.method == "POST":
        level = request.form.get("level", "")
        if level == "general":
            for lv in managed_levels():
                n = to_float(request.form.get(f"min_subjects_pass_{lv}"))
                if n is None or n < 1 or n != int(n):
                    flash("The number of subjects must be a whole number of 1 or more.", "error")
                    return redirect(url_for("admin_grading"))
                set_setting(f"min_subjects_pass_{lv}", str(int(n)))
            flash("Pass rule saved.", "success")
            return redirect(url_for("admin_grading"))
        if level not in LEVELS:
            abort(400)
        require_level(level)
        grades = request.form.getlist("grade")
        mins = request.form.getlist("min_score")
        passes = set(request.form.getlist("is_pass"))
        rows = []
        for i, (gr, mn) in enumerate(zip(grades, mins)):
            gr = gr.strip().upper()
            if not gr:
                continue
            mval = to_float(mn)
            if mval is None or not 0 <= mval <= 100:
                flash(f"Minimum score for {gr} must be from 0 to 100.", "error")
                return redirect(url_for("admin_grading"))
            rows.append((gr, mval, 1 if str(i) in passes else 0))
        names = [r[0] for r in rows]
        if not rows or len(set(names)) != len(names):
            flash("Each grade needs a unique letter.", "error")
        elif not any(r[1] == 0 for r in rows):
            flash("One grade must start at 0 so that every score gets a grade.", "error")
        elif len({r[1] for r in rows}) != len(rows):
            flash("Two grades cannot have the same minimum score.", "error")
        else:
            conn = get_db()
            conn.execute("DELETE FROM grade_scale WHERE level = ?", (level,))
            conn.executemany(
                "INSERT INTO grade_scale (level, grade, min_score, is_pass) VALUES (?, ?, ?, ?)",
                [(level, *r) for r in rows],
            )
            conn.commit()
            audit(g.user["id"], "update_grading", f"{level}: {rows}")
            flash(f"{LEVELS[level]['name_en']} grading scale saved.", "success")
        return redirect(url_for("admin_grading"))
    return render_template(
        "admin_grading.html",
        scales={lv: load_scale(lv) for lv in managed_levels()},
        min_subjects={lv: pass_threshold(lv) for lv in managed_levels()},
    )


SETTING_FIELDS = [
    ("republic_fr", "Republic (French, left)"), ("republic_en", "Republic (English, right)"),
    ("motto_fr", "National motto (French)"), ("motto_en", "National motto (English)"),
    ("ministry_fr", "Ministry (French)"), ("ministry_en", "Ministry (English)"),
    ("school_name_fr", "School name (French)"), ("school_name_en", "School name (English)"),
    ("school_motto_fr", "School motto (French)"), ("school_motto_en", "School motto (English)"),
    ("registration_fr", "Registration line (French)"), ("registration_en", "Registration line (English)"),
    ("address_fr", "Address (French)"), ("address_en", "Address (English)"),
    ("academic_year", "Academic year"), ("phone", "Telephone (shown as \"-\" when empty)"),
    ("footer_name", "Short school name (page footer)"), ("footer_credit", "Footer credit line"),
    ("contact_line", "Extra line under the letterhead (optional)"), ("exam_title_en", "Exam title (English)"),
    ("exam_title_fr", "Exam title (French)"), ("sig_hod", "Signature 1 label"),
    ("sig_vp", "Signature 2 label"), ("sig_principal", "Signature 3 label"),
]


@app.route("/admin/settings", methods=["GET", "POST"])
@manager_required
def admin_settings():
    if request.method == "POST":
        if request.form.get("action") == "reset_logo":
            if os.path.exists(app.config["UPLOADED_LOGO"]):
                os.remove(app.config["UPLOADED_LOGO"])
            flash("Logo reset to static/logo.png.", "info")
            return redirect(url_for("admin_settings"))
        for key, _label in SETTING_FIELDS:
            set_setting(key, request.form.get(key, DEFAULT_SETTINGS.get(key, "")).strip())
        upload = request.files.get("logo")
        if upload and upload.filename:
            try:
                from PIL import Image

                img = Image.open(upload.stream)
                img.load()
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA")
                img.thumbnail((600, 600))
                os.makedirs(app.config["DATA_DIR"], exist_ok=True)
                img.save(app.config["UPLOADED_LOGO"], "PNG")
                flash("Logo uploaded.", "success")
            except Exception:  # noqa: BLE001 - any unreadable image
                flash("That file is not an image the portal can read. Use PNG or JPEG.", "error")
        audit(g.user["id"], "update_settings")
        flash("Letterhead settings saved.", "success")
        return redirect(url_for("admin_settings"))
    return render_template(
        "admin_settings.html",
        settings=get_settings(),
        fields=SETTING_FIELDS,
        custom_logo=os.path.exists(app.config["UPLOADED_LOGO"]),
    )


@app.route("/logo.png")
@login_required
def logo():
    return send_file(logo_path(), mimetype="image/png", max_age=60)


@app.route("/admin/audit")
@manager_required
def admin_audit():
    rows = query(
        "SELECT a.*, u.full_name FROM audit_log a LEFT JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 300"
    )
    return render_template("admin_audit.html", rows=rows)


@app.route("/healthz")
def healthz():
    query("SELECT 1")
    return {"status": "ok"}


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="You do not have access to this page."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page not found."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, message=getattr(e, "description", "Bad request.")), 400


# --------------------------------------------------------------------------
# CLI: flask --app app seed-demo / create-user
# --------------------------------------------------------------------------
@app.cli.command("create-user")
@click.argument("username")
@click.argument("full_name")
@click.option("--role", type=click.Choice(list(ROLES)), default="teacher")
@click.password_option()
def create_user_cmd(username, full_name, role, password):
    """Create a login from the command line."""
    with app.app_context():
        execute(
            "INSERT INTO users (username, full_name, password_hash, role) VALUES (?, ?, ?, ?)",
            (username, full_name, generate_password_hash(password), role),
        )
    click.echo(f"Created {role} {username}.")


@app.cli.command("seed-demo")
def seed_demo_cmd():
    """Fill an empty database with demo classes, subjects, teachers and marks."""
    from seed_demo import seed

    with app.app_context():
        click.echo(seed())


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=int(os.environ.get("PORT", 5000)))
