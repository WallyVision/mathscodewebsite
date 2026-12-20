"""PDF export with WeasyPrint (A4 landscape, repeating table headers, page numbers)."""
from pathlib import Path

from flask import current_app, render_template


def render_pdf(template, data, lh, generated):
    from weasyprint import HTML  # imported lazily: needs Pango at runtime

    lh = dict(lh, logo_url=Path(lh["logo_path"]).resolve().as_uri())
    html = render_template(template, data=data, lh=lh, generated=generated)
    return HTML(string=html, base_url=current_app.root_path).write_pdf()
