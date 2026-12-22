"""Word (.docx) export with python-docx: letterhead in the page header (so it
repeats on every page), landscape A4, repeating table header row, page
numbers in the footer, summary box and signature blocks."""
import io

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Mm, Pt, RGBColor

from database import footer_credit, footer_text
from grading import subject_label

SERIF = "Times New Roman"


# ---------------------------------------------------------------- helpers
def _set_font(run, size=10, bold=False, italic=False, color=None):
    run.font.name = SERIF
    run._element.rPr.rFonts.set(qn("w:eastAsia"), SERIF)
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def _para(container, text="", size=10, bold=False, italic=False, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0, color=None):
    p = container.add_paragraph()
    p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.space_before = Pt(0)
    if text:
        _set_font(p.add_run(text), size, bold, italic, color)
    return p


def _cell_text(cell, text, size=9, bold=False, italic=False, align=WD_ALIGN_PARAGRAPH.CENTER, color=None):
    cell.text = ""
    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_after = Pt(0)
    lines = str(text).split("\n")
    for i, line in enumerate(lines):
        run = p.add_run(line)
        _set_font(run, size if i == 0 else size - 1, bold if i == 0 else False, italic or i > 0, color)
        if i < len(lines) - 1:
            run.add_break()
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def _shade(cell, fill):
    tc_pr = cell._element.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _repeat_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    tr_pr.append(el)


def _no_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _table_borders(table, size=4, outer=None):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        is_outer = edge in ("top", "left", "bottom", "right")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(outer if (outer and is_outer) else size))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tbl_pr.append(borders)


def _no_borders(table):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        borders.append(el)
    tbl_pr.append(borders)


def _field(paragraph, instr, size=8):
    run = paragraph.add_run()
    _set_font(run, size)
    for tag, attr in (("w:fldChar", "begin"), ("w:instrText", instr), ("w:fldChar", "end")):
        el = OxmlElement(tag)
        if tag == "w:fldChar":
            el.set(qn("w:fldCharType"), attr)
        else:
            el.set(qn("xml:space"), "preserve")
            el.text = attr
        run._r.append(el)


# --------------------------------------------------------------- document
def _new_document(lh, generated, footer_label):
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = SERIF
    style.element.rPr.rFonts.set(qn("w:eastAsia"), SERIF)
    style.font.size = Pt(10)

    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Mm(297), Mm(210)
    section.left_margin = section.right_margin = Mm(10)
    section.top_margin = Mm(8)
    section.bottom_margin = Mm(12)
    section.header_distance = Mm(6)
    section.footer_distance = Mm(6)

    # Letterhead in the header: English | logo | French.
    header = section.header
    header.is_linked_to_previous = False
    usable = section.page_width - section.left_margin - section.right_margin
    table = header.add_table(rows=1, cols=3, width=usable)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _no_borders(table)
    widths = [int(usable * 0.4), int(usable * 0.2), int(usable * 0.4)]
    _set_widths(table, widths)
    # French left, English right, as on the school's own documents.
    for idx, pick in ((0, 0), (2, 1)):
        cell = table.rows[0].cells[idx]
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        cell.text = ""
        cell.paragraphs[0]._p.getparent().remove(cell.paragraphs[0]._p)
        for line in lh["lines"]:
            p = _para(cell, "", 8)
            run = p.add_run(line[pick])
            _set_font(run, 8, bold=line[2])
            run.font.name = "Arial"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    logo_cell = table.rows[0].cells[1]
    logo_cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    p = logo_cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    try:
        p.add_run().add_picture(lh["logo_path"], height=Cm(2.5))
    except Exception:  # noqa: BLE001 - a broken logo must not block the export
        pass
    if lh.get("contact_line"):
        _para(header, lh["contact_line"], 8)

    # Footer: label | generated | Page X of Y
    footer = section.footer
    footer.is_linked_to_previous = False
    doc.styles["Footer"].font.size = Pt(8)  # page-number fields follow the style
    doc.styles["Footer"].font.name = SERIF
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.LEFT
    tabs = fp.paragraph_format.tab_stops
    # The Footer style has its own tabs at 3.25" and 6.5"; clear them and
    # put centre and right tabs where this landscape page needs them.
    tabs.add_tab_stop(Inches(3.25), WD_TAB_ALIGNMENT.CLEAR)
    tabs.add_tab_stop(Inches(6.5), WD_TAB_ALIGNMENT.CLEAR)
    tabs.add_tab_stop(int(usable / 2), WD_TAB_ALIGNMENT.CENTER)
    tabs.add_tab_stop(usable, WD_TAB_ALIGNMENT.RIGHT)
    _set_font(fp.add_run(f"{footer_text(lh, footer_label)}\t{footer_credit(lh)}\tPage "), 8)
    _field(fp, "PAGE")
    _set_font(fp.add_run(" of "), 8)
    _field(fp, "NUMPAGES")
    return doc, usable


