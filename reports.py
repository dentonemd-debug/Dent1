"""Raport lunar pe client: PDF (reportlab) și Excel (openpyxl), din același set de date."""
import io
import os

MONTHS_RO = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
             "septembrie", "octombrie", "noiembrie", "decembrie"]
SYMBOL = {"EUR": "€", "MDL": "MDL"}
FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")

LAB = {  # 1LAB CAM (frezare și sinterizare) rămâne sub numele Untila Dent Lab
    "name": os.environ.get("LAB_NAME", "Untila Dent Lab"),
    "address": os.environ.get("LAB_ADDRESS", "str. Hristo Botev 29, mun. Chișinău"),
    "phone": os.environ.get("LAB_PHONE", "+373 79 66 02 55"),
}
LAB_1LAB = {  # laboratorul 1LAB: brand separat
    "name": os.environ.get("LAB1_NAME", "1LAB"),
    "tagline": "Dental Laboratory",
    "address": os.environ.get("LAB1_ADDRESS", ""),
    "phone": os.environ.get("LAB1_PHONE", ""),
}


def lab_for(division):
    """Datele care apar în antetul rapoartelor: 1LAB pentru laborator, Untila Dent Lab pentru 1LAB CAM."""
    return LAB if division == "cam" else LAB_1LAB


def _contact(L, sep="<br/>"):
    parts = [x for x in (L.get("address"), L.get("phone")) if x]
    return sep.join(parts) if parts else "1lab.md"


def _logo_lines(L):
    if L.get("tagline"):
        return L["name"], L["tagline"]
    words = L["name"].split()
    return words[0], " ".join(words[1:])


def month_label(month):
    y, m = month.split("-")
    return f"{MONTHS_RO[int(m) - 1]} {y}"


def money(v, cur):
    s = f"{(v or 0):,.2f}".replace(",", " ")
    if s.endswith(".00"):
        s = s[:-3]
    return f"{s} {SYMBOL.get(cur, cur)}"


def moneys(d):
    return " + ".join(money(v, c) for c, v in sorted(d.items()) if v) or money(0, "MDL")


def filename(data, ext):
    import re
    import unicodedata
    name = unicodedata.normalize("NFKD", data["client"]["title"]).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "client"
    return f"Raport_{name}_{data['month']}.{ext}"


# --------------------------------------------------------------------------- PDF
_fonts_ok = False


