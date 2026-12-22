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


def assignment_or_404(assignment_id):
    row = query(
        "SELECT a.*, c.name AS class_name, c.level, s.name AS subject_name, s.code AS subject_code, "
        "u.full_name AS teacher_name FROM assignments a "
        "JOIN classes c ON c.id = a.class_id JOIN subjects s ON s.id = a.subject_id "
        "LEFT JOIN users u ON u.id = a.teacher_id WHERE a.id = ?",
        (assignment_id,),
        one=True,
    )
    if row is None:
        abort(404)
    if g.user["role"] not in MANAGER_ROLES and row["teacher_id"] != g.user["id"]:
        abort(403)
    return row


def assignment_progress(where="", args=()):
    """Assignments with counts of students and of entered marks."""
    rows = query(
        "SELECT a.*, c.name AS class_name, c.level, s.name AS subject_name, s.code AS subject_code, "
        "u.full_name AS teacher_name, "
        "(SELECT COUNT(*) FROM students st WHERE st.class_id = a.class_id) AS student_count "
        "FROM assignments a JOIN classes c ON c.id = a.class_id JOIN subjects s ON s.id = a.subject_id "
        "LEFT JOIN users u ON u.id = a.teacher_id " + where + " ORDER BY c.level DESC, c.name, s.sort_order, s.name",
        args,
    )
    result = []
    for r in rows:
        item = dict(r)
        counts = {"complete": 0, "absent": 0, "partial": 0}
        for m in query(
            "SELECT m.* FROM marks m JOIN students st ON st.id = m.student_id "
            "WHERE st.class_id = ? AND m.subject_id = ?",
            (r["class_id"], r["subject_id"]),
        ):
            status = mark_status(m, r["level"])
            if status in counts:
                counts[status] += 1
        item.update(counts)
        item["entered"] = counts["complete"] + counts["absent"]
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
    rows = assignment_progress("WHERE a.teacher_id = ?", (g.user["id"],))
    return render_template("teacher_dashboard.html", assignments=rows)


