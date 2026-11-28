"""Date demo pentru testare. Nu rula în producție."""
import os
import uuid
from datetime import date, timedelta

from werkzeug.security import generate_password_hash


def seed(db, init_db, upload_dir):
    import shutil
    import tempfile
    import demo_models as dm

    cbct_cache = os.path.join(tempfile.gettempdir(), "1lab_demo_cbct.zip")

    def copy_cbct(path):
        if not os.path.exists(cbct_cache):
            dm.make_cbct_zip(cbct_cache)
        shutil.copyfile(cbct_cache, path)

    init_db()
    pw = generate_password_hash(os.environ.get("DEMO_PASSWORD", "demo1234"))
    users = [
        ("admin@1lab.md", "Administrator Untiladent", "admin", "Untiladent Lab", ""),
        ("tehnician@1lab.md", "Ion Rusu", "tech", "Untiladent Lab", ""),
        ("tehnician2@1lab.md", "Mihai Ceban", "tech", "Untiladent Lab", ""),
        ("doctor@1lab.md", "Dr. Alexandra Verdes", "doctor", "Alexandra Dental Clinic", "079000000"),
        ("doctor2@1lab.md", "Dr. Victor Popa", "doctor", "Dental Art Chișinău", "069000000"),
    ]
    ids = {}
    for email, name, role, clinic, phone in users:
        cur = db.execute("INSERT OR IGNORE INTO users (email,name,role,clinic,phone,password_hash) VALUES (?,?,?,?,?,?)",
                         (email, name, role, clinic, phone, pw))
        ids[email] = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]

    prices = [("Coroană zirconiu monolit", "dinte", 1400), ("Coroană zirconiu stratificat", "dinte", 1900),
              ("Fațetă e.max", "dinte", 2200), ("Coroană pe implant (zirconiu)", "dinte", 2400),
              ("Proteză totală acrilică", "arcadă", 3500), ("Gutieră chirurgicală", "bucată", 900),
              ("Wax-up digital", "dinte", 300), ("Model printat 3D", "bucată", 250)]
    if not db.execute("SELECT COUNT(*) FROM work_types").fetchone()[0]:
        db.executemany("INSERT INTO work_types (name, unit, price) VALUES (?,?,?)", prices)
    wt = {r[1]: (r[0], r[2]) for r in db.execute("SELECT id, name, price FROM work_types")}

    if db.execute("SELECT COUNT(*) FROM cases").fetchone()[0]:
        db.commit()
        return
    t = date.today()
    y = t.year
    cases = [
        ("P-0412", "Coroană zirconiu monolit", 2, "36, 37", "A2", "aprobare", "tehnician@1lab.md", "doctor@1lab.md", 3,
         "Spațiu ocluzal redus pe 37, vă rog verificați."),
        ("P-0418", "Fațetă e.max", 6, "13-23", "BL2", "design", "tehnician@1lab.md", "doctor@1lab.md", 7,
         "Pacienta dorește un zâmbet natural, fără opacitate excesivă."),
        ("P-0420", "Coroană pe implant (zirconiu)", 1, "46", "A3", "nou", None, "doctor@1lab.md", 10,
         "Implant Straumann BLT RC, scan body inclus."),
        ("V-1102", "Proteză totală acrilică", 1, "maxilar", "A3", "productie", "tehnician2@1lab.md", "doctor2@1lab.md", 5, ""),
        ("V-1099", "Coroană zirconiu stratificat", 3, "11, 21, 22", "A1", "livrat", "tehnician2@1lab.md", "doctor2@1lab.md", -6, ""),
        ("P-0399", "Gutieră chirurgicală", 1, "-", "-", "gata", "tehnician@1lab.md", "doctor@1lab.md", -1,
         "CBCT atașat, ghid pentru 2 implanturi."),
        ("V-1110", "Wax-up digital", 4, "12-22", "-", "corecturi", "tehnician@1lab.md", "doctor2@1lab.md", 2,
         "Alungiți incisivii centrali cu 1 mm."),
    ]
    for n, (pat, work, qty, teeth, shade, status, tech, doc, due, notes) in enumerate(cases, 1):
        wid, price = wt[work]
        cur = db.execute("""INSERT INTO cases (code, doctor_id, tech_id, patient_code, work_type_id, teeth, shade, quantity,
                            due_date, notes, status, price_total) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (f"1L-{y}-{n:04d}", ids[doc], ids[tech] if tech else None, pat, wid, teeth, shade, qty,
                          (t + timedelta(days=due)).isoformat(), notes, status, price * qty))
        cid = cur.lastrowid
        db.execute("INSERT INTO events (case_id, user_id, action) VALUES (?,?,?)", (cid, ids[doc], "Caz creat"))
        folder = upload_dir(cid)
        os.makedirs(folder, exist_ok=True)

        def add_file(kind, filename, maker, uploader):
            stored = uuid.uuid4().hex + os.path.splitext(filename)[1]
            path = os.path.join(folder, stored)
            maker(path)
            db.execute("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
                       (cid, uploader, kind, filename, stored, os.path.getsize(path)))

        if n == 1:  # coroane 36, 37: scanare cu bonturi + CBCT + designul laboratorului
            add_file("scan", "scanare_arcada_inferioara.ply", lambda p: dm.make_scan(p, prepared=("36", "37")), ids[doc])
            add_file("cbct", "CBCT_mandibula.zip", lambda p: copy_cbct(p), ids[doc])
            add_file("design", "coroane_36_37_v1.stl", lambda p: dm.make_crowns(p, ("36", "37")), ids[tech])
            db.execute("INSERT INTO comments (case_id, user_id, body) VALUES (?,?,?)",
                       (cid, ids[tech], "Am încărcat designul v1. Pe 37 am redus grosimea ocluzală la 0,8 mm, zirconiul permite. Așteptăm aprobarea."))
            db.execute("INSERT INTO events (case_id, user_id, action) VALUES (?,?,?)",
                       (cid, ids[tech], "Status: Design în lucru → Așteaptă aprobarea doctorului"))
        elif n == 2:
            add_file("scan", "scanare_inferioara.ply", lambda p: dm.make_scan(p), ids[doc])
        elif n == 6:  # gutieră chirurgicală: are nevoie de CBCT
            add_file("cbct", "CBCT_planificare_implant.zip", lambda p: copy_cbct(p), ids[doc])
            add_file("scan", "scanare_inferioara.ply", lambda p: dm.make_scan(p), ids[doc])

    db.executemany("INSERT INTO stock_items (name, unit, qty, min_qty) VALUES (?,?,?,?)", [
        ("Disc zirconiu 98×14 A2", "buc", 6, 3), ("Disc zirconiu 98×18 multilayer", "buc", 2, 3),
        ("Bloc e.max CAD LT", "buc", 18, 10), ("Rășină print model (1 L)", "flacon", 1, 2),
        ("Acrilat termopolimerizabil", "kg", 4, 1)])
    db.executemany("INSERT INTO payments (doctor_id, amount, paid_on, method, note) VALUES (?,?,?,?,?)", [
        (ids["doctor2@1lab.md"], 4000, (t - timedelta(days=3)).isoformat(), "Transfer", "Avans"),
        (ids["doctor@1lab.md"], 900, (t - timedelta(days=1)).isoformat(), "Numerar", "")])
    db.executemany("INSERT INTO expenses (amount, spent_on, category, note) VALUES (?,?,?,?)", [
        (6800, (t - timedelta(days=4)).isoformat(), "Materiale", "Discuri zirconiu"),
        (1200, (t - timedelta(days=2)).isoformat(), "Utilități", "Energie electrică")])
    db.commit()
