# Pre-Mock Results & Statistics Portal (GCE O Level & A Level)

A Flask + SQLite web app. Teachers sign in and enter **Pre-Mock** marks:
**Paper 1 and Paper 2** for Ordinary Level, **Papers 1, 2 and 3** for Advanced Level.
The portal grades every subject automatically, compiles each student's results,
and gives the Vice Principal / Principal official, bilingual letterhead exports
in **PDF**, **Word (.docx)** and **Excel (.xlsx)**. O Level and A Level are always exported separately.

## Features

- **Roles:** `teacher` (sees and edits only the class/subject papers assigned to them),
  `vp` (Vice Principal / Principal), `admin`. A VP can be limited to **one level** (an O Level VP and an
  A Level VP): they then see and manage only that level's classes, subjects, assignments, grading, marks and
  downloads. A VP for both levels (or an admin) also manages the VP accounts.
- **Paper markers:** a class/subject can have a whole-subject teacher, and/or teachers for single papers
  (e.g. one teacher marks Paper 1, another Papers 2 and 3). Each teacher can enter only their own papers; the
  others are shown greyed out. Each save writes only the boxes that teacher changed, so markers working on the
  same subject at the same time never overwrite each other. The subject can be submitted once every paper is
  entered for every student.
- **Papers per subject:** each subject has 2 or 3 papers (e.g. O Level sciences with a practical Paper 3).
  Passwords are hashed with `werkzeug.security`; every form has a CSRF token.
- **Mark entry:** a spreadsheet-like grid with a live score and grade as marks are typed
  (Enter moves down the column). Marks are checked against each paper's maximum, and nothing is saved if a row is wrong.
  Tick **ABS** for an absent student; leave a row empty if the student does not take the subject.
- **Submit & lock:** a teacher submits a subject when it is finished, which locks it. The VP sees
  every subject's progress and status in the **submission tracker** and can lock or unlock any subject.
  A subject cannot be submitted while a student has a paper missing.
- **Configurable grading:** grade letters, minimum scores, which grades count as a pass, and the
  "passed N subjects and above" threshold (4 by default, set separately for O and A Level) are all edited on the **Grading** page.
  - Default O Level: A ≥ 70, B ≥ 60, C ≥ 50 (pass); D ≥ 45, E ≥ 40, U (fail)
  - Default A Level: A ≥ 80, B ≥ 70, C ≥ 60, D ≥ 50, E ≥ 40 (pass); F (fail)
- **Default papers:** O Level P1 out of 50 (40%), P2 out of 100 (60%). A Level P1 out of 50 (40%),
  P2 and P3 out of 100 (30% each). Each subject can be changed on the Subjects page.
- **Per-subject paper setup:** maximum mark and weight for each paper (see "How scores are worked out").
- **Exports**, separate routes and templates per level, optionally filtered to one class:

  | | O Level | A Level |
  |---|---|---|
  | Result sheet (grades only) | `/export/o-level/results.{pdf,docx,xlsx}` | `/export/a-level/results.{pdf,docx,xlsx}` |
  | Subject statistics | `/export/o-level/statistics.{pdf,docx,xlsx}` | `/export/a-level/statistics.{pdf,docx,xlsx}` |

  - **Result sheet:** the school's bilingual letterhead, as on its own documents (French left, crest in the
    middle, English right: republic, motto, ministry, school name, school motto, registration number,
    address, school year and telephone),
    Candidate No., Matricule/ID, Name, a **letter grade** per subject (raw P1/P2/P3 marks are never printed),
    **Papers Passed**, a summary box (total who sat; number and % who passed 4 subjects and above),
    and signature blocks (HOD / Exam Board, Vice Principal, Principal).
  - **Statistics sheet:** per subject: Sat, Passed, Failed, Pass Rate (%), Highest Grade, Lowest Grade
    (ranked by the grading scale, e.g. `A > B > C > D > E > U`), plus the grade distribution and a totals row.
  - PDF: A4 landscape, table headers repeat on every page, "Page X of Y" footer.
    Word: the letterhead sits in the page header, so it repeats on each page; the table header row repeats too.
    Excel: logo embedded, print titles repeat, fit to page width, landscape.
- **Letterhead page:** edit the French and English lines, academic year, telephone, exam title and signature labels; upload a logo.
  The defaults are set for Lycée Bilingue de Nyom II / G.B.H School Nyom II, with its crest in `static/logo.png`.
  In Excel the letterhead is drawn as one picture so it keeps its layout whatever the number of columns.
- **Login sheet (PDF)** on the Users page, for the markers' WhatsApp group: name, username and assigned subjects,
  as one list or one cut-out slip per person. Passwords are stored only as hashes and cannot be read back, so
  "Include new passwords" gives each ticked user a fresh password, printed on the sheet (saved only once the PDF
  is made). A user with a handed-out password (from the sheet, or set by the VP) must choose their own at first sign-in.
- **Marked out of:** on the marks page a teacher can say they marked a paper out of a different total (e.g.
  Paper 2 out of 60). They type the marks as on the scripts; the platform stores and grades them on the
  paper's official total (45/60 becomes 75/100). Changing it later keeps the numbers already typed.
