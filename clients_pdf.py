"""Lista clienților 1LAB și 1LAB CAM într-un PDF. Coloanele necompletate la toți clienții dintr-o secțiune nu apar."""
import io
from xml.sax.saxutils import escape

from reports import _fonts

COLS = [("clinic", "Clinică / laborator", 3.0), ("name", "Doctor / tehnician", 2.4), ("phone", "Telefon", 1.6),
        ("email", "Email", 2.6), ("legal_name", "Denumire juridică", 2.6), ("idno", "IDNO", 1.5),
        ("legal_address", "Adresă juridică", 3.0), ("discount", "Reducere", 1.0)]


def build(sections, generated):
    """sections: [(titlu, [dict client])]."""
    _fonts()
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, accent = colors.HexColor("#15181d"), colors.HexColor("#6b7280"), colors.HexColor("#d9dde3"), colors.HexColor("#0f766e")
    h1 = ParagraphStyle("h1", fontName="DVB", fontSize=16, leading=20, textColor=ink, spaceAfter=2)
    sub = ParagraphStyle("sub", fontName="DV", fontSize=8.5, textColor=muted, spaceAfter=8)
    th = ParagraphStyle("th", fontName="DVB", fontSize=7.5, textColor=colors.white, leading=9)
    td = ParagraphStyle("td", fontName="DV", fontSize=7.8, textColor=ink, leading=9.6)
    W = landscape(A4)[0] - 24 * mm
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title="Clienți 1LAB")

    def foot(c, d):
        c.setFont("DV", 7)
        c.setFillColor(muted)
        c.drawString(12 * mm, 7 * mm, f"1LAB · lista clienților · {generated}")
        c.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"pagina {d.page}")

    story = []
    for si, (title, rows) in enumerate(sections):
        if si:
            story.append(PageBreak())
        story.append(Paragraph(escape(title), h1))
        story.append(Paragraph((f"{len(rows)} clienți activi" if len(rows) != 1 else "1 client activ") + f" · generat {generated}", sub))
        if not rows:
            story.append(Paragraph("Niciun client.", td))
            continue
        cols = [c for c in COLS if any(str(r.get(c[0]) or "").strip() for r in rows)]
        tot = 0.5 + sum(c[2] for c in cols)
        widths = [W * 0.5 / tot] + [W * c[2] / tot for c in cols]
        data = [[Paragraph("Nr", th)] + [Paragraph(c[1], th) for c in cols]]
        for i, r in enumerate(rows, 1):
            data.append([Paragraph(str(i), td)] + [Paragraph(escape(str(r.get(c[0]) or "")).replace("\n", "<br/>"), td) for c in cols])
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), accent),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7f9")]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, line),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(t)
    doc.build(story, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()
