"""Lista oficială de prețuri UntilaDent Lab — colaborare cu laboratoare dentare (EUR).

Preț STL = clientul trimite designul gata (STL), laboratorul doar produce.
Preț CAD = laboratorul face și designul (CAD) și produce.
Unde lista are două valori într-o celulă (ex. 30/35), le-am separat în două lucrări distincte.
"""
CATEGORY = "Colaborare laboratoare"
CURRENCY = "EUR"

# (denumire, unitate, preț STL, preț CAD)
ITEMS = [
    ("Capă sinterizată metal (neprelucrată)", "element", 3.5, 7.0),
    ("Capă sinterizată metal (prelucrată)", "element", 4.0, 7.5),
    ("Zirconiu — capă", "element", 11.0, 15.0),
    ("Zirconiu Multilayer", "element", 15.0, 20.0),
    ("PMMA", "element", 5.0, 9.0),
    ("Titan frezat — bară", "bucată", 30.0, 50.0),
    ("Titan frezat — Toronto / platformă", "bucată", 35.0, 100.0),
    ("Scheletată arcada superioară (neprelucrată)", "arcadă", 55.0, 100.0),
    ("Scheletată arcada superioară (prelucrată)", "arcadă", 60.0, 105.0),
    ("Scheletată arcada inferioară (neprelucrată)", "arcadă", 45.0, 90.0),
    ("Scheletată arcada inferioară (prelucrată)", "arcadă", 50.0, 95.0),
    ("Litiu disilicat, Amber/Rosetta", "element", 40.0, 55.0),
    ("Model printat", "bucată", 10.0, 15.0),
    ("Gutieră frezată PMMA transparent (din STL)", "bucată", 50.0, None),
    ("Bară Thimble/Toronto, Cr-Co", "bucată", 60.0, None),
    ("Bară simplă, Cr-Co", "bucată", 25.0, 50.0),
    ("Bară cu pini, Cr-Co", "bucată", 30.0, 60.0),
]


def ensure(db):
    """O singură dată, la o instalare nouă: pune lista inițială de prețuri pentru laboratoare.
    După aceea lista e a voastră: lucrările redenumite sau șterse NU mai revin la repornirea serverului."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='pricelist_seeded'").fetchone():
        return 0
    db.execute("INSERT INTO app_meta (k, v) VALUES ('pricelist_seeded', '1')")
    if db.execute("SELECT 1 FROM work_types WHERE category=? LIMIT 1", (CATEGORY,)).fetchone():
        return 1   # lista există deja (instalare veche): nu mai adăugăm nimic
    added = 0
    for name, unit, stl, cad in ITEMS:
        if db.execute("SELECT 1 FROM work_types WHERE name=? AND category=?", (name, CATEGORY)).fetchone():
            continue
        db.execute("INSERT INTO work_types (name, unit, price, price_cad, currency, category) VALUES (?,?,?,?,?,?)",
                   (name, unit, stl, cad, CURRENCY, CATEGORY))
        added += 1
    return added
