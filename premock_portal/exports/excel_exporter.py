"""Excel (.xlsx) export with openpyxl: letterhead with embedded logo, result
table or statistics table, summary box and signature lines."""
import io

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins

from grading import subject_label

SERIF = "Times New Roman"
THIN = Side(style="thin", color="000000")
MEDIUM = Side(style="medium", color="000000")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEAD_FILL = PatternFill("solid", fgColor="E6E6E6")
ZEBRA = PatternFill("solid", fgColor="F7F7F7")
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
LEFT = Alignment(horizontal="left", vertical="center")


def _font(size=10, bold=False, italic=False, color="000000"):
    return Font(name=SERIF, size=size, bold=bold, italic=italic, color=color)


def _merge_text(ws, row, c1, c2, text, font, align=CENTER, height=None):
    if c2 > c1:
        ws.merge_cells(start_row=row, start_column=c1, end_row=row, end_column=c2)
    cell = ws.cell(row=row, column=c1, value=text)
    cell.font = font
    cell.alignment = align
    if height:
        ws.row_dimensions[row].height = height
    return cell


def _letterhead(ws, lh, ncols):
    """Rows 1-8: English block left, logo centre, French block right."""
    ncols = max(ncols, 9)
    side = max(3, round(ncols * 0.4))
    left = (1, side)
    right = (ncols - side + 1, ncols)
    lines = [
        ("republic", _font(10, bold=True)),
        ("motto", _font(9, italic=True)),
        (None, _font(8)),
        ("ministry", _font(9, bold=True)),
        (None, _font(8)),
        ("school_name", _font(12, bold=True)),
        ("address", _font(9)),
    ]
    for i, (key, font) in enumerate(lines, start=1):
        en = lh.get(f"{key}_en", "") if key else "********"
        fr = lh.get(f"{key}_fr", "") if key else "********"
        _merge_text(ws, i, *left, en, font)
        _merge_text(ws, i, *right, fr, font)
        ws.row_dimensions[i].height = 14 if key else 9
    row = len(lines) + 1
    if lh.get("contact_line"):
        _merge_text(ws, row, 1, ncols, lh["contact_line"], _font(9))
        row += 1
    for c in range(1, ncols + 1):
        ws.cell(row=row, column=c).border = Border(top=MEDIUM)
    ws.row_dimensions[row].height = 6

    try:
        img = XLImage(lh["logo_path"])
        h = 80
        img.width = int(img.width * h / img.height)
        img.height = h
        centre_col = (left[1] + right[0]) // 2
        img.anchor = f"{get_column_letter(centre_col)}1"
        ws.add_image(img)
    except Exception:  # noqa: BLE001 - a broken logo must not block the export
        pass
    return row + 1, ncols


def _title(ws, row, ncols, lh, data, en, fr):
    _merge_text(ws, row, 1, ncols, f"{lh['exam_title_en']} {lh['academic_year']} — {en}".upper(), _font(13, bold=True), height=18)
    _merge_text(ws, row + 1, 1, ncols, f"{lh['exam_title_fr']} {lh['academic_year']} — {fr}", _font(11, italic=True), height=16)
    meta = f"{data['level']['name_en'].upper()} / {data['level']['name_fr']}"
    if data["class_name"]:
        meta += f"   ·   Class / Classe: {data['class_name']}"
    _merge_text(ws, row + 2, 1, ncols, meta, _font(10, bold=True), height=15)
    return row + 4


def _header_row(ws, row, headers):
    for c, (en, fr) in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=c, value=f"{en}\n{fr}" if fr else en)
        cell.font = _font(9, bold=True)
        cell.alignment = CENTER
        cell.fill = HEAD_FILL
        cell.border = BOX
    ws.row_dimensions[row].height = 30


