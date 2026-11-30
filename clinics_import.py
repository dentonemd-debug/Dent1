"""Import al bazei de clinici din Excel (.xls) sau CSV (export KompData sau similar)."""
import csv
import io

# Coloana din fișier -> câmp în baza de date (după începutul denumirii coloanei)
TEXT_MAP = {
    "Denumirea companiei": "name", "IDNO": "idno", "Regiune": "region", "Localitate": "locality",
    "Adresa completă": "address", "Adresa juridică": "legal_address", "Telefoane": "phones",
    "Email": "emails", "Web": "web", "Conducători + contacte": "contacts", "Conducători": "leaders",
    "Anul fondării": "founded", "Program de lucru": "hours", "Mărci comerciale": "brands",
    "Activitate": "activity", "Forma de proprietate": "ownership", "Tip business": "size",
    "Fondatori": "founders", "KID": "kid",
}
NUM_MAP = {
    "Nr. angajați": "employees", "Nr. de filiale": "branches",
    "[f2_10=": "revenue", "[f2_180=": "net_profit", "[f1_430=": "total_assets", "[Cota de piață": "market_share",
}
FIELDS = ["name", "idno", "region", "locality", "address", "legal_address", "phones", "emails", "web",
          "leaders", "contacts", "founded", "employees", "branches", "hours", "brands", "activity",
          "ownership", "size", "revenue", "net_profit", "total_assets", "market_share", "founders"]


def _map_headers(headers):
    mapping = {}
    for i, h in enumerate(headers):
        h = str(h).strip()
        # „Conducători + contacte” trebuie verificat înaintea lui „Conducători”
        for prefix, field in sorted(TEXT_MAP.items(), key=lambda kv: -len(kv[0])):
            if h.startswith(prefix) and field not in mapping.values():
                mapping[i] = field
                break
        else:
            for prefix, field in NUM_MAP.items():
                if h.startswith(prefix) and field not in mapping.values():
                    mapping[i] = field
                    break
    return mapping


def _clean(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else str(v)
    return str(v).strip()


def _num(v):
    s = _clean(v).replace(" ", "").replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def read_rows(filename, data):
    """Întoarce o listă de dicționare cu câmpurile clinicii."""
    name = filename.lower()
    if name.endswith(".xls"):
        import xlrd
        sheet = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
        table = [sheet.row_values(r) for r in range(sheet.nrows)]
    elif name.endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        delim = ";" if text.count(";") > text.count(",") else ","
        table = list(csv.reader(io.StringIO(text), delimiter=delim))
    else:
        raise ValueError("Format nesuportat. Salvează fișierul ca .xls sau .csv.")
    if not table:
        return []
    mapping = _map_headers(table[0])
    if "name" not in mapping.values():
        raise ValueError("Nu am găsit coloana „Denumirea companiei”.")
    rows = []
    for raw in table[1:]:
        rec = {}
        for i, field in mapping.items():
            v = raw[i] if i < len(raw) else ""
            rec[field] = _num(v) if field in NUM_MAP.values() else _clean(v)
        if not rec.get("name"):
            continue
        for f in ("employees", "branches"):
            if rec.get(f) is not None:
                rec[f] = int(rec[f])
        rec["ext_key"] = rec.get("idno") or ("kid:" + rec["kid"] if rec.get("kid") else "name:" + rec["name"].lower())
        rows.append(rec)
    return rows


def upsert(db, rows, division="lab"):
    """Adaugă clinici noi și actualizează datele celor existente (păstrează statusul și notițele)."""
    added = updated = 0
    for r in rows:
        vals = [r.get(f) if r.get(f) is not None else (None if f in NUM_MAP.values() else "") for f in FIELDS]
        exists = db.execute("SELECT id FROM clinics WHERE ext_key=?", (r["ext_key"],)).fetchone()
        if exists:
            db.execute(f"UPDATE clinics SET {', '.join(f + '=?' for f in FIELDS)}, imported_at=datetime('now') WHERE id=?",
                       vals + [exists[0]])
            updated += 1
        else:
            db.execute(f"INSERT INTO clinics (ext_key, division, {', '.join(FIELDS)}) VALUES (?, ?, {', '.join('?' * len(FIELDS))})",
                       [r["ext_key"], division] + vals)
            added += 1
    db.commit()
    return added, updated
