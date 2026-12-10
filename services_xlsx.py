"""Lista serviciilor (1LAB + 1LAB CAM) în Excel, de dat la contabilitate și de corectat denumirile;
același fișier, completat, se încarcă înapoi și se aplică după previzualizare."""
from io import BytesIO

COLS = ["ID", "Parte", "Categorie", "Denumire actuală", "Denumire nouă", "Unitate", "Preț", "Preț CAD", "Monedă",
        "Activ", "Etape", "Observații"]
EDIT = {"Categorie", "Denumire nouă", "Unitate", "Observații"}


def build(rows, steps_by_wt, div_names):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    info = wb.active
    info.title = "Cum se completează"
    lines = [
        ("Lista serviciilor 1LAB și 1LAB CAM", True),
        ("", False),
        ("• Fiecare parte are foaia ei: „1LAB” și „1LAB CAM”.", False),
        ("• Scrieți denumirea corectată în coloana galbenă „Denumire nouă”. Rândurile lăsate goale rămân neschimbate.", False),
        ("• Puteți corecta și „Categorie” și „Unitate” direct în celulele lor.", False),
        ("• Nu modificați coloana „ID” — după ea platforma recunoaște fiecare serviciu.", False),
        ("• Prețurile sunt doar informative aici; se schimbă din platformă, la „Listă de prețuri”.", False),
        ("• Coloana „Observații” e pentru contabilitate și nu se încarcă în platformă.", False),
        ("• Fișierul completat se încarcă înapoi în platformă: Listă de prețuri → „Încarcă Excel corectat”.", False),
    ]
    for i, (t, b) in enumerate(lines, 1):
        c = info.cell(row=i, column=1, value=t)
        c.font = Font(bold=b, size=14 if b else 11)
    info.column_dimensions["A"].width = 110
    thin = Side(style="thin", color="D0D5DD")
    head_fill = PatternFill("solid", fgColor="111418")
    edit_fill = PatternFill("solid", fgColor="FFF4CC")
    ro_font = Font(color="667085")
    widths = {"ID": 7, "Parte": 11, "Categorie": 22, "Denumire actuală": 46, "Denumire nouă": 46, "Unitate": 12, "Preț": 11,
              "Preț CAD": 11, "Monedă": 9, "Activ": 7, "Etape": 60, "Observații": 34}
    for div, dname in div_names.items():
        ws = wb.create_sheet(dname)
        ws.append(COLS)
        for j, h in enumerate(COLS, 1):
            c = ws.cell(row=1, column=j)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = edit_fill if h in ("Denumire nouă",) else head_fill
            if h == "Denumire nouă":
                c.font = Font(bold=True, color="111418")
            c.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(j)].width = widths[h]
        for r in [x for x in rows if x["division"] == div]:
            st = " → ".join(steps_by_wt.get(r["id"], []))
            ws.append([r["id"], dname, r["category"] or "", r["name"], "", r["unit"] or "", r["price"],
                       r["price_cad"] if div == "cam" else None, r["currency"], "da" if r["active"] else "nu", st, ""])
            i = ws.max_row
            for j, h in enumerate(COLS, 1):
                c = ws.cell(row=i, column=j)
                c.border = Border(top=thin, bottom=thin, left=thin, right=thin)
                c.alignment = Alignment(vertical="top", wrap_text=h in ("Denumire actuală", "Denumire nouă", "Etape", "Observații"))
                if h == "Denumire nouă":
                    c.fill = edit_fill
                elif h not in EDIT:
                    c.font = ro_font
                if h in ("Preț", "Preț CAD"):
                    c.number_format = "#,##0.00"
        ws.freeze_panes = "E2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLS))}{max(ws.max_row, 1)}"
        if div != "cam":
            ws.column_dimensions["H"].hidden = True
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def read(data):
    """Rândurile completate: [{id, category, unit, new_name}] din toate foile cu coloana „ID”."""
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(data), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets:
        rows = ws.iter_rows(values_only=True)
        head = next(rows, None)
        if not head or "ID" not in head or "Denumire nouă" not in head:
            continue
        ix = {h: k for k, h in enumerate(head) if h}
        for r in rows:
            try:
                wid = int(r[ix["ID"]])
            except (TypeError, ValueError):
                continue
            val = lambda h: (str(r[ix[h]]).strip() if h in ix and r[ix[h]] is not None else None)
            out.append(dict(id=wid, new_name=val("Denumire nouă") or "", category=val("Categorie"), unit=val("Unitate")))
    return out