def _summary(ws, row, data, span):
    s = data["summary"]
    t = data["threshold"]
    _merge_text(ws, row, 1, span, "SUMMARY / Récapitulatif", _font(10, bold=True), LEFT)
    items = [
        ("Total students who sat / Nombre total de candidats ayant composé", s["sat"]),
        (f"Passed {t} subjects and above / Ayant réussi {t} matières et plus", f"{s['passed_plus']} ({s['passed_plus_pct']}%)"),
    ]
    for i, (label, value) in enumerate(items, start=1):
        r = row + i
        _merge_text(ws, r, 1, span - 1, label, _font(10), LEFT)
        v = ws.cell(row=r, column=span, value=value)
        v.font = _font(10, bold=True)
        v.alignment = CENTER
    last = row + len(items)
    for r in range(row, last + 1):
        for c in range(1, span + 1):
            ws.cell(row=r, column=c).border = Border(
                left=MEDIUM if c == 1 else None,
                right=MEDIUM if c == span else None,
                top=MEDIUM if r == row else None,
                bottom=MEDIUM if r == last else None,
            )
    return last + 2


def _signatures(ws, row, lh, ncols):
    labels = [lh["sig_hod"], lh["sig_vp"], lh["sig_principal"]]
    width = max(ncols // 3, 1)
    ws.row_dimensions[row].height = 34
    for i, label in enumerate(labels):
        c1 = 1 + i * width
        c2 = ncols if i == 2 else c1 + width - 1
        for c in range(c1, c2 + 1):
            ws.cell(row=row + 1, column=c).border = Border(top=THIN)
        _merge_text(ws, row + 1, c1, c2, label, _font(10, bold=True))
        _merge_text(ws, row + 2, c1, c2, "Signature & date" if i < 2 else "Signature & stamp / cachet", _font(9, italic=True))


def _page_setup(ws, header_row, generated, footer_label):
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins = PageMargins(left=0.4, right=0.4, top=0.5, bottom=0.8, header=0.3, footer=0.3)
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.print_options.horizontalCentered = True
    ws.oddFooter.left.text = footer_label
    ws.oddFooter.center.text = f"Generated {generated}"
    ws.oddFooter.right.text = "Page &P of &N"
    ws.sheet_view.showGridLines = False


def _to_bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_results(data, lh, generated):
    wb = Workbook()
    ws = wb.active
    ws.title = f"{data['level']['code']} Level Results"
    show_class = not data["class_name"]
    headers = [("S/N", ""), ("Candidate No.", "N° Candidat"), ("Matricule / ID", ""), ("Name", "Nom et prénom")]
    if show_class:
        headers.append(("Class", "Classe"))
    fixed = len(headers)
    headers += [(subject_label(s), "") for s in data["subjects"]]
    headers.append(("Papers Passed", "Matières réussies"))
    ncols = len(headers)

    row, lh_cols = _letterhead(ws, lh, ncols)
    row = _title(ws, row, lh_cols, lh, data, "Result Sheet", "Fiche de résultats")
    header_row = row
    _header_row(ws, row, headers)
    row += 1

    for i, st in enumerate(data["students"], start=1):
        values = [i, st["candidate_no"] or "", st["matricule"] or "", st["name"]]
        if show_class:
            values.append(st["class_name"])
        values += [st["grades"].get(s["id"]) or "—" for s in data["subjects"]]
        values.append(st["passed_count"] if st["sat"] else "—")
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=v)
            cell.border = BOX
            cell.font = _font(10, bold=(c == ncols))
            cell.alignment = LEFT if c == 4 else CENTER
            if fixed < c < ncols and v in ("—", "ABS", "INC"):
                cell.font = _font(10, color="555555")
            if i % 2 == 0:
                cell.fill = ZEBRA
        row += 1
    if not data["students"]:
        _merge_text(ws, row, 1, ncols, "No students registered for this level yet.", _font(10, italic=True))
        row += 1

    codes = "; ".join(f"{s['code']} = {s['name']}" for s in data["subjects"] if s["code"])
    passes = ", ".join(g["grade"] for g in data["scale"] if g["is_pass"])
    legend = (f"Subjects: {codes}.   " if codes else "") + f"Pass grades: {passes}.   ABS = Absent   — = not registered"
    _merge_text(ws, row, 1, ncols, legend, _font(8, italic=True), Alignment(horizontal="left", vertical="top", wrap_text=True), height=28)
    row += 2

    row = _summary(ws, row, data, max(6, min(ncols, 9)))
    _signatures(ws, row, lh, lh_cols)

    widths = [5, 13, 14, 32] + ([16] if show_class else []) + [6.5] * len(data["subjects"]) + [11]
    for c in range(1, lh_cols + 1):
        ws.column_dimensions[get_column_letter(c)].width = widths[c - 1] if c <= len(widths) else 8
    ws.freeze_panes = ws.cell(row=header_row + 1, column=5)
    _page_setup(ws, header_row, generated, f"Pre-Mock {data['level']['code']} Level Result Sheet")
    return _to_bytes(wb)