def _fonts():
    global _fonts_ok
    if _fonts_ok:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont("DV", os.path.join(FONT_DIR, "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DVB", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf")))
    _fonts_ok = True


def build_pdf(data):
    L = data.get("lab") or LAB
    _fonts()
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, accent = colors.HexColor("#15181d"), colors.HexColor("#6b7280"), colors.HexColor("#d9dde3"), colors.HexColor("#0f766e")
    st = lambda name, **kw: ParagraphStyle(name, fontName=kw.pop("font", "DV"), textColor=kw.pop("color", ink), **kw)
    s_cell = st("cell", fontSize=8.5, leading=10.5)
    s_cell_r = st("cellr", fontSize=8.5, leading=10.5, alignment=TA_RIGHT)
    s_small = st("small", fontSize=8, leading=10, color=muted)
    s_small_r = st("smallr", fontSize=8.5, leading=11.5, color=muted, alignment=TA_RIGHT)
    s_h = st("h", fontSize=15, leading=19, font="DVB")
    s_h2 = st("h2", fontSize=10.5, leading=14, font="DVB")
    s_logo = st("logo", fontSize=22, leading=24, font="DVB", color=ink)
    s_logo2 = st("logo2", fontSize=7.5, leading=9, color=muted)

    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm,
                            bottomMargin=14 * mm, title=f"Raport {data['client']['title']} — {data['month_label']}",
                            author=L["name"])
    W = page[0] - 28 * mm

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("DV", 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(14 * mm, 8 * mm, f"{L['name']} · raport generat {data['generated']} · 1lab.md")
        canvas.drawRightString(page[0] - 14 * mm, 8 * mm, f"Pagina {canvas.getPageNumber()}")
        canvas.restoreState()

    story = []
    # Antet: laboratorul (stânga) și datele de contact (dreapta)
    lab_name = list(_logo_lines(L))
    logo = [Paragraph(lab_name[0].upper(), s_logo),
            Paragraph(lab_name[1].upper() or "&nbsp;", s_logo2)]
    head = Table([[logo, Paragraph(_contact(L), s_small_r)]], colWidths=[W * 0.6, W * 0.4])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("LINEBELOW", (0, 0), (-1, 0), 1.2, accent), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [head, Spacer(1, 8 * mm)]

    c = data["client"]
    client_lines = [f"<font name='DVB'>{_esc(c['title'])}</font>"]
    if c["clinic"] and c["doctor"] != c["title"]:
        client_lines.append(f"Doctor: {_esc(c['doctor'])}")
    contact = " · ".join(x for x in (c.get("phone"), c.get("email")) if x)
    if contact:
        client_lines.append(_esc(contact))
    info = Table([[[Paragraph(f"Raport lucrări — {data['month_label']}", s_h),
                    Paragraph(f"Perioada {data['period']} · {len(data['rows'])} lucrări", s_small)],
                   [Paragraph("CLIENT", s_small), Paragraph("<br/>".join(client_lines), st("cl", fontSize=10, leading=13.5))]]],
                 colWidths=[W * 0.6, W * 0.4])
    info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [info, Spacer(1, 6 * mm)]

    # Tabelul lucrărilor
    teeth = any(r["teeth"] for r in data["rows"])  # coloana „Dinți” doar dacă e completată undeva
    hdr = ["Nr.", "Data", "Cod caz", "Pacient", "Lucrare", "Dinți", "Cant.", "Preț unitar", "Total"]
    rows = [[Paragraph(h, st("th", fontSize=8, leading=10, font="DVB", color=muted,
                             alignment=TA_RIGHT if i >= 6 else 0)) for i, h in enumerate(hdr)]]
    for r in data["rows"]:
        work = _esc(r["work"]) + (f" <font color='#6b7280'>· {r['variant']}</font>" if r["variant"] else "")
        rows.append([Paragraph(str(r["nr"]), s_cell), Paragraph(r["date"], s_cell), Paragraph(_esc(r["code"]), s_cell),
                     Paragraph(_esc(r["patient"]), s_cell), Paragraph(work, s_cell), Paragraph(_esc(r["teeth"] or "—"), s_cell),
                     Paragraph(f"{r['qty']:g}", s_cell_r), Paragraph(money(r["unit_price"], r["currency"]), s_cell_r),
                     Paragraph(money(r["total"], r["currency"]), s_cell_r)])
    if len(rows) == 1:
        rows.append([Paragraph("Nicio lucrare finalizată în această perioadă.", s_small)] + [""] * 8)
        teeth = True
    fr = [0.04, 0.08, 0.11, 0.12, 0.33, 0.09, 0.05, 0.09, 0.09]
    if not teeth:
        rows = [r[:5] + r[6:] for r in rows]
        fr = [0.04, 0.08, 0.11, 0.19, 0.35, 0.05, 0.09, 0.09]
    t = Table(rows, colWidths=[W * f for f in fr], repeatRows=1)
    style = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ink),
             ("LINEBELOW", (0, 1), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 3),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if len(data["rows"]) == 0:
        style.append(("SPAN", (0, 1), (-1, 1)))
    t.setStyle(TableStyle(style))
    story += [t, Spacer(1, 6 * mm)]

    # Rezumat pe tip de lucrare + totaluri
    if data["summary"]:
        srows = [[Paragraph(h, st("sh", fontSize=8, leading=10, font="DVB", color=muted, alignment=TA_RIGHT if i else 0))
                  for i, h in enumerate(["Tip lucrare", "Cantitate", "Preț", "Total"])]]
        for s in data["summary"]:
            work = _esc(s["work"]) + (f" <font color='#6b7280'>· {s['variant']}</font>" if s["variant"] else "")
            srows.append([Paragraph(work, s_cell), Paragraph(f"{s['qty']:g}", s_cell_r),
                          Paragraph(money(s["unit_price"], s["currency"]), s_cell_r),
                          Paragraph(money(s["total"], s["currency"]), s_cell_r)])
        bold_r = st("br", fontSize=10, leading=13, font="DVB", alignment=TA_RIGHT)
        tot = sorted((c, v) for c, v in data["totals"].items() if v) or [("MDL", 0)]
        for cur, v in tot:
            lbl = "Total" if len(tot) == 1 else f"Total {cur}"
            srows.append([Paragraph(lbl, st("bt", fontSize=10, leading=13, font="DVB")), "", "", Paragraph(money(v, cur), bold_r)])
        if data.get("total_mdl") is not None:
            srows.append([Paragraph(f"Total general în MDL (curs 1 € = {data['rate']:g} MDL)", s_cell), "", "",
                          Paragraph(money(data["total_mdl"], "MDL"), bold_r)])
        sw = [0.47, 0.13, 0.14, 0.26]
        stbl = Table(srows, colWidths=[W * 0.62 * f for f in sw])
        ss = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ink),
              ("LINEBELOW", (0, 1), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 4),
              ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        n_tot = len(tot) + (1 if data.get("total_mdl") is not None else 0)
        ss += [("LINEABOVE", (0, -n_tot), (-1, -n_tot), 1, ink), ("BACKGROUND", (0, -n_tot), (-1, -1), colors.HexColor("#f2f4f7"))]
        stbl.setStyle(TableStyle(ss))
        stbl.hAlign = "LEFT"
        story.append(KeepTogether([Paragraph("Rezumat pe tipuri de lucrări", s_h2), Spacer(1, 2 * mm), stbl]))

    if data.get("note"):
        story += [Spacer(1, 6 * mm), KeepTogether([Paragraph("Notă", s_h2), Spacer(1, 1.5 * mm),
                  Paragraph(_esc(data["note"]).replace("\n", "<br/>"), st("note", fontSize=9.5, leading=13))])]

    if data.get("show_balance"):
        bal = [[Paragraph("Achitat în această perioadă", s_cell), Paragraph(moneys(data["paid"]), s_cell_r)],
               [Paragraph("Sold total de achitat (la zi)", st("b2", fontSize=9, leading=11, font="DVB")),
                Paragraph(moneys({k: v for k, v in data["balance"].items() if v > 0}) if any(v > 0 for v in data["balance"].values()) else "achitat integral",
                          st("b3", fontSize=9, leading=11, font="DVB", alignment=TA_RIGHT))]]
        bt = Table(bal, colWidths=[W * 0.62 * 0.6, W * 0.62 * 0.4])
        bt.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 4),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        bt.hAlign = "LEFT"
        story += [Spacer(1, 6 * mm), KeepTogether([Paragraph("Situația plăților", s_h2), Spacer(1, 2 * mm), bt])]

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def _esc(s):
    return (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- Excel
def build_xlsx(data):
    L = data.get("lab") or LAB
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = data["month"]
    bold = Font(bold=True)
    thin = Side(style="thin", color="D9DDE3")
    grey = PatternFill("solid", fgColor="F2F4F7")
    num = {"EUR": '#,##0.00 "€"', "MDL": '#,##0.00 "MDL"'}

    ws["A1"] = L["name"]
    ws["A1"].font = Font(bold=True, size=16)
    ws["G1"] = _contact(L, " · ")
    ws["A2"] = f"Raport lucrări — {data['month_label']}"
    ws["A2"].font = Font(bold=True, size=13)
    ws["A3"] = f"Client: {data['client']['title']}" + (
        f" (doctor {data['client']['doctor']})" if data["client"]["clinic"] and data["client"]["doctor"] != data["client"]["title"] else "")
    ws["A4"] = f"Perioada {data['period']}"

    hdr = ["Nr.", "Data", "Cod caz", "Pacient", "Lucrare", "Variantă", "Dinți", "Cantitate", "Preț unitar", "Total", "Monedă"]
    r0 = 6
    for i, h in enumerate(hdr, 1):
        cell = ws.cell(r0, i, h)
        cell.font = bold
        cell.fill = grey
        cell.border = Border(bottom=Side(style="medium"))
    r = r0
    for row in data["rows"]:
        r += 1
        vals = [row["nr"], row["date"], row["code"], row["patient"], row["work"], row["variant"], row["teeth"],
                row["qty"], row["unit_price"], row["total"], row["currency"]]
        for i, v in enumerate(vals, 1):
            cell = ws.cell(r, i, v)
            cell.border = Border(bottom=thin)
        ws.cell(r, 9).number_format = num.get(row["currency"], "0.00")
        ws.cell(r, 10).number_format = num.get(row["currency"], "0.00")

    r += 2
    ws.cell(r, 1, "Rezumat pe tipuri de lucrări").font = Font(bold=True, size=12)
    r += 1
    for i, h in enumerate(["Tip lucrare", "", "", "", "", "Variantă", "", "Cantitate", "Preț", "Total", "Monedă"], 1):
        if h:
            c = ws.cell(r, i, h)
            c.font = bold
            c.fill = grey
    for s in data["summary"]:
        r += 1
        ws.cell(r, 1, s["work"])
        ws.cell(r, 6, s["variant"])
        ws.cell(r, 8, s["qty"])
        ws.cell(r, 9, s["unit_price"]).number_format = num.get(s["currency"], "0.00")
        ws.cell(r, 10, s["total"]).number_format = num.get(s["currency"], "0.00")
        ws.cell(r, 11, s["currency"])
    for cur, v in sorted(data["totals"].items()):
        r += 1
        ws.cell(r, 1, f"Total {cur}").font = bold
        c = ws.cell(r, 10, v)
        c.font = bold
        c.number_format = num.get(cur, "0.00")
        ws.cell(r, 11, cur)
    if data.get("total_mdl") is not None:
        r += 1
        ws.cell(r, 1, f"Total general în MDL (curs 1 € = {data['rate']:g} MDL)").font = bold
        c = ws.cell(r, 10, data["total_mdl"])
        c.font = bold
        c.number_format = num["MDL"]
    if data.get("note"):
        r += 2
        ws.cell(r, 1, "Notă").font = bold
        r += 1
        ws.cell(r, 1, data["note"]).alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        ws.row_dimensions[r].height = 15 * (1 + data["note"].count("\n") + len(data["note"]) // 120)
    if data.get("show_balance"):
        r += 2
        ws.cell(r, 1, "Achitat în această perioadă").font = bold
        ws.cell(r, 10, moneys(data["paid"]))
        r += 1
        ws.cell(r, 1, "Sold total de achitat (la zi)").font = bold
        ws.cell(r, 10, moneys({k: v for k, v in data["balance"].items() if v > 0}) or "achitat integral")

    widths = [6, 11, 14, 14, 46, 9, 12, 10, 13, 14, 8]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(r0 + 1, 1)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToHeight = 0
    for row in ws.iter_rows(min_row=r0 + 1):
        for c in row:
            c.alignment = Alignment(vertical="center", wrap_text=c.column == 5)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# --------------------------------------------------------------------------- Listă pentru contabilitate
def build_accounting_pdf(a):
    L = a.get("lab") or LAB
    _fonts()
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, accent = colors.HexColor("#15181d"), colors.HexColor("#6b7280"), colors.HexColor("#d9dde3"), colors.HexColor("#0f766e")
    st = lambda name, **kw: ParagraphStyle(name, fontName=kw.pop("font", "DV"), textColor=kw.pop("color", ink), **kw)
    s_cell, s_cell_r = st("c", fontSize=8.5, leading=11), st("cr", fontSize=8.5, leading=11, alignment=TA_RIGHT)
    s_b, s_b_r = st("b", fontSize=9, leading=12, font="DVB"), st("br", fontSize=9, leading=12, font="DVB", alignment=TA_RIGHT)
    s_small = st("s", fontSize=7.5, leading=9.5, color=muted)
    s_th = lambda r=False: st("th", fontSize=7.5, leading=9.5, font="DVB", color=muted, alignment=TA_RIGHT if r else 0)
    s_h = st("h", fontSize=15, leading=19, font="DVB")
    s_h2 = st("h2", fontSize=11, leading=14, font="DVB", color=accent)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=13 * mm, bottomMargin=15 * mm,
                            title=f"Listă pentru contabilitate — {a['label']}", author=L["name"])
    W = A4[0] - 30 * mm

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("DV", 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(15 * mm, 8 * mm, f"{L['name']} · listă generată {a['generated']} · 1lab.md")
        canvas.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Pagina {canvas.getPageNumber()}")
        canvas.restoreState()

    base = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ink),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    story = []
    head = Table([[[Paragraph(L["name"], st("ln", fontSize=13, leading=16, font="DVB")),
                    Paragraph(_contact(L, " · "), s_small)],
                   Paragraph(f"Generat {a['generated']}", st("g", fontSize=8, leading=10, color=muted, alignment=TA_RIGHT))]],
                 colWidths=[W * 0.65, W * 0.35])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("LINEBELOW", (0, 0), (-1, 0), 1.2, accent), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [head, Spacer(1, 6 * mm), Paragraph("Listă pentru contabilitate", s_h),
              Paragraph(f"Rapoarte de lucrări din perioada {a['period']} · {len(a['items'])} clienți", s_small), Spacer(1, 6 * mm)]

    # Rezumat
    srows = [[Paragraph("Modalitate", s_th()), Paragraph("Clienți", s_th(True)), Paragraph("Total", s_th(True))]]
    grand = {}
    for m, label in a["methods"]:
        if a["groups"][m]:
            srows.append([Paragraph(label, s_cell), Paragraph(str(len({r["doctor_id"] for r in a["groups"][m]})), s_cell_r),
                          Paragraph(moneys(a["totals"][m]), s_cell_r)])
            for cur, v in a["totals"][m].items():
                grand[cur] = grand.get(cur, 0) + v
    srows.append([Paragraph("Total", s_b), Paragraph(str(len(a["items"])), s_b_r), Paragraph(moneys(grand), s_b_r)])
    t = Table(srows, colWidths=[W * 0.5, W * 0.15, W * 0.35])
    t.setStyle(TableStyle(base + [("LINEABOVE", (0, -1), (-1, -1), 1, ink), ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f2f4f7"))]))
    story += [t, Spacer(1, 8 * mm)]

    n_sec = 0
    for m, label in a["methods"]:
        rows = a["groups"][m]
        if not rows:
            continue
        n_sec += 1
        title = f"{n_sec}. " + ("De emis factură fiscală electronică" if m == "factura" else f"Încasări: {label.lower()}")
        trows = [[Paragraph("Nr.", s_th()), Paragraph("Client", s_th()), Paragraph("IDNO", s_th()),
                  Paragraph("Perioada", s_th()), Paragraph("Sumă", s_th(True))]]
        for i, r in enumerate(rows, 1):
            client = f"<font name='DVB'>{_esc(r['legal_name'])}</font>"
            if r["legal_name"] != r["client"]:
                client += f"<br/><font color='#6b7280'>{_esc(r['client'])}</font>"
            if m == "factura" and r["legal_address"]:
                client += f"<br/><font color='#6b7280'>{_esc(r['legal_address'])}</font>"
            if r["partial"]:
                client += f"<br/><font color='#6b7280'>parte din totalul raportului de {moneys(r['totals'])}</font>"
            if m == "factura" and r["missing_data"]:
                client += "<br/><font color='#b42318'>lipsesc datele de facturare (denumire / IDNO)</font>"
            trows.append([Paragraph(str(i), s_cell), Paragraph(client, s_cell), Paragraph(_esc(r["idno"] or "—"), s_cell),
                          Paragraph(r["period"], s_cell), Paragraph(moneys(r["amounts"]).replace(" + ", "<br/>"), s_b_r)])
        trows.append([Paragraph("Total", s_b), "", "", "", Paragraph(moneys(a["totals"][m]).replace(" + ", "<br/>"), s_b_r)])
        t = Table(trows, colWidths=[W * f for f in (0.05, 0.39, 0.17, 0.21, 0.18)], repeatRows=1)
        t.setStyle(TableStyle(base + [("SPAN", (0, -1), (3, -1)), ("LINEABOVE", (0, -1), (-1, -1), 1, ink), ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f2f4f7"))]))
        story += [KeepTogether([Paragraph(title, s_h2), Spacer(1, 2 * mm), t]), Spacer(1, 7 * mm)]

        if m == "factura":  # detaliile lucrărilor, pentru completarea facturii
            for r in rows:
                det = [[Paragraph("Tip lucrare", s_th()), Paragraph("Cant.", s_th(True)), Paragraph("Preț", s_th(True)),
                        Paragraph("Total", s_th(True))]]
                for s in r["summary"]:
                    w = _esc(s["work"]) + (f" <font color='#6b7280'>· {s['variant']}</font>" if s["variant"] else "")
                    det.append([Paragraph(w, s_cell), Paragraph(f"{s['qty']:g}", s_cell_r),
                                Paragraph(money(s["unit_price"], s["currency"]), s_cell_r), Paragraph(money(s["total"], s["currency"]), s_cell_r)])
                dt = Table(det, colWidths=[W * f for f in (0.58, 0.1, 0.14, 0.18)], repeatRows=1)
                dt.setStyle(TableStyle(base))
                hdr = f"Detalii lucrări · {_esc(r['legal_name'])} · {r['period']}"
                if r["partial"]:
                    hdr += f" · pe factură: {moneys(r['amounts'])} (din {moneys(r['totals'])})"
                story += [KeepTogether([Paragraph(hdr, s_b), Spacer(1, 1.5 * mm), dt]), Spacer(1, 5 * mm)]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


# --------------------------------------------------------------------------- Salarizare tehnicieni
def salary_filename(d, ext):
    import re
    import unicodedata
    name = unicodedata.normalize("NFKD", d["tech"]["name"]).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "tehnician"
    return f"Manopere_{name}_{d['key']}.{ext}"


def build_salary_pdf(d):
    L = d.get("lab") or LAB
    _fonts()
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, accent = colors.HexColor("#15181d"), colors.HexColor("#6b7280"), colors.HexColor("#d9dde3"), colors.HexColor("#0f766e")
    st = lambda name, **kw: ParagraphStyle(name, fontName=kw.pop("font", "DV"), textColor=kw.pop("color", ink), **kw)
    s_cell, s_cell_r = st("c", fontSize=8.5, leading=10.5), st("cr", fontSize=8.5, leading=10.5, alignment=TA_RIGHT)
    s_small, s_small_r = st("s", fontSize=8, leading=10, color=muted), st("sr", fontSize=8.5, leading=11.5, color=muted, alignment=TA_RIGHT)
    s_th = lambda r=False: st("th", fontSize=8, leading=10, font="DVB", color=muted, alignment=TA_RIGHT if r else 0)
    s_h, s_h2 = st("h", fontSize=15, leading=19, font="DVB"), st("h2", fontSize=10.5, leading=14, font="DVB")
    s_b, s_b_r = st("b", fontSize=10, leading=13, font="DVB"), st("br", fontSize=10, leading=13, font="DVB", alignment=TA_RIGHT)

    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=14 * mm,
                            title=f"Manopere {d['tech']['name']} — {d['label']}", author=L["name"])
    W = page[0] - 28 * mm

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("DV", 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(14 * mm, 8 * mm, f"{L['name']} · raport generat {d['generated']} · 1lab.md")
        canvas.drawRightString(page[0] - 14 * mm, 8 * mm, f"Pagina {canvas.getPageNumber()}")
        canvas.restoreState()

    lab_name = list(_logo_lines(L))
    head = Table([[[Paragraph(lab_name[0].upper(), st("lg", fontSize=22, leading=24, font="DVB")),
                    Paragraph(lab_name[1].upper() or "&nbsp;", st("lg2", fontSize=7.5, leading=9, color=muted))],
                   Paragraph(_contact(L), s_small_r)]], colWidths=[W * 0.6, W * 0.4])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("LINEBELOW", (0, 0), (-1, 0), 1.2, accent), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    n_cases = len({r["code"] for r in d["rows"]})
    info = Table([[[Paragraph(f"Raport manopere — {d['label']}", s_h),
                    Paragraph(f"Perioada {d['period']} · {len(d['rows'])} manopere · {n_cases} cazuri", s_small)],
                   [Paragraph("TEHNICIAN", s_small), Paragraph(f"<font name='DVB'>{_esc(d['tech']['name'])}</font>", st("tn", fontSize=11, leading=14))]]],
                 colWidths=[W * 0.6, W * 0.4])
    info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story = [head, Spacer(1, 8 * mm), info, Spacer(1, 6 * mm)]

    hdr = ["#", "Data", "Cod caz", "Pacient", "Clinică", "Manoperă", "Dinți", "Buc", "Tarif", "Sumă"]
    rows = [[Paragraph(h, s_th(i >= 7)) for i, h in enumerate(hdr)]]
    for r in d["rows"]:
        rows.append([Paragraph(str(r["nr"]), s_cell), Paragraph(r["date"], s_cell), Paragraph(_esc(r["code"]), s_cell),
                     Paragraph(_esc(r["patient"]), s_cell), Paragraph(_esc(r["client"]), s_cell), Paragraph(_esc(r["work"]), s_cell),
                     Paragraph(_esc(r["teeth"] or "—"), s_cell), Paragraph(f"{r['qty']:g}", s_cell_r),
                     Paragraph(money(r["rate"], r["currency"]), s_cell_r), Paragraph(money(r["total"], r["currency"]), s_cell_r)])
    if not d["rows"]:
        rows.append([Paragraph("Nicio manoperă înregistrată în această perioadă.", s_small)] + [""] * 9)
    tot = sorted((c, v) for c, v in d["totals"].items() if v) or [("MDL", 0)]
    for cur, v in tot:
        rows.append([Paragraph("Total de plată" + (f" {cur}" if len(tot) > 1 else ""), s_b)] + [""] * 8 + [Paragraph(money(v, cur), s_b_r)])
    fr = [0.03, 0.08, 0.1, 0.08, 0.13, 0.285, 0.1, 0.045, 0.07, 0.08]
    t = Table(rows, colWidths=[W * f for f in fr], repeatRows=1)
    n_tot = len(tot)
    style = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ink),
             ("LINEBELOW", (0, 1), (-1, -1 - n_tot), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
             ("LINEABOVE", (0, -n_tot), (-1, -n_tot), 1, ink), ("BACKGROUND", (0, -n_tot), (-1, -1), colors.HexColor("#f2f4f7"))]
    for i in range(n_tot):
        style.append(("SPAN", (0, -1 - i), (8, -1 - i)))
    if not d["rows"]:
        style.append(("SPAN", (0, 1), (-1, 1)))
    t.setStyle(TableStyle(style))
    story += [t, Spacer(1, 7 * mm)]

    if d["summary"]:
        srows = [[Paragraph(h, s_th(i > 0)) for i, h in enumerate(["Manoperă", "Cantitate", "Tarif", "Total"])]]
        for s in d["summary"]:
            srows.append([Paragraph(_esc(s["work"]), s_cell), Paragraph(f"{s['qty']:g}", s_cell_r),
                          Paragraph(money(s["rate"], s["currency"]), s_cell_r), Paragraph(money(s["total"], s["currency"]), s_cell_r)])
        stbl = Table(srows, colWidths=[W * 0.62 * f for f in (0.52, 0.14, 0.15, 0.19)])
        stbl.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, ink), ("LINEBELOW", (0, 1), (-1, -1), 0.4, line),
                                  ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        stbl.hAlign = "LEFT"
        story.append(KeepTogether([Paragraph("Rezumat pe manopere", s_h2), Spacer(1, 2 * mm), stbl]))
    if d.get("note"):
        story += [Spacer(1, 5 * mm), KeepTogether([Paragraph("Notă", s_h2), Spacer(1, 1.5 * mm),
                  Paragraph(_esc(d["note"]).replace("\n", "<br/>"), st("note", fontSize=9.5, leading=13))])]
    story += [Spacer(1, 14 * mm), Table([[Paragraph("Semnătura tehnicianului: ____________________", s_small),
                                          Paragraph("Aprobat: ____________________", s_small_r)]], colWidths=[W * 0.5, W * 0.5])]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def build_salary_xlsx(d):
    L = d.get("lab") or LAB
    from openpyxl import Workbook
    from openpyxl.styles import Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Manopere"
    bold, thin, grey = Font(bold=True), Side(style="thin", color="D9DDE3"), PatternFill("solid", fgColor="F2F4F7")
    num = {"EUR": '#,##0.00 "€"', "MDL": '#,##0.00 "MDL"'}
    ws["A1"] = L["name"]
    ws["A1"].font = Font(bold=True, size=16)
    ws["A2"] = f"Raport manopere — {d['label']}"
    ws["A2"].font = Font(bold=True, size=13)
    ws["A3"] = f"Tehnician: {d['tech']['name']}"
    ws["A4"] = f"Perioada {d['period']}"
    hdr = ["Nr.", "Data", "Cod caz", "Pacient", "Clinică", "Manoperă", "Dinți", "Cantitate", "Tarif", "Sumă", "Monedă"]
    r = 6
    for i, h in enumerate(hdr, 1):
        c = ws.cell(r, i, h)
        c.font, c.fill, c.border = bold, grey, Border(bottom=Side(style="medium"))
    for row in d["rows"]:
        r += 1
        for i, v in enumerate([row["nr"], row["date"], row["code"], row["patient"], row["client"], row["work"], row["teeth"],
                               row["qty"], row["rate"], row["total"], row["currency"]], 1):
            ws.cell(r, i, v).border = Border(bottom=thin)
        ws.cell(r, 9).number_format = ws.cell(r, 10).number_format = num.get(row["currency"], "0.00")
    for cur, v in sorted(d["totals"].items()) or [("MDL", 0)]:
        r += 1
        ws.cell(r, 1, "Total de plată" + (f" {cur}" if len(d["totals"]) > 1 else "")).font = bold
        c = ws.cell(r, 10, round(v, 2))
        c.font, c.number_format = bold, num.get(cur, "0.00")
        for i in range(1, 12):
            ws.cell(r, i).fill = grey
    r += 2
    ws.cell(r, 1, "Rezumat pe manopere").font = Font(bold=True, size=12)
    r += 1
    for i, h in ((1, "Manoperă"), (8, "Cantitate"), (9, "Tarif"), (10, "Total")):
        c = ws.cell(r, i, h)
        c.font, c.fill = bold, grey
    for s in d["summary"]:
        r += 1
        ws.cell(r, 1, s["work"])
        ws.cell(r, 8, s["qty"])
        ws.cell(r, 9, s["rate"]).number_format = num.get(s["currency"], "0.00")
        ws.cell(r, 10, round(s["total"], 2)).number_format = num.get(s["currency"], "0.00")
    if d.get("note"):
        r += 2
        ws.cell(r, 1, "Notă").font = bold
        ws.cell(r + 1, 1, d["note"])
    for col, w in zip("ABCDEFGHIJK", (5, 11, 14, 12, 24, 44, 22, 10, 13, 14, 8)):
        ws.column_dimensions[col].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