def _title(doc, lh, data, en, fr):
    _para(doc, f"{lh['exam_title_en']} {lh['academic_year']} — {en}".upper(), 13, bold=True)
    _para(doc, f"{lh['exam_title_fr']} {lh['academic_year']} — {fr}", 11, italic=True)
    p = _para(doc, "", 10, space_after=6)
    _set_font(p.add_run(data["level"]["name_en"].upper()), 10, bold=True)
    if data["class_name"]:
        _set_font(p.add_run("   ·   Class / "), 10)
        _set_font(p.add_run("Classe"), 10, italic=True)
        _set_font(p.add_run(f": {data['class_name']}"), 10, bold=True)


def _data_table(doc, headers, rows, widths, left_cols=(), bold_cols=(), dim_values=(), font=8.5):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _table_borders(table, size=4, outer=8)
    hdr = table.rows[0]
    _repeat_header(hdr)
    for i, h in enumerate(headers):
        _cell_text(hdr.cells[i], h, font, bold=True)
        _shade(hdr.cells[i], "E6E6E6")
    for r_i, values in enumerate(rows):
        row = table.add_row()
        _no_split(row)
        for c, v in enumerate(values):
            text = "" if v is None else str(v)
            _cell_text(
                row.cells[c], text, font, bold=c in bold_cols,
                align=WD_ALIGN_PARAGRAPH.LEFT if c in left_cols else WD_ALIGN_PARAGRAPH.CENTER,
                color="666666" if text in dim_values else None,
            )
            if r_i % 2 == 1:
                _shade(row.cells[c], "F7F7F7")
    _set_widths(table, widths)
    return table