def build_statistics(data, lh, generated):
    wb = Workbook()
    ws = wb.active
    ws.title = f"{data['level']['code']} Level Statistics"
    order = data["grade_order"]
    headers = [
        ("S/N", ""), ("Subject", "Matière"), ("Sat", "Présents"), ("Passed", "Réussis"), ("Failed", "Échoués"),
        ("Pass Rate (%)", "Taux de réussite"), ("Highest Grade", "Meilleure mention"), ("Lowest Grade", "Plus basse mention"),
    ] + [(g, "") for g in order] + [("ABS", "")]
    ncols = len(headers)

    row, lh_cols = _letterhead(ws, lh, ncols)
    row = _title(ws, row, lh_cols, lh, data, "Subject Statistics", "Statistiques par matière")
    header_row = row
    _header_row(ws, row, headers)
    row += 1

    for i, r in enumerate(data["stats"], start=1):
        values = [i, r["subject"]["name"], r["sat"], r["passed"], r["failed"], r["pass_rate"] / 100.0, r["highest"], r["lowest"]]
        values += [r["dist"][g] for g in order] + [r["absent"]]
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=v)
            cell.border = BOX
            cell.font = _font(10, bold=c in (6, 7, 8))
            cell.alignment = LEFT if c == 2 else CENTER
            if c == 6:
                cell.number_format = "0.0%"
            if i % 2 == 0:
                cell.fill = ZEBRA
        row += 1
    if data["stats"]:
        s = data["summary"]
        totals = ["", "TOTAL", s["subject_entries"], s["subject_passes"], s["subject_entries"] - s["subject_passes"], s["overall_pass_rate"] / 100.0]
        for c in range(1, ncols + 1):
            cell = ws.cell(row=row, column=c, value=totals[c - 1] if c <= len(totals) else None)
            cell.border = BOX
            cell.font = _font(10, bold=True)
            cell.alignment = LEFT if c == 2 else CENTER
            cell.fill = HEAD_FILL
            if c == 6:
                cell.number_format = "0.0%"
        row += 1
    else:
        _merge_text(ws, row, 1, ncols, "No marks have been entered for this level yet.", _font(10, italic=True))
        row += 1

    passes = ", ".join(g["grade"] for g in data["scale"] if g["is_pass"])
    _merge_text(ws, row, 1, ncols, f"Grade order: {' > '.join(order)}.   Pass grades: {passes}.", _font(8, italic=True), LEFT)
    row += 2
    row = _summary(ws, row, data, min(ncols, 9))
    _signatures(ws, row, lh, lh_cols)

    widths = [5, 34, 8, 9, 9, 12, 12, 12] + [6] * len(order) + [7]
    for c in range(1, lh_cols + 1):
        ws.column_dimensions[get_column_letter(c)].width = widths[c - 1] if c <= len(widths) else 8
    ws.freeze_panes = ws.cell(row=header_row + 1, column=3)
    _page_setup(ws, header_row, generated, f"Pre-Mock {data['level']['code']} Level Subject Statistics")
    return _to_bytes(wb)