- **Teacher mark sheets:** from their dashboard or the marks page, a teacher downloads the marks of a
  class/subject (all papers, score and grade) as PDF or Excel, with a signature line. A VP can download any
  mark sheet of their level.
- **Database backup:** a VP for both levels can download a copy of the whole database from the Letterhead page.
  Updates never delete data (the database lives on the volume, and schema changes only add columns/tables),
  but keeping a backup before each update is cheap insurance.
- **Activity log** of logins, saves, locks, exports and settings changes.
- Import a class list by pasting or uploading CSV. With a header row the columns are found by name
  (e.g. `Unique ID, Full name, Sex`, the layout of the school's grade sheets); without one, lines are read as
  `Candidate No, Matricule, Name, Sex`. Students already in the class are skipped, so re-importing is safe.
  The Candidate No. column is left off the sheets until at least one student has a candidate number.
  A Unique ID already used in another class at the same level is refused, so nobody appears twice on a
  level's result sheet; a student can be moved to another class from the Students page, marks included.
  The exported result sheets list all of a level's students in one alphabetical list, without a Class column.

## How scores are worked out

For each subject, each paper's mark is divided by that paper's maximum, multiplied by its weight,
and the total is divided by the sum of the weights:

```
score % = (w1·P1/max1 + w2·P2/max2 [+ w3·P3/max3]) / (w1 + w2 [+ w3]) × 100
```

With equal weights every paper counts the same. The grade is the best grade whose minimum the score reaches.

**Papers Passed** on the result sheet is the number of subjects the student passed (a grade marked as a pass).
A candidate counts towards "passed 4 subjects and above" when that number reaches the threshold set on the Grading page.
A student counts as having **sat** if they have at least one graded subject (absences do not count).

## Run locally

```bash
cd premock_portal
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # WeasyPrint also needs Pango: apt install libpango-1.0-0 libpangoft2-1.0-0
flask --app app seed-demo                # optional: demo classes, subjects, teachers and marks
flask --app app run --debug
```

Open http://127.0.0.1:5000 and sign in as **vp / ChangeMe!2026** (change it straight away under *Password*).
Demo teachers are `teacher1` to `teacher4` with password `Teacher!2026`.
`seed-demo` refuses to run if any students exist, so it cannot mix demo data into a real database.

Other commands:

```bash
flask --app app create-user jdoe "Mr. John Doe" --role teacher   # prompts for the password
```

## Deploy on Railway

1. Create a new service from this GitHub repository and set **Root Directory** to `premock_portal`.
2. Railway builds with the `Dockerfile` in that folder (Settings → Build → Builder: **Dockerfile**). It installs
   the Pango libraries and fonts WeasyPrint needs for PDF export; without them Word and Excel work but PDF does not.
   (`nixpacks.toml` and the `Procfile` remain for the Nixpacks builder.)
3. Add a **Volume** mounted at `/app/data`.
4. Set these variables:

   | Variable | Value |
   |---|---|
   | `DATA_DIR` | `/app/data` (the volume: holds `premock.db`, the uploaded logo and the session key) |
   | `SECRET_KEY` | a long random string (if unset, one is generated and kept in `DATA_DIR`) |
   | `INITIAL_VP_USERNAME` / `INITIAL_VP_PASSWORD` | the first VP login, created only when the database has no users |
   | `WEB_CONCURRENCY` | optional, gunicorn workers (default 2) |

5. Deploy, open the URL, sign in as the VP and change the password.

The app tolerates Railway's serverless sleep: SQLite is a single file on the volume and runs in WAL mode,
and the schema and defaults are created on start-up when missing. `/healthz` returns `{"status": "ok"}` for health checks.

## First-time setup checklist (VP)

1. **Letterhead:** school names in English and French, address, academic year, logo.
2. **Subjects:** press *Add the standard O Level subjects* (and A Level), then adjust: rename, add or delete
   subjects, and set each paper's maximum mark and weight. The short codes head the result-sheet columns.
3. **Classes**, then each class's **students** (paste or upload a CSV). Class lists hold students' personal
   data: import them through the app rather than committing them to this repository, which is public.
4. **Users:** create teacher accounts.
5. **Assignments:** a class created with "Takes every subject" already has all its subjects; give each one
   its teacher here. Every subject a class takes shows on the result sheet, blank until its marks are entered.
6. **Grading:** check the scales and the "passed N subjects" threshold.
7. Watch the **submission tracker**, then download the sheets.

## Project layout

```
premock_portal/
├── app.py               routes: auth, teacher entry, VP dashboard, management, exports, CLI
├── config.py            settings from environment variables
├── database.py          SQLite schema, defaults, helpers
├── grading.py           scoring, grading, result and statistics compilation
├── seed_demo.py         demo data (flask --app app seed-demo)
├── exports/             pdf_exporter.py (WeasyPrint), excel_exporter.py (openpyxl), docx_exporter.py (python-docx)
├── templates/           web pages; letterhead.html, pdf_base.html, _pdf_macros.html and the four
│                        pdf_{olevel,alevel}_{results,stats}.html templates
├── static/              styles.css, logo.png (default logo)
├── data/                SQLite database (mount the Railway volume here)
├── requirements.txt, Procfile, nixpacks.toml
```