@app.route("/marks/<int:assignment_id>", methods=["GET", "POST"])
@login_required
def enter_marks(assignment_id):
    asg = assignment_or_404(assignment_id)
    level = asg["level"]
    papers = papers_for(level)
    subject = query("SELECT * FROM subjects WHERE id = ?", (asg["subject_id"],), one=True)
    students = query("SELECT * FROM students WHERE class_id = ? ORDER BY candidate_no, name", (asg["class_id"],))
    existing = {
        m["student_id"]: m
        for m in query(
            "SELECT m.* FROM marks m JOIN students s ON s.id = m.student_id WHERE s.class_id = ? AND m.subject_id = ?",
            (asg["class_id"], asg["subject_id"]),
        )
    }
    is_manager = g.user["role"] in MANAGER_ROLES
    can_edit = not asg["locked"] or is_manager
    scale = load_scale(level)

    values = {}
    errors = {}
    if request.method == "POST":
        action = request.form.get("action", "save")
        if not can_edit:
            flash("This subject is locked. Ask the Vice Principal to unlock it.", "error")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))

        parsed = {}
        for st in students:
            sid = st["id"]
            absent = request.form.get(f"abs_{sid}") == "1"
            row = {"absent": absent}
            values[sid] = {"absent": absent}
            for p in papers:
                raw = request.form.get(f"{p}_{sid}", "").strip()
                values[sid][p] = raw
                if absent or raw == "":
                    row[p] = None
                    continue
                num = to_float(raw.replace(",", "."))
                maximum = subject[f"{p}_max"]
                if num is None or num < 0 or num > maximum:
                    errors.setdefault(sid, []).append(f"{p.upper()} must be a number from 0 to {maximum:g}")
                else:
                    row[p] = num
            parsed[sid] = row

        if errors:
            flash("Nothing was saved. Correct the highlighted rows and save again.", "error")
        else:
            conn = get_db()
            now = datetime.utcnow().isoformat(timespec="seconds")
            for sid, row in parsed.items():
                vals = [row.get(p) for p in ("p1", "p2", "p3")]
                if not row["absent"] and all(row.get(p) is None for p in papers):
                    conn.execute("DELETE FROM marks WHERE student_id = ? AND subject_id = ?", (sid, asg["subject_id"]))
                    continue
                conn.execute(
                    "INSERT INTO marks (student_id, subject_id, p1, p2, p3, absent, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (student_id, subject_id) DO UPDATE SET "
                    "p1 = excluded.p1, p2 = excluded.p2, p3 = excluded.p3, absent = excluded.absent, "
                    "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                    (sid, asg["subject_id"], *vals, 1 if row["absent"] else 0, g.user["id"], now),
                )
            conn.commit()
            audit(g.user["id"], "save_marks", f"assignment {assignment_id}")

            if action == "submit":
                partial = [sid for sid, row in parsed.items() if not row["absent"] and any(row.get(p) is None for p in papers) and not all(row.get(p) is None for p in papers)]
                if partial:
                    flash(
                        f"Marks saved, but not submitted: {len(partial)} student(s) have a paper missing. "
                        "Enter 0 for a missed paper or tick ABS for a student absent from the subject.",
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
                flash("Marks saved.", "success")
            return redirect(url_for("enter_marks", assignment_id=assignment_id))
    else:
        for st in students:
            m = existing.get(st["id"])
            values[st["id"]] = {
                "absent": bool(m and m["absent"]),
                **{p: ("" if not m or m[p] is None else f"{m[p]:g}") for p in papers},
            }

    rows = []
    for st in students:
        m = existing.get(st["id"])
        grade = score = None
        if m is not None and mark_status(m, level) == "complete":
            score = subject_score(subject, m, level)
            if score is not None:
                grade = grade_for(score, scale)["grade"]
        rows.append({"student": st, "values": values[st["id"]], "errors": errors.get(st["id"], []), "score": score, "grade": grade})

    return render_template(
        "enter_marks.html",
        asg=asg,
        subject=subject,
        papers=papers,
        rows=rows,
        can_edit=can_edit,
        scale=scale,
    )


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
    rows = assignment_progress()
    summaries = {lv: compile_results(lv)["summary"] for lv in LEVELS}
    classes = {lv: query("SELECT * FROM classes WHERE level = ? ORDER BY name", (lv,)) for lv in LEVELS}
    unassigned = query(
        "SELECT c.name AS class_name, s.name AS subject_name FROM classes c JOIN subjects s ON s.level = c.level "
        "WHERE NOT EXISTS (SELECT 1 FROM assignments a WHERE a.class_id = c.id AND a.subject_id = s.id) "
        "ORDER BY c.name, s.name LIMIT 50"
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
        u["subjects"] = [
            f"{r['subject_name']} ({r['class_name']})"
            for r in query(
                "SELECT s.name AS subject_name, c.name AS class_name FROM assignments a "
                "JOIN subjects s ON s.id = a.subject_id JOIN classes c ON c.id = a.class_id "
                "WHERE a.teacher_id = ? ORDER BY c.level DESC, c.name, s.sort_order, s.name",
                (u["id"],),
            )
        ]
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
            if role not in ROLES or not username or not full_name:
                flash("Fill in the username, full name and role.", "error")
            elif role == "admin" and g.user["role"] != "admin" and query("SELECT 1 FROM users WHERE role = 'admin'", one=True):
                flash("Only an administrator can add another administrator.", "error")
            elif len(password) < 8:
                flash("The password must have at least 8 characters.", "error")
            elif query("SELECT 1 FROM users WHERE username = ?", (username,), one=True):
                flash(f"The username {username} is already taken.", "error")
            else:
                execute(
                    "INSERT INTO users (username, full_name, password_hash, role) VALUES (?, ?, ?, ?)",
                    (username, full_name, generate_password_hash(password), role),
                )
                audit(g.user["id"], "add_user", username)
                flash(f"Account {username} created.", "success")
        elif uid:
            target = query("SELECT * FROM users WHERE id = ?", (uid,), one=True)
            if target is None:
                abort(404)
            if action == "reset":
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
    users = query("SELECT * FROM users ORDER BY role DESC, full_name")
    return render_template("admin_users.html", users=users)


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
            execute("DELETE FROM classes WHERE id = ?", (cid,))
            audit(g.user["id"], "delete_class", str(cid))
            flash("Class deleted, with its students and their marks.", "info")
        return redirect(url_for("admin_classes"))
    classes = query(
        "SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id = c.id) AS student_count "
        "FROM classes c ORDER BY c.level DESC, c.name"
    )
    return render_template("admin_classes.html", classes=classes)


@app.route("/admin/classes/<int:class_id>/students", methods=["GET", "POST"])
@manager_required
def admin_students(class_id):
    klass = query("SELECT * FROM classes WHERE id = ?", (class_id,), one=True)
    if klass is None:
        abort(404)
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
    for p in ("p1", "p2", "p3"):
        if p == "p3" and level != "A":
            vals["p3_max"] = vals["p3_weight"] = None
            continue
        vals[f"{p}_max"] = to_float(request.form.get(f"{p}_max"), 100)
        vals[f"{p}_weight"] = to_float(request.form.get(f"{p}_weight"), 1)
        if vals[f"{p}_max"] <= 0 or vals[f"{p}_weight"] < 0:
            return None, "Maximum marks must be above 0 and weights cannot be negative."
    if not vals["name"]:
        return None, "The subject name is required."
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
            vals, err = _subject_form(level)
            if err:
                flash(err, "error")
            elif action == "add":
                if query("SELECT 1 FROM subjects WHERE name = ? AND level = ?", (vals["name"], level), one=True):
                    flash("That subject already exists at this level.", "error")
                else:
                    new_id = execute(
                        "INSERT INTO subjects (name, code, level, p1_max, p2_max, p3_max, p1_weight, p2_weight, p3_weight, sort_order) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (vals["name"], vals["code"], level, vals["p1_max"], vals["p2_max"], vals["p3_max"],
                         vals["p1_weight"], vals["p2_weight"], vals["p3_weight"], vals["sort_order"]),
                    )
                    msg = f"{vals['name']} added."
                    if request.form.get("all_classes") == "1":
                        _give_subjects_to_classes(level, subject_ids=[new_id])
                        msg += f" Every {level} Level class now takes it."
                    flash(msg, "success")
            else:
                execute(
                    "UPDATE subjects SET name = ?, code = ?, p1_max = ?, p2_max = ?, p3_max = ?, p1_weight = ?, "
                    "p2_weight = ?, p3_weight = ?, sort_order = ? WHERE id = ?",
                    (vals["name"], vals["code"], vals["p1_max"], vals["p2_max"], vals["p3_max"],
                     vals["p1_weight"], vals["p2_weight"], vals["p3_weight"], vals["sort_order"], sid),
                )
                audit(g.user["id"], "update_subject", vals["name"])
                flash(f"{vals['name']} updated.", "success")
        elif action == "standard":
            level = request.form.get("level", "")
            if level not in LEVELS:
                abort(400)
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
            n = _give_subjects_to_classes(level)
            flash(f"Every {level} Level class now takes all {n} {level} Level subjects. Choose teachers on the Assignments page.", "success")
        elif action == "delete":
            sid = request.form.get("subject_id", type=int)
            execute("DELETE FROM subjects WHERE id = ?", (sid,))
            audit(g.user["id"], "delete_subject", str(sid))
            flash("Subject deleted, with its marks.", "info")
        return redirect(url_for("admin_subjects"))
    subjects = {lv: query("SELECT * FROM subjects WHERE level = ? ORDER BY sort_order, name", (lv,)) for lv in LEVELS}
    return render_template("admin_subjects.html", subjects=subjects, defaults=DEFAULT_PAPERS)


# --------------------------------------------------------------------------
# Management: assignments
# --------------------------------------------------------------------------
@app.route("/admin/assignments", methods=["GET", "POST"])
@manager_required
def admin_assignments():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            teacher_id = request.form.get("teacher_id", type=int)
            class_id = request.form.get("class_id", type=int)
            subject_ids = request.form.getlist("subject_id", type=int)
            klass = query("SELECT * FROM classes WHERE id = ?", (class_id,), one=True)
            if not klass or not subject_ids:
                flash("Choose a class and at least one subject.", "error")
            else:
                added = skipped = 0
                for sid in subject_ids:
                    subj = query("SELECT * FROM subjects WHERE id = ?", (sid,), one=True)
                    if not subj or subj["level"] != klass["level"]:
                        skipped += 1
                        continue
                    cur = get_db().execute(
                        "INSERT OR IGNORE INTO assignments (teacher_id, class_id, subject_id) VALUES (?, ?, ?)",
                        (teacher_id or None, class_id, sid),
                    )
                    if cur.rowcount:
                        added += 1
                    elif teacher_id and get_db().execute(
                        "UPDATE assignments SET teacher_id = ? WHERE class_id = ? AND subject_id = ? AND teacher_id IS NULL",
                        (teacher_id, class_id, sid),
                    ).rowcount:
                        added += 1  # the class already took it; it now has its teacher
                    else:
                        skipped += 1
                get_db().commit()
                msg = f"{added} assignment(s) added."
                if skipped:
                    msg += f" {skipped} skipped (already has a teacher, or a different level)."
                flash(msg, "success" if added else "error")
        elif action == "reassign":
            execute(
                "UPDATE assignments SET teacher_id = ? WHERE id = ?",
                (request.form.get("teacher_id", type=int) or None, request.form.get("assignment_id", type=int)),
            )
            flash("Teacher changed.", "success")
        elif action == "delete":
            execute("DELETE FROM assignments WHERE id = ?", (request.form.get("assignment_id", type=int),))
            flash("Assignment removed. Marks already entered are kept.", "info")
        return redirect(url_for("admin_assignments"))
    return render_template(
        "admin_assignments.html",
        assignments=assignment_progress(),
        teachers=query("SELECT * FROM users WHERE active = 1 ORDER BY full_name"),
        classes=query("SELECT * FROM classes ORDER BY level DESC, name"),
        subjects=query("SELECT * FROM subjects ORDER BY level DESC, sort_order, name"),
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
            n = to_float(request.form.get("min_subjects_pass"))
            if n is None or n < 1 or n != int(n):
                flash("The number of subjects must be a whole number of 1 or more.", "error")
            else:
                set_setting("min_subjects_pass", str(int(n)))
                flash(f"Candidates now need {int(n)} subjects to count as passing.", "success")
            return redirect(url_for("admin_grading"))
        if level not in LEVELS:
            abort(400)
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
        scales={lv: load_scale(lv) for lv in LEVELS},
        min_subjects=get_settings().get("min_subjects_pass", "4"),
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