def _summary(doc, data, usable):
    s = data["summary"]
    t = data["threshold"]
    spacer = _para(doc, "", 6)
    spacer.paragraph_format.keep_with_next = True
    table = doc.add_table(rows=3, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    _table_borders(table, size=0, outer=12)
    for row in table.rows:
        _no_split(row)
    table.rows[0].cells[0].merge(table.rows[0].cells[1])
    _cell_text(table.rows[0].cells[0], "SUMMARY\nRécapitulatif", 10, bold=True, align=WD_ALIGN_PARAGRAPH.LEFT)
    items = [
        ("Total students who sat\nNombre total de candidats ayant composé", str(s["sat"])),
        (f"Passed {t} subjects and above\nAyant réussi {t} matières et plus", f"{s['passed_plus']} ({s['passed_plus_pct']}%)"),
    ]
    for i, (label, value) in enumerate(items, start=1):
        _cell_text(table.rows[i].cells[0], label, 10, align=WD_ALIGN_PARAGRAPH.LEFT)
        _cell_text(table.rows[i].cells[1], value, 11, bold=True, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _set_widths(table, [int(usable * 0.42), int(usable * 0.16)])
    _keep_together(table)


def _signatures(doc, lh, usable):
    _para(doc, "", 10)
    table = doc.add_table(rows=3, cols=3)
    _no_borders(table)
    labels = [(lh["sig_hod"], "Signature & date"), (lh["sig_vp"], "Signature & date"), (lh["sig_principal"], "Signature & cachet / stamp")]
    for c, (label, sub) in enumerate(labels):
        _cell_text(table.rows[0].cells[c], "\n\n", 10)
        _cell_text(table.rows[1].cells[c], "______________________________", 10)
        _cell_text(table.rows[2].cells[c], f"{label}\n{sub}", 10, bold=True)
    _set_widths(table, [int(usable / 3)] * 3)
    for row in table.rows:
        _no_split(row)
    _keep_together(table)


def _set_widths(table, widths):
    """Write widths to the table grid and every cell; Word and LibreOffice
    read the grid, so cell widths alone are ignored."""
    table.autofit = False
    grid = table._tbl.tblGrid
    for col, w in zip(grid.findall(qn("w:gridCol")), widths):
        col.set(qn("w:w"), str(int(w / 635)))  # EMU -> twentieths of a point
    for row in table.rows:
        for cell, w in zip(row.cells, widths):
            cell.width = w


def _keep_together(table):
    rows = table.rows
    for row in rows[:-1]:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.paragraph_format.keep_with_next = True


def _to_bytes(doc):
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------- public
def build_results(data, lh, generated):
    doc, usable = _new_document(lh, generated, f"Pre-Mock {data['level']['code']} Level Result Sheet")
    _title(doc, lh, data, "Result Sheet", "Fiche de résultats")

    if not data["students"]:
        _para(doc, "No students registered for this level yet.", 10, italic=True)
    else:
        # (header, value getter, width in mm)
        cols = [("S/N", None, 9)]
        if data["show_candidate"]:
            cols.append(("Candidate No.\nN° Candidat", lambda st: st["candidate_no"] or "", 19))
        cols += [
            ("Matricule / ID", lambda st: st["matricule"] or "", 22),
            ("Name\nNom et prénom", lambda st: st["name"], 60),
        ]
        name_index = len(cols) - 1
        headers = [c[0] for c in cols] + [subject_label(s) for s in data["subjects"]] + ["Papers Passed\nMatières réussies"]
        rows = []
        for i, st in enumerate(data["students"], start=1):
            values = [i] + [c[1](st) for c in cols[1:]]
            values += ["—" if st["grades"].get(s["id"]) is None else st["grades"][s["id"]] for s in data["subjects"]]
            values.append(st["passed_count"] if st["sat"] else "—")
            rows.append(values)

        fixed = [Mm(c[2]) for c in cols]
        last = Mm(20)
        n = len(data["subjects"])
        remaining = usable - sum(fixed) - last
        # Subject columns share what is left, but never grow past 15 mm;
        # any spare width goes to the Name column.
        subj_w = min(int(remaining / max(n, 1)), int(Mm(15)))
        subj_w = max(subj_w, int(Mm(9)))
        fixed[name_index] += max(remaining - subj_w * n, 0)
        widths = fixed + [subj_w] * n + [last]
        font = 8.5 if n <= 12 else 7.5
        _data_table(doc, headers, rows, widths, left_cols=(name_index,), bold_cols=(len(headers) - 1,), dim_values=("—", "ABS", "INC"), font=font)

        codes = "; ".join(f"{s['code']} = {s['name']}" for s in data["subjects"] if s["code"])
        passes = ", ".join(g["grade"] for g in data["scale"] if g["is_pass"])
        legend = (f"Subjects / Matières: {codes}.   " if codes else "") + f"Pass grades / Mentions de réussite: {passes}.   ABS = Absent   — = not registered / non inscrit" + ("   blank = mark not yet entered / note non encore saisie" if data["summary"]["pending_entries"] else "")
        _para(doc, legend, 7.5, italic=True, align=WD_ALIGN_PARAGRAPH.LEFT)

    _summary(doc, data, usable)
    _signatures(doc, lh, usable)
    return _to_bytes(doc)


def build_statistics(data, lh, generated):
    doc, usable = _new_document(lh, generated, f"Pre-Mock {data['level']['code']} Level Subject Statistics")
    _title(doc, lh, data, "Subject Statistics", "Statistiques par matière")
    order = data["grade_order"]

    if not data["stats"]:
        _para(doc, "No marks have been entered for this level yet.", 10, italic=True)
    else:
        headers = [
            "S/N", "Subject\nMatière", "Sat\nPrésents", "Passed\nRéussis", "Failed\nÉchoués", "Pass Rate (%)\nTaux de réussite",
            "Highest Grade\nMeilleure mention", "Lowest Grade\nPlus basse mention",
        ] + list(order) + ["ABS"]
        rows = []
        for i, r in enumerate(data["stats"], start=1):
            rows.append([i, r["subject"]["name"], r["sat"], r["passed"], r["failed"], f"{r['pass_rate']:.1f}", r["highest"], r["lowest"]]
                        + [r["dist"][g] for g in order] + [r["absent"]])
        s = data["summary"]
        rows.append(["", "TOTAL", s["subject_entries"], s["subject_passes"], s["subject_entries"] - s["subject_passes"],
                     f"{s['overall_pass_rate']:.1f}", "", ""] + [""] * len(order) + [""])
        fixed = [Mm(9), Mm(70), Mm(17), Mm(17), Mm(17), Mm(24), Mm(26), Mm(26)]
        rest = usable - sum(fixed)
        each = int(rest / (len(order) + 1))
        widths = fixed + [each] * (len(order) + 1)
        _data_table(doc, headers, rows, widths, left_cols=(1,), bold_cols=(5, 6, 7), font=9)
        passes = ", ".join(g["grade"] for g in data["scale"] if g["is_pass"])
        _para(doc, f"Grade order / Ordre des mentions: {' > '.join(order)}.   Pass grades / Mentions de réussite: {passes}.", 7.5, italic=True, align=WD_ALIGN_PARAGRAPH.LEFT)

    _summary(doc, data, usable)
    _signatures(doc, lh, usable)
    return _to_bytes(doc)
