"""Excel (.xlsx) export with openpyxl: letterhead with embedded logo, result
table or statistics table, summary box and signature lines."""
import io

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins

from database import footer_credit, footer_text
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


MIN_SHEET_WIDTH = 120  # characters of column width; room for the letterhead picture


def _fit_widths(widths, grow_index):
    """Widen one column (the name) until the sheet is wide enough for the letterhead."""
    widths = list(widths)
    short = MIN_SHEET_WIDTH - sum(widths)
    if short > 0:
        widths[grow_index] += short
    return widths


FONT_CANDIDATES = {
    False: ["/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/Library/Fonts/Arial.ttf", "C:/Windows/Fonts/arial.ttf"],
    True: ["/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "/Library/Fonts/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"],
}


def _load_font(bold, size):
    from PIL import ImageFont

    for path in FONT_CANDIDATES[bold]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _letterhead_png(lh, width_px):
    """Draw the letterhead (French left, logo centre, English right) as one
    picture, so it keeps its layout whatever the table's columns are.
    Drawn at 3x and shown at width_px for sharp printing."""
    from PIL import Image, ImageDraw

    scale = 3
    lines = lh["lines"]
    size = 11 * scale  # ~8 pt at Excel's 96 dpi
    line_h = int(size * 1.38)
    pad = 4 * scale
    W = width_px * scale
    H = pad * 2 + line_h * len(lines)
    img = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(img)
    fonts = {False: _load_font(False, size), True: _load_font(True, size)}
    block_w = int(W * 0.38)

    def fit(text, bold):
        font = fonts[bold]
        s = size
        while draw.textlength(text, font=font) > block_w - 2 * scale and s > size * 0.7:
            s -= scale
            font = _load_font(bold, s)
        return font

    for i, (fr, en, bold) in enumerate(lines):
        y = pad + i * line_h
        for text, centre in ((fr, block_w / 2), (en, W - block_w / 2)):
            font = fit(text, bold)
            draw.text((centre - draw.textlength(text, font=font) / 2, y), text, fill="black", font=font)
    try:
        logo = Image.open(lh["logo_path"]).convert("RGBA")
        max_h, max_w = H - 2 * pad, W - 2 * block_w - 4 * scale
        ratio = min(max_h / logo.height, max_w / logo.width)
        logo = logo.resize((int(logo.width * ratio), int(logo.height * ratio)), Image.LANCZOS)
        img.paste(logo, ((W - logo.width) // 2, (H - logo.height) // 2), logo)
    except Exception:  # noqa: BLE001 - a broken logo must not block the export
        pass
    buf = io.BytesIO()
    img.save(buf, "PNG", dpi=(96 * scale, 96 * scale))
    buf.seek(0)
    return buf, W, H, scale


def _letterhead(ws, lh, widths):
    """Set the column widths, place the letterhead picture across the top,
    and reserve rows under it. Returns the first free row."""
    for c, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(c)].width = w
    width_px = int(sum(w * 7 + 5 for w in widths))
    buf, W, H, scale = _letterhead_png(lh, width_px)
    img = XLImage(buf)
    img.width, img.height = W // scale, H // scale
    img.anchor = "A1"
    ws.add_image(img)
    height_pt = img.height * 0.75
    n_rows = len(lh["lines"])
    for r in range(1, n_rows + 1):
        ws.row_dimensions[r].height = height_pt / n_rows
    row = n_rows + 1
    if lh.get("contact_line"):
        _merge_text(ws, row, 1, len(widths), lh["contact_line"], _font(9))
        row += 1
    ws.row_dimensions[row].height = 6
    return row + 1


def _title(ws, row, ncols, lh, data, en, fr):
    _merge_text(ws, row, 1, ncols, f"{lh['exam_title_en']} {lh['academic_year']} — {en}".upper(), _font(13, bold=True), height=18)
    _merge_text(ws, row + 1, 1, ncols, f"{lh['exam_title_fr']} {lh['academic_year']} — {fr}", _font(11, italic=True), height=16)
    meta = data["level"]["name_en"].upper()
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


def _page_setup(ws, header_row, lh, footer_label):
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins = PageMargins(left=0.4, right=0.4, top=0.5, bottom=0.8, header=0.3, footer=0.3)
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.print_options.horizontalCentered = True
    ws.oddFooter.left.text = footer_text(lh, footer_label)
    ws.oddFooter.center.text = footer_credit(lh)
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
    # (header, french, value getter, width, left aligned)
    cols = [("S/N", "", None, 5, False)]
    if data["show_candidate"]:
        cols.append(("Candidate No.", "N° Candidat", lambda st: st["candidate_no"] or "", 13, False))
    cols += [
        ("Matricule / ID", "", lambda st: st["matricule"] or "", 14, False),
        ("Name", "Nom et prénom", lambda st: st["name"], 44, True),
    ]
    name_index = len(cols) - 1
    fixed = len(cols)
    headers = [(c[0], c[1]) for c in cols] + [(subject_label(s), "") for s in data["subjects"]]
    headers.append(("Papers Passed", "Matières réussies"))
    ncols = len(headers)
    widths = _fit_widths([c[3] for c in cols] + [7] * len(data["subjects"]) + [12], name_index)

    row = _letterhead(ws, lh, widths)
    row = _title(ws, row, ncols, lh, data, "Result Sheet", "Fiche de résultats")
    header_row = row
    _header_row(ws, row, headers)
    row += 1

    for i, st in enumerate(data["students"], start=1):
        values = [i] + [c[2](st) for c in cols[1:]]
        values += ["—" if st["grades"].get(s["id"]) is None else st["grades"][s["id"]] for s in data["subjects"]]
        values.append(st["passed_count"] if st["sat"] else "—")
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=v)
            cell.border = BOX
            cell.font = _font(10, bold=(c == ncols))
            cell.alignment = LEFT if c - 1 == name_index else CENTER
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
    legend = (f"Subjects: {codes}.   " if codes else "") + f"Pass grades: {passes}.   ABS = Absent   — = not registered" + ("   blank = mark not yet entered" if data["summary"]["pending_entries"] else "")
    _merge_text(ws, row, 1, ncols, legend, _font(8, italic=True), Alignment(horizontal="left", vertical="top", wrap_text=True), height=28)
    row += 2

    row = _summary(ws, row, data, max(name_index + 2, min(ncols, 6)))
    _signatures(ws, row, lh, ncols)

    ws.freeze_panes = f"{get_column_letter(name_index + 2)}{header_row + 1}"
    _page_setup(ws, header_row, lh, f"Pre-Mock {data['level']['code']} Level Result Sheet")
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
    widths = _fit_widths([5, 34, 9, 9, 9, 13, 13, 13] + [6] * len(order) + [7], 1)

    row = _letterhead(ws, lh, widths)
    row = _title(ws, row, ncols, lh, data, "Subject Statistics", "Statistiques par matière")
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
    row = _summary(ws, row, data, min(ncols, 6))
    _signatures(ws, row, lh, ncols)

    ws.freeze_panes = f"C{header_row + 1}"
    _page_setup(ws, header_row, lh, f"Pre-Mock {data['level']['code']} Level Subject Statistics")
    return _to_bytes(wb)


def build_marksheet(data, lh):
    """A teacher's mark sheet for one class/subject: raw paper marks, score
    and grade, under the school letterhead."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Mark sheet"
    papers = data["papers"]
    headers = [("S/N", ""), ("Unique ID", ""), ("Name", "Nom et prénom"), ("Sex", "")]
    headers += [(PAPER_LABELS[p], f"/ {data['out_of'][p]:g}" + (f" → /{data['subject'][p + '_max']:g}" if data["converted"][p] else "")) for p in papers]
    headers += [("Score %", ""), ("Grade", "")]
    ncols = len(headers)
    widths = _fit_widths([5, 13, 44, 6] + [9] * len(papers) + [10, 8], 2)

    row = _letterhead(ws, lh, widths)
    _merge_text(ws, row, 1, ncols, f"{lh['exam_title_en']} {lh['academic_year']} — MARK SHEET".upper(), _font(13, bold=True), height=18)
    _merge_text(ws, row + 1, 1, ncols, f"{lh['exam_title_fr']} {lh['academic_year']} — Relevé de notes", _font(11, italic=True), height=16)
    asg = data["asg"]
    info = [
        f"Subject: {asg['subject_name']}    Class: {asg['class_name']} ({data['level']['name_en']})",
        "Papers: " + " · ".join(f"{n} /{mx} (weight {w})" for n, mx, w in data["paper_info"]) + f"    Marked by: {data['markers_label']}",
        f"Printed by: {data['teacher']}    Entered: {data['entered']} of {len(data['rows'])} students" + ("    Submitted" if asg["locked"] else ""),
    ]
    for i, text in enumerate(info):
        _merge_text(ws, row + 2 + i, 1, ncols, text, _font(10), LEFT)
    row += 6
    header_row = row
    _header_row(ws, row, headers)
    row += 1
    for i, r in enumerate(data["rows"], start=1):
        st = r["student"]
        values = [i, st["matricule"] or st["candidate_no"] or "", st["name"], st["sex"] or ""]
        for p in papers:
            v = r["marks"][p]
            try:
                v = float(v) if v not in ("", "ABS") else v
            except ValueError:
                pass
            values.append(v)
        score = r["score"]
        values += [float(score) if score else "", r["grade"]]
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=v)
            cell.border = BOX
            cell.font = _font(10, bold=(c == ncols))
            cell.alignment = LEFT if c == 3 else CENTER
            if i % 2 == 0:
                cell.fill = ZEBRA
        row += 1
    _signatures(ws, row + 1, {"sig_hod": "Marker's signature", "sig_vp": "HOD / Exam Board", "sig_principal": "Date"}, ncols)
    ws.freeze_panes = f"D{header_row + 1}"
    _page_setup(ws, header_row, lh, "Pre-Mock Mark Sheet")
    ws.page_setup.orientation = "portrait"
    return _to_bytes(wb)


PAPER_LABELS = {"p1": "P1", "p2": "P2", "p3": "P3"}
