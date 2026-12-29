"""1lab.md — platformă comună doctor ↔ laborator (1LAB și 1LAB CAM).

Rulare locală:
    pip install -r requirements.txt
    flask --app app init-db
    flask --app app create-admin
    flask --app app run --debug
"""
import csv
import io
import hashlib
import hmac
import json
import os
import re
import mimetypes
import secrets
import shutil
import random
import time
import uuid
import zipfile

import numpy as np
from datetime import date, datetime, timedelta, timezone
from functools import wraps

import click
from flask import (Flask, Response, abort, flash, g, has_request_context, redirect, render_template,
                   jsonify, request, send_file, send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import db as dbmod
import notify
import storage
import reports
import i18n_ru
import services_xlsx
from localtime import now_local, today_local, to_local
from markupsafe import Markup
from qrsvg import qr_svg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ON_VERCEL = bool(os.environ.get("VERCEL"))
DEMO_MODE = os.environ.get("DEMO_MODE", "1" if ON_VERCEL else "0") == "1"

# Fișierele statice stau în public/static (pe Vercel le servește CDN-ul direct)
app = Flask(__name__, static_folder=os.path.join(BASE_DIR, "public", "static"), static_url_path="/static")
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", "schimba-asta-in-productie"),
    # Pe Vercel singurul loc în care se poate scrie este /tmp (temporar!)
    DATA_DIR=os.environ.get("DATA_DIR", "/tmp/1lab-data" if ON_VERCEL else os.path.join(BASE_DIR, "data")),
    # Vercel acceptă maxim ~4.5 MB pe o cerere
    MAX_CONTENT_LENGTH=int(os.environ.get("MAX_UPLOAD_MB", "4" if ON_VERCEL else "2048")) * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
)

# --------------------------------------------------------------------------
# Constante
# --------------------------------------------------------------------------
ROLES = {"doctor": "Doctor", "tech": "Tehnician", "reception": "Recepție", "admin": "Administrator"}
STAFF_ROLES = ("tech", "reception", "admin")

# Cele două părți ale laboratorului. Clienții aparțin unei părți; echipa poate avea acces la una sau la ambele.
DIVISIONS = {
    "lab": dict(key="lab", name="1LAB", sub="lucrări cap-coadă", tag="DENTAL LABORATORY", prefix="1L",
                cases="Cazuri", my_cases="Cazurile mele", new="+ Lucrare nouă", case="caz",
                clients="Clinici (CRM)", client="Clinică", prod="Producție"),
    "cam": dict(key="cam", name="1LAB CAM", sub="frezare · sinterizare", tag="CAM CENTER", prefix="1C",
                cases="Comenzi", my_cases="Comenzile mele", new="+ Comandă nouă", case="comandă",
                clients="CRM", client="Client", prod="Coada de producție"),
}
INTERNAL_CLIENT_EMAIL = "intern@1lab.md"  # 1LAB ca client al lui 1LAB CAM (lucrările proprii trimise la frezat)

# Drepturile echipei. Fiecare angajat are drepturile implicite ale rolului; administratorul le poate schimba pe persoană.
PERMISSIONS = [
    ("Lucru zilnic", [
        ("case_create", "Introduce cazuri în numele doctorilor"),
        ("production", "Producție: etape, scanare QR, etichete, atribuire tehnician"),
        ("work_log", "Își înregistrează manoperele (pentru salariu)"),
        ("stock", "Stoc materiale"),
        ("cad", "1LAB CAD (suprapunere scanări)"),
        ("qc", "Control calitate final 1LAB (verifică lucrarea înainte de eliberare)"),
        ("qc_late", "Control calitate doar la lucrările cu termen depășit (închiderea din urmă, de la Control zilnic)"),
    ]),
    ("Clienți", [
        ("crm", "Clinici (CRM)"),
        ("contacts", "Contactele clienților (doar vizualizare: telefon, email)"),
        ("case_prices", "Vede și modifică prețul pe caz"),
        ("price_list", "Listă de prețuri și prețuri pe client"),
    ]),
    ("Bani", [
        ("dashboard", "Panou cu cifrele laboratorului"),
        ("finance", "Finanțe: încasări și cheltuieli"),
        ("reports", "Rapoarte pentru clienți"),
        ("accounting", "Contabilitate și export date"),
        ("salaries", "Salarizare, manopere și tarife"),
    ]),
    ("Setări", [
        ("users", "Utilizatori (clienți și echipă)"),
        ("notifications", "Jurnalul de notificări"),
    ]),
]
PERM_KEYS = [k for _, items in PERMISSIONS for k, _ in items]
PERM_LABEL = {k: l for _, items in PERMISSIONS for k, l in items}
OWNER_ONLY_PERMS = {"salaries", "reports", "finance", "dashboard", "accounting"}
ROLE_DEFAULT_PERMS = {
    "tech": ["production", "work_log", "stock"],
    "reception": ["case_create", "production", "crm"],
    "admin": [k for k in PERM_KEYS if k not in ("work_log", "cad", "qc")],  # qc: doar cui îl dă proprietarul (Dorin)  # 1LAB CAD doar cui îl dă proprietarul
    "doctor": [],
}

STATUSES = [
    ("nou", "Nou"),
    ("primit", "Primit în laborator"),
    ("design", "Design în lucru"),
    ("aprobare", "Așteaptă aprobarea doctorului"),
    ("corecturi", "Corecturi cerute"),
    ("productie", "În producție"),
    ("gata", "Gata"),
    ("livrat", "Livrat"),
    ("anulat", "Anulat"),
]
STATUS_LABEL = dict(STATUSES)
VARIANTS = {"cad": "Design + producție (CAD)", "stl": "Doar producție, din STL-ul clientului"}
BILLABLE = ("gata", "livrat")  # cazurile care intră în datoria clinicii

# Etapele interne ale laboratorului (panoul de producție + scanarea QR).
# Fiecare etapă corespunde unui status vizibil pentru doctor; etapele de producție apar la doctor ca „În producție”.
STAGES = [
    ("nou", "Nou", "nou"),
    ("primit", "Primit", "primit"),
    ("design", "Design (CAD)", "design"),
    ("aprobare", "Aprobare medic", "aprobare"),
    ("frezare", "Frezare / printare", "productie"),
    ("sinterizare", "Sinterizare", "productie"),
    ("finisare", "Ceramică / finisare", "productie"),
    ("control", "Control calitate", "productie"),
    ("gata", "Gata de livrare", "gata"),
    ("livrat", "Livrat", "livrat"),
]
STAGE_LABEL = {k: l for k, l, _ in STAGES}
STAGE_STATUS = {k: s for k, _, s in STAGES}
STAGE_KEYS = [k for k, _, _ in STAGES]
PROD_STAGES = ("frezare", "sinterizare", "finisare", "control")

# Fișa de comandă
VITA_SHADES = ["BL1", "BL2", "BL3", "BL4", "A1", "A2", "A3", "A3.5", "A4", "B1", "B2", "B3", "B4",
               "C1", "C2", "C3", "C4", "D2", "D3", "D4"]
PER_TOOTH = ("element", "dinte")  # unități la care cantitatea = numărul de dinți marcați
ITEM_COLORS = ["#2563eb", "#16a34a", "#9333ea", "#db2777", "#0891b2", "#ca8a04", "#475467", "#dc2626"]
IMPLANT_SYSTEMS = ["Straumann", "Nobel Biocare", "Osstem", "Megagen", "Dentium", "Neodent", "Alpha-Bio",
                   "MIS", "BioHorizons", "Zimmer Biomet", "Implantium", "Bredent", "Dentsply Astra"]
IMPLANT_CONNECTIONS = ["Multi-unit", "Ti-base", "Direct pe implant", "Abutment personalizat"]
IMPLANT_RETENTION = ["Înșurubat", "Cimentat"]
# Ce poate adăuga clinica pe parcurs, în același caz (probe, amprente noi, poze)
CASE_UPDATES = ["Probă machetă / wax-up", "Probă carcasă / schelet", "Probă dinți (try-in)", "Scanare / amprentă nouă",
                "Poze clinice", "Ajustări cerute", "Altele"]

FILE_KINDS = [
    ("scan", "Scanare intraorală"),
    ("foto", "Poze"),
    ("cbct", "CBCT / DICOM"),
    ("design", "Design (laborator)"),
    ("document", "Document / fișă"),
]
FILE_KIND_LABEL = dict(FILE_KINDS)
MODEL_EXT = {".stl", ".ply", ".obj"}
DICOM_EXT = {".dcm", ".dicom"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


# --------------------------------------------------------------------------
# Baza de date
# --------------------------------------------------------------------------
def db_path():
    return os.path.join(app.config["DATA_DIR"], "1lab.sqlite3")


def upload_dir(case_id=None):
    base = os.path.join(app.config["DATA_DIR"], "uploads")
    return os.path.join(base, str(case_id)) if case_id is not None else base


import threading
_db_local = threading.local()   # la Postgres: o conexiune păstrată pe fir de execuție, refolosită de la o cerere la alta


def get_db():
    if "db" not in g:
        if dbmod.IS_PG:
            conn = getattr(_db_local, "conn", None)
            if conn is not None and conn.usable:
                conn.reuse()
            else:
                conn = dbmod.connect(db_path())
                _db_local.conn = conn
            g.db = conn
        else:
            os.makedirs(app.config["DATA_DIR"], exist_ok=True)
            g.db = dbmod.connect(db_path())
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is None:
        return
    if dbmod.IS_PG and getattr(_db_local, "conn", None) is db:
        db.release()        # închide tranzacția deschisă; conexiunea rămâne pentru cererea următoare
    else:
        db.close()


def q(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def ex(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    if has_request_context():
        g._wrote = True
        # scanare intraorală nouă într-un caz: ghipsarea se poate sări automat (vezi scan_skip_ghips)
        if sql.lstrip().startswith("INSERT INTO files") and len(args) > 2 and args[2] == "scan":
            g.setdefault("_new_scans", {}).setdefault(args[0], []).append(cur.lastrowid)
    return cur.lastrowid


# ---------------------------------------------------------------- versiuni de date (cache fără citiri inutile din bază)
# data_ver se schimbă la orice modificare (POST sau scriere), cfg_ver doar când adminul schimbă setările (/admin…).
# Ecranul TV, notificările și listele de etape / tipuri de lucrări se recitesc din bază doar când versiunea s-a schimbat.
def data_versions():
    if "_vers" not in g:
        try:
            g._vers = {r["k"]: r["v"] for r in q("SELECT k, v FROM app_meta WHERE k IN ('data_ver','cfg_ver')")}
        except Exception:  # noqa: BLE001
            get_db().rollback()
            g._vers = {}
    return g._vers


def _bump(key):
    v = str(time.time_ns())
    db = get_db()
    db.execute("DELETE FROM app_meta WHERE k=?", (key,))
    db.execute("INSERT INTO app_meta (k, v) VALUES (?, ?)", (key, v))
    db.commit()


_CFG = {"ver": None, "t": 0.0, "d": {}}


def cfg_cached(name, loader):
    """Setări care se schimbă rar (etape, tipuri de lucrări, departamente…): păstrate în memorie până la cfg_ver nou.
    Doar la citire (GET); la salvări se citesc direct din bază, ca înainte."""
    if not _rc_ok():
        return loader()
    ver = data_versions().get("cfg_ver") or "0"
    if _CFG["ver"] != ver or time.time() - _CFG["t"] > 600:
        _CFG.update(ver=ver, t=time.time(), d={})
    d = _CFG["d"]
    if name not in d:
        d[name] = loader()
    return d[name]


_RESP = {}


def data_cached(key, maxage, build):
    """Răspunsuri cerute des (ecran TV, notificări): refolosite cât timp nimeni n-a modificat nimic (max. maxage s)."""
    ver = data_versions().get("data_ver") or "0"
    hit = _RESP.get(key)
    if hit and hit[0] == ver and time.time() - hit[1] < maxage:
        return hit[2]
    val = build()
    if len(_RESP) > 200:
        _RESP.clear()
    _RESP[key] = (ver, time.time(), val)
    return val


def init_db():
    with open(os.path.join(BASE_DIR, "schema.sql"), encoding="utf-8") as f:
        schema = f.read()
    if dbmod.IS_PG:
        get_db().executescript(dbmod.schema_to_pg(schema) + dbmod.PG_FUNCTIONS)
        get_db().commit()
    else:
        get_db().executescript(schema)
    os.makedirs(upload_dir(), exist_ok=True)


MIGRATIONS = {
    "inbox_files": [("link_url", "TEXT")],  # fișier descărcat dintr-un link din email (pentru vizualizare)
    "machines": [("pool", "TEXT NOT NULL DEFAULT ''")],
    "sep_jobs": [("params", "TEXT NOT NULL DEFAULT ''"), ("gum_name", "TEXT NOT NULL DEFAULT ''"), ("src_job", "TEXT NOT NULL DEFAULT ''")],   # Split Bar: setări + gingia   # printere 3D: 'model' (rășină V3) sau 'gingie'
    "machine_shifts": [("extra", "INTEGER NOT NULL DEFAULT 0"), ("note", "TEXT NOT NULL DEFAULT ''"),
                       ("sinter_end", "TEXT"), ("oven_start", "TEXT"), ("oven_end", "TEXT"),
                       ("oven_by", "INTEGER"), ("oven_out_at", "TEXT"), ("oven_out_by", "INTEGER"),
                       ("dropped_keys", "TEXT NOT NULL DEFAULT '[]'")],  # piesele scoase din tură la refacere (pentru arhivă)  # cine/când la fiecare pas  # cronometrele sinter / cuptor (UTC)  # tură urgentă în afara programului
    "users": [("terms_ver", "INTEGER NOT NULL DEFAULT 0"), ("terms_at", "TEXT"), ("terms_ip", "TEXT"),   # acceptarea Termenilor
              ("lang", "TEXT NOT NULL DEFAULT 'ro'"),  # interfața în rusă (doar tehnicienii o pot alege)
              ("is_owner", "INTEGER NOT NULL DEFAULT 0"), ("perms", "TEXT"), ("discount", "REAL NOT NULL DEFAULT 0"), ("legal_name", "TEXT NOT NULL DEFAULT ''"),
              ("idno", "TEXT NOT NULL DEFAULT ''"), ("legal_address", "TEXT NOT NULL DEFAULT ''"),
              ("clinic_id", "INTEGER"),   # clinica din CRM de care ține doctorul (mai mulți doctori → aceeași clinică)
              ("notify_email", "INTEGER NOT NULL DEFAULT 1"), ("notify_telegram", "INTEGER NOT NULL DEFAULT 1"),
              ("tg_chat_id", "TEXT"), ("tg_token", "TEXT"),
              ("step_coef", "REAL NOT NULL DEFAULT 1"),   # coeficientul tehnicianului la tarifele etapelor
              ("salaried", "INTEGER NOT NULL DEFAULT 0"),
              ("fixed_salary", "REAL"), ("fixed_currency", "TEXT NOT NULL DEFAULT 'MDL'"),   # salariul fix lunar
              ("depts", "TEXT NOT NULL DEFAULT ''"),   # departamentele tehnicianului (id-uri, „1,3”)
              ("division", "TEXT NOT NULL DEFAULT 'lab'"),   # clienți: partea căreia îi aparțin (lab | cam)
              ("divisions", "TEXT NOT NULL DEFAULT ''"),
              ("dept_only", "INTEGER NOT NULL DEFAULT 0")],  # bifează doar etapele departamentelor lui (ex. designerii CAD)    # echipă: părțile la care are acces („lab,cam”)  # la salariu fix: etapele bifate nu se plătesc separat
    # gate: lucrare care se face prima (ex. separare în Blender la 1LAB); celelalte lucrări din caz o așteaptă
    "work_types": [("gate", "INTEGER NOT NULL DEFAULT 0"), ("material", "TEXT NOT NULL DEFAULT ''"), ("price_cad", "REAL"), ("currency", "TEXT NOT NULL DEFAULT 'MDL'"),
                   ("category", "TEXT NOT NULL DEFAULT ''"), ("division", "TEXT NOT NULL DEFAULT 'lab'"),
                   ("deleted", "INTEGER NOT NULL DEFAULT 0"),    # șters din liste; rămâne doar pentru istoricul cazurilor
                   ("pos", "INTEGER NOT NULL DEFAULT 0")],       # ordinea în categorie
    "cases": [("links", "TEXT NOT NULL DEFAULT ''"),  # link-uri cu fișiere (Drive etc.), JSON
              ("del_req_by", "INTEGER"), ("del_req_reason", "TEXT NOT NULL DEFAULT ''"), ("del_req_at", "TEXT"),  # cerere de ștergere
              ("edit_req_by", "INTEGER"), ("edit_req_note", "TEXT NOT NULL DEFAULT ''"), ("edit_req_at", "TEXT"),  # cerere de modificare (tehnician)
              ("created_by", "INTEGER"),   # cine a creat cazul (un doctor poate trimite în numele unui coleg de clinică)
              ("variant", "TEXT NOT NULL DEFAULT 'cad'"), ("currency", "TEXT NOT NULL DEFAULT 'MDL'"),
              ("done_at", "TEXT"),  # când cazul a devenit „Gata” (intră în raportul lunii respective)
              ("stage", "TEXT"), ("implant", "TEXT NOT NULL DEFAULT ''"),
              ("work_summary", "TEXT NOT NULL DEFAULT ''"),
              ("connectors", "TEXT NOT NULL DEFAULT ''"),
              ("urgent", "INTEGER NOT NULL DEFAULT 0"), ("urgent_note", "TEXT NOT NULL DEFAULT ''"),
              ("due_time", "TEXT NOT NULL DEFAULT ''"), ("division", "TEXT NOT NULL DEFAULT 'lab'"),
              ("redo_open", "INTEGER NOT NULL DEFAULT 0"),   # 1 = redeschis de client pentru refacere, încă nelivrat
              ("redo_count", "INTEGER NOT NULL DEFAULT 0"),
              # control calitate final (1LAB): '' = neverificat, 'ok' = verificat, 'respins' = întors la tehnician
              ("qc_status", "TEXT NOT NULL DEFAULT ''"), ("qc_by", "INTEGER"), ("qc_at", "TEXT"),
              ("qc_note", "TEXT NOT NULL DEFAULT ''")],  # ora fixării lucrării la pacient („14:30”)  # coroane unite: „14-15, 15-16”  # „Zirconiu ×2 + Metalo-ceramică ×2” când are mai multe lucrări
    "step_done": [("skipped", "INTEGER NOT NULL DEFAULT 0"), ("skip_reason", "TEXT NOT NULL DEFAULT ''")],  # „Sari peste”
    "tech_work": [("item_id", "INTEGER"), ("step_id", "INTEGER")],   # etapa pentru care s-a plătit (o etapă se plătește o singură dată pe caz)
    # lucrare suplimentară adăugată la scanare: se facturează clinicii abia după ce e predată (billed=1)
    "case_items": [("extra", "INTEGER NOT NULL DEFAULT 0"), ("billed", "INTEGER NOT NULL DEFAULT 1"),
                   ("added_by", "INTEGER"), ("added_at", "TEXT")],
    "work_steps": [("price", "REAL"), ("unit", "TEXT NOT NULL DEFAULT 'dinte'"), ("currency", "TEXT NOT NULL DEFAULT 'MDL'"),
                   ("dept_id", "INTEGER")],   # departamentul etapei
    "comments": [("audio_file_id", "INTEGER")],
    # poze făcute cu camera la scanare: etapa pe care o arată, nota, și dacă le vede și clinica
    "files": [("step_label", "TEXT NOT NULL DEFAULT ''"), ("note", "TEXT NOT NULL DEFAULT ''"),
              ("lab_only", "INTEGER NOT NULL DEFAULT 0"), ("footprint", "TEXT"),
              ("dest", "TEXT"), ("dest_why", "TEXT NOT NULL DEFAULT ''"), ("dest_manual", "INTEGER NOT NULL DEFAULT 0"),
              ("ci_json", "TEXT")],  # unde merge fișierul în CAM (Sinter CrCo, Zirconiu…), de ce, și dacă a fost mutat cu mâna  # amprenta STL pe platformă (calculată o dată)
    "clinics": [("division", "TEXT NOT NULL DEFAULT 'lab'")],  # CRM: clinici (1LAB) sau laboratoare (1LAB CAM)  # mesaj vocal (fișier de tip „voce”)
    "payments": [("currency", "TEXT NOT NULL DEFAULT 'MDL'")],
    "expenses": [("currency", "TEXT NOT NULL DEFAULT 'MDL'")],
}


# Manoperele de bază (tarifele reale le pune administratorul; în demo sunt exemple)
DEFAULT_OPERATIONS = [
    ("Modelare CAD coroană / element", "dinte", "design", 60),
    ("Modelare CAD All-on-X (arcadă)", "caz", "design", 600),
    ("Machetă / wax-up", "dinte", "design", 50),
    ("Frezare + sinterizare zirconiu", "dinte", "frezare", 30),
    ("Presare e.max", "dinte", "frezare", 40),
    ("Stratificare ceramică pe carcasă din zirconiu", "dinte", "finisare", 150),
    ("Stratificare ceramică pe carcasă metalică", "dinte", "finisare", 130),
    ("Cut-back + stratificare e.max", "dinte", "finisare", 140),
    ("Pictare + glazurare zirconiu monolit", "dinte", "finisare", 50),
    ("Fațetă stratificată", "dinte", "finisare", 170),
    ("Finisare + lustruire All-on-X", "caz", "finisare", 500),
    ("Montare dinți proteză", "caz", "finisare", 300),
    ("Model / soclare", "caz", "primit", 40),
]
OP_UNITS = {"dinte": "dinte", "caz": "caz", "platforma": "platformă"}
STEP_UNITS = {"dinte": "pe dinte / element", "platforma": "pe platformă (bară pe implanturi)",
              "model": "pe model / arcadă (numărul se alege la predare)", "caz": "pe lucrare"}


def parse_price(raw):
    """„150”, „150,5” → 150.5; gol sau invalid → None (fără cost)."""
    raw = (raw or "").strip().replace(",", ".").replace(" ", "")
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return max(v, 0)


# --------------------------------------------------------------------------
# Etape de lucru pe tip de lucrare (propuneri inițiale; laboratorul le modifică din „Etape de lucru”)
# Fiecare etapă: (nume, manopera legată — numele din DEFAULT_OPERATIONS sau None)
# --------------------------------------------------------------------------
_M = ("Creare model", "Model / soclare")
_CAD = ("Design CAD", "Modelare CAD coroană / element")
_MI = ("Creare model (analog + gingie)", "Model / soclare")
STEP_FLOWS = {
    "metaloceramica": [_M, _CAD, ("Producție CAM", None), ("Stratificare ceramică", "Stratificare ceramică pe carcasă metalică")],
    "zirconiu": [_M, _CAD, ("Producție CAM", "Frezare + sinterizare zirconiu"), ("Pictare și glazură", "Pictare + glazurare zirconiu monolit")],
    "zirconiu_strat": [_M, _CAD, ("Producție CAM", "Frezare + sinterizare zirconiu"),
                       ("Stratificare ceramică", "Stratificare ceramică pe carcasă din zirconiu")],
    "zirconiu_capa": [("Design CAD", None), ("Producție CAM", None)],
    "emax": [_M, _CAD, ("Producție CAM", "Presare e.max"), ("Stratificare ceramică", "Cut-back + stratificare e.max")],
    "implant": [("Creare model (analog + gingie)", "Model / soclare"), _CAD, ("Producție CAM", "Frezare + sinterizare zirconiu"),
                ("Lipire pe Ti-base", None), ("Pictare și glazură", "Pictare + glazurare zirconiu monolit")],
    "proteza": [_M, ("Lingură individuală / șablon de ocluzie", None), ("Montare dinți", "Montare dinți proteză"),
                ("Probă la medic", None), ("Polimerizare și finisare", None)],
    "scheletata": [_M, ("Design CAD schelet", None), ("Producție CAM", None), ("Prelucrare schelet", None),
                   ("Montare dinți", "Montare dinți proteză"), ("Polimerizare și finisare", None)],
    "scheletata_neprel": [("Design CAD schelet", None), ("Producție CAM", None)],
    "metal_capa": [("Design CAD", None), ("Producție CAM", None), ("Prelucrare", None)],
    "metal_capa_neprel": [("Design CAD", None), ("Producție CAM", None)],
    "bara": [_M, ("Design CAD bară", "Modelare CAD All-on-X (arcadă)"), ("Producție CAM", None), ("Prelucrare și verificare pasivitate", None)],
    "gutiera": [_M, ("Design CAD", None), ("Producție CAM", None), ("Finisare și lustruire", None)],
    "ghid": [("Planificare (CBCT + scanare)", None), ("Design CAD ghid", None), ("Producție CAM (printare)", None), ("Montare bucșe", None)],
    "waxup": [("Design CAD wax-up", "Machetă / wax-up"), ("Producție CAM (printare model)", None)],
    "model": [("Pregătire fișier", None), ("Producție CAM (printare)", None)],
    "pmma": [("Design CAD", None), ("Producție CAM", None), ("Finisare și lustruire", None)],
    "general": [_M, ("Design CAD", None), ("Producție CAM", None), ("Finisare", None)],
    # lucrări pe implant și All-on-X (lista de bază 1LAB)
    "impl_zr": [_MI, _CAD, ("Producție CAM", "Frezare + sinterizare zirconiu"), ("Pictare și glazură", "Pictare + glazurare zirconiu monolit"),
                ("Lipire pe Ti-base", None)],
    "impl_zr_strat": [_MI, _CAD, ("Producție CAM", "Frezare + sinterizare zirconiu"),
                      ("Stratificare ceramică", "Stratificare ceramică pe carcasă din zirconiu"), ("Lipire pe Ti-base", None)],
    "impl_pmma": [_MI, _CAD, ("Producție CAM", None), ("Finisare și lustruire", None), ("Lipire pe Ti-base", None)],
    "impl_mc": [_MI, _CAD, ("Producție CAM", None), ("Stratificare ceramică", "Stratificare ceramică pe carcasă metalică")],
    "impl_emax": [_MI, _CAD, ("Producție CAM", "Presare e.max"), ("Pictare și glazură", None), ("Lipire pe Ti-base", None)],
    "bont_zr": [_MI, ("Design CAD bont", None), ("Producție CAM", "Frezare + sinterizare zirconiu"), ("Lipire pe Ti-base", None)],
    "bont_ti": [_MI, ("Design CAD bont", None), ("Producție CAM", None), ("Finisare", None)],
    "fateta": [_M, _CAD, ("Producție CAM", "Presare e.max"), ("Stratificare ceramică", "Fațetă stratificată")],
    "inlay": [_M, _CAD, ("Producție CAM", "Presare e.max"), ("Pictare și glazură", None)],
    "emax_mono": [_M, _CAD, ("Producție CAM", "Presare e.max"), ("Pictare și glazură", None)],
    "allx_pmma": [_MI, ("Design CAD arcadă", "Modelare CAD All-on-X (arcadă)"), ("Producție CAM", None), ("Finisare și lustruire", None)],
    "allx_zr": [_MI, ("Design CAD bară și suprastructură", "Modelare CAD All-on-X (arcadă)"), ("Producție CAM bară titan", None),
                ("Verificare pasivitate", None), ("Producție CAM zirconiu", None), ("Pictare, gingie roz și glazură", None),
                ("Asamblare și finisare", "Finisare + lustruire All-on-X")],
}


def suggest_flow(name):
    """Alege propunerea de etape după numele tipului de lucrare."""
    n = (name or "").lower().replace("ă", "a").replace("ș", "s").replace("ş", "s").replace("ț", "t").replace("â", "a").replace("î", "i")
    has = lambda *w: any(x in n for x in w)
    neprel = "neprelucr" in n
    if has("gutiera chirurg", "ghid"):
        return "ghid"
    if has("gutier", "bruxism", "albire", "sport"):
        return "gutiera"
    if has("metalo", "metal-ceram", "metaloceram", "metal ceram"):
        return "metaloceramica"
    if has("schelet"):
        return "scheletata_neprel" if neprel else "scheletata"
    if has("sinterizat") and has("metal"):
        return "metal_capa_neprel" if neprel else "metal_capa"
    if has("protez"):
        return "proteza"
    if has("bara", "titan", "toronto"):
        return "bara"
    if has("implant"):
        return "implant"
    if has("e.max", "emax", "disilicat", "fateta", "fatet"):
        return "emax"
    if has("zircon"):
        if has("capa"):
            return "zirconiu_capa"
        return "zirconiu_strat" if has("stratific") else "zirconiu"
    if has("wax"):
        return "waxup"
    if has("model"):
        return "model"
    if has("pmma", "provizor"):
        return "pmma"
    return "general"


def insert_flow(db, wt_id, flow_key):
    ops = {o["name"]: o for o in db.execute("SELECT id, name, price, unit FROM operations")}
    for i, (name, op) in enumerate(STEP_FLOWS[flow_key]):
        o = ops.get(op) if op else None
        db.execute("INSERT INTO work_steps (work_type_id, name, pos, operation_id, price, unit) VALUES (?,?,?,?,?,?)",
                   (wt_id, name, i, o["id"] if o else None, (o["price"] or None) if o else None, o["unit"] if o else "dinte"))


def seed_steps(db):
    """O singură dată: propune etape pentru toate tipurile de lucrări care nu au încă."""
    if db.execute("SELECT 1 FROM work_steps LIMIT 1").fetchone():
        return False
    for wt in db.execute("SELECT id, name FROM work_types").fetchall():
        insert_flow(db, wt["id"], suggest_flow(wt["name"]))
    return True


def seed_demo_work(db):
    """Demo: câteva manopere înregistrate pe cazurile existente, ca raportul de salarizare să nu fie gol."""
    import random
    rnd = random.Random(7)
    ops = {o["name"]: o for o in db.execute("SELECT * FROM operations")}
    plan = [("Modelare CAD coroană / element", "dinte"), ("Stratificare ceramică pe carcasă din zirconiu", "dinte"),
            ("Pictare + glazurare zirconiu monolit", "dinte"), ("Frezare + sinterizare zirconiu", "dinte"), ("Model / soclare", "caz")]
    for c in db.execute("SELECT id, tech_id, teeth, created_at FROM cases WHERE tech_id IS NOT NULL"):
        n = len(teeth_set(normalize_teeth(c["teeth"]))) or 1
        for name, unit in rnd.sample(plan, 2):
            o = ops.get(name)
            if not o:
                continue
            qty = n if unit == "dinte" else 1
            db.execute("""INSERT INTO tech_work (case_id, tech_id, operation_id, op_name, unit, qty, rate, amount, currency, done_on, created_by)
                          VALUES (?,?,?,?,?,?,?,?,?,date(?),?)""",
                       (c["id"], c["tech_id"], o["id"], o["name"], o["unit"], qty, o["price"], qty * o["price"], o["currency"],
                        c["created_at"], c["tech_id"]))


def migrate():
    """Adaugă coloanele noi în bazele de date existente și lista oficială de prețuri. Întoarce True dacă a schimbat ceva."""
    import pricelist
    db = get_db()
    changed = False
    # Rolul „Recepție”: lărgește constrângerea CHECK pe users.role (fără a reconstrui tabelul)
    sql = "" if dbmod.IS_PG else db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    if "'reception'" not in sql and "role IN ('doctor','tech','admin')" in sql:
        ver = db.execute("PRAGMA schema_version").fetchone()[0]
        db.execute("PRAGMA writable_schema=ON")
        db.execute("UPDATE sqlite_master SET sql=replace(sql, \"role IN ('doctor','tech','admin')\", \"role IN ('doctor','tech','reception','admin')\") WHERE type='table' AND name='users'")
        db.execute(f"PRAGMA schema_version={ver + 1}")
        db.execute("PRAGMA writable_schema=OFF")
        db.commit()
        changed = True
    steps_had_price = "price" in db.columns("work_steps")
    had_divisions = "division" in db.columns("cases")
    for table, columns in MIGRATIONS.items():
        have = db.columns(table)
        for col, typ in columns:
            if col not in have:
                try:
                    if dbmod.IS_PG:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {dbmod.coltype_to_pg(typ)}")
                    else:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                    changed = True
                except dbmod.OperationalError as e:
                    # altă instanță a adăugat coloana între timp
                    if "duplicate column" not in str(e):
                        raise
    if db.execute("UPDATE work_types SET category='Clinici' WHERE category=''").rowcount:
        changed = True
    if pricelist.ensure(db):
        changed = True
    # Administratorul principal: primul cont de administrator (poate adăuga administratori și le stabilește drepturile)
    if not db.execute("SELECT 1 FROM users WHERE is_owner=1").fetchone():
        if db.execute("UPDATE users SET is_owner=1 WHERE id=(SELECT MIN(id) FROM users WHERE role='admin')").rowcount:
            changed = True
    if not db.execute("SELECT 1 FROM operations LIMIT 1").fetchone():
        for i, (name, unit, stage, demo_price) in enumerate(DEFAULT_OPERATIONS):
            db.execute("INSERT INTO operations (name, unit, stage, price, pos) VALUES (?,?,?,?,?)",
                       (name, unit, stage, demo_price if DEMO_MODE else 0, i))
        if DEMO_MODE:
            seed_demo_work(db)
        changed = True
    if not steps_had_price:
        # etapele create înainte de tarifele pe etapă preiau tariful manoperei legate
        db.execute("""UPDATE work_steps SET price=(SELECT o.price FROM operations o WHERE o.id=work_steps.operation_id),
                      unit=COALESCE((SELECT o.unit FROM operations o WHERE o.id=work_steps.operation_id), 'dinte')
                      WHERE operation_id IS NOT NULL""")
        changed = True
    if seed_steps(db):
        changed = True
    if not had_divisions:
        # Împărțirea în 1LAB (laborator) și 1LAB CAM (frezare/sinterizare pentru laboratoare și tehnicieni)
        db.execute("UPDATE work_types SET division='cam' WHERE category='Colaborare laboratoare'")
        db.execute("""UPDATE cases SET division='cam' WHERE work_type_id IN (SELECT id FROM work_types WHERE division='cam')""")
        db.execute("UPDATE users SET divisions='lab,cam' WHERE role='admin'")
        db.execute("UPDATE users SET divisions='lab' WHERE role IN ('tech','reception') AND divisions=''")
        # clienții care au doar comenzi CAM devin clienți 1LAB CAM
        db.execute("""UPDATE users SET division='cam' WHERE role='doctor'
                      AND EXISTS (SELECT 1 FROM cases c WHERE c.doctor_id=users.id)
                      AND NOT EXISTS (SELECT 1 FROM cases c WHERE c.doctor_id=users.id AND c.division='lab')""")
        changed = True
    if DEMO_MODE and ensure_internal_client(db):
        changed = True
    if not DEMO_MODE and remove_internal_client(db):
        changed = True
    # lista de prețuri pentru laboratoare aparține de 1LAB CAM (și după ștergerea datelor demo)
    if db.execute("UPDATE work_types SET division='cam' WHERE category='Colaborare laboratoare' AND division<>'cam'").rowcount:
        changed = True
    if seed_steps(db):
        changed = True
    if seed_cam_steps(db):
        changed = True
    if seed_departments(db):
        changed = True
    if reset_cam_step_prices(db):
        changed = True
    # la 1LAB lucrările finale au un singur preț pe unitate (element / arcadă); STL/CAD rămâne doar la 1LAB CAM
    if db.execute("UPDATE work_types SET price_cad=NULL WHERE division='lab' AND price_cad IS NOT NULL").rowcount:
        changed = True
    if cam_single_step(db):
        changed = True
    if not DEMO_MODE and seed_lab_popular(db):
        changed = True
    if not DEMO_MODE and crm_backfill(db):
        changed = True
    if DEMO_MODE and seed_demo_cam(db):
        changed = True
    if seed_separation(db):
        changed = True
    if fix_cam_only_techs(db):
        changed = True
    if fix_cad_only_techs(db):
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='steps_eur'").fetchone():
        # etapele fără tarif trec pe EUR (moneda implicită a tarifelor pe etape); cele cu tarif în MDL rămân cum sunt
        db.execute("UPDATE work_steps SET currency='EUR' WHERE price IS NULL AND currency<>'EUR'")
        db.execute("INSERT OR IGNORE INTO app_meta (k, v) VALUES ('steps_eur', '1')")
        changed = True
    if seed_cam_link(db):
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='model_unit_steps'").fetchone():
        # etapele de model (printat / ghips) se plătesc pe model: de obicei 2 (sus + jos)
        for r in db.execute("SELECT id, name FROM work_steps WHERE unit='caz'").fetchall():
            nm = (r["name"] or "").lower()
            if "model" in nm and "machet" not in nm:
                db.execute("UPDATE work_steps SET unit='model' WHERE id=?", (r["id"],))
        # corectare cerută: 1L-2026-0001 (Ceban Elena) — 2 modele printate, nu 1
        for r in db.execute("""SELECT w.id, w.rate, w.op_name FROM tech_work w JOIN cases c ON c.id=w.case_id
                               WHERE c.code=? AND w.qty=1""", ("1L-2026-0001",)).fetchall():
            if "model printat" in (r["op_name"] or "").lower():
                db.execute("UPDATE tech_work SET qty=2, amount=?, unit='model' WHERE id=?",
                           (round(float(r["rate"] or 0) * 2, 2), r["id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('model_unit_steps', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='patient_names_cased'").fetchone():
        # numele pacienților scrise cu litere mici la 1LAB: „ghilea adela” → „Ghilea Adela”
        for r in db.execute("SELECT id, patient_code FROM cases WHERE division='lab'").fetchall():
            p = r["patient_code"] or ""
            if p and p == p.lower() and re.search(r"[a-zăâîșțşţ]", p):
                db.execute("UPDATE cases SET patient_code=? WHERE id=?",
                           (re.sub(r"(^|[\s\-])(\w)", lambda m: m.group(1) + m.group(2).upper(), p.strip()), r["id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('patient_names_cased', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='machines_sinter'").fetchone():
        # Sinter CrCo: ture luni–vineri 06/11/16/21, sâmbătă fără ture, duminică doar 21:00 (cerut de proprietar)
        week = ["06:00", "11:00", "16:00", "21:00"]
        sched = {str(d): week for d in range(5)}
        sched["5"], sched["6"] = [], ["21:00"]
        db.execute("INSERT INTO machines (name, material, schedule) VALUES (?,?,?)", ("Sinter", "Sinter CrCo", json.dumps(sched)))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('machines_sinter', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='inbox_reset_20261209'").fetchone():
        # cerut de proprietar: „Comenzi primite” pornește de la zero; emailurile vechi se arhivează (ascunse, nu șterse),
        # ca să nu fie importate din nou din Gmail
        db.execute("UPDATE inbox_mail SET status='arhivat' WHERE status IN ('nou','preluat','respins')")
        db.execute("INSERT INTO app_meta (k, v) VALUES ('inbox_reset_20261209', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='case_links_split'").fetchone():
        # cazurile create din email: link-urile lungi din observații devin listă scurtă
        import filelinks as _fl
        for r in db.execute("SELECT id, notes FROM cases WHERE notes LIKE '%Link-uri din email:%'").fetchall():
            its = _fl.items_from(r["notes"])
            if its:
                db.execute("UPDATE cases SET links=?, notes=? WHERE id=?",
                           (json.dumps(its, ensure_ascii=False), _fl.strip_links(r["notes"]), r["id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('case_links_split', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='cam_staff_inbox'").fetchone():
        # Echipa 1LAB CAM lucrează și seara: poate înregistra comenzile primite și vede contactele clienților
        for u in db.execute("SELECT id, role, perms, divisions FROM users WHERE role IN ('tech','reception') AND active=1").fetchall():
            divs = {d.strip() for d in (u["divisions"] or "").split(",")}
            if "cam" not in divs:
                continue
            try:
                cur = set(json.loads(u["perms"])) if u["perms"] else set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            except ValueError:
                cur = set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            cur |= {"case_create", "contacts"}
            db.execute("UPDATE users SET perms=? WHERE id=?", (json.dumps(sorted(cur)), u["id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('cam_staff_inbox', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='cad_access_v1'").fetchone():
        # 1LAB CAD: acces doar pentru proprietar (are toate drepturile) și Artiom Bondarev
        for u in db.execute("SELECT id, name, role, perms FROM users WHERE role IN ('tech','reception','admin') AND active=1").fetchall():
            nm = (u["name"] or "").lower()
            if "bondarev" not in nm and "бондарев" not in nm:
                continue
            try:
                cur = set(json.loads(u["perms"])) if u["perms"] else set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            except ValueError:
                cur = set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            cur.add("cad")
            db.execute("UPDATE users SET perms=? WHERE id=?", (json.dumps(sorted(cur)), u["id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('cad_access_v1', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='printers_v1'").fetchone():
        # cele 3 printere 3D (cerute de proprietar): #1, #2 rășină V3 (modele, machete) · #3 gingie
        if not db.execute("SELECT 1 FROM machines WHERE material='Printare' AND COALESCE(pool,'')!=''").fetchone():
            for n, p in (("Printer #1", "model"), ("Printer #2", "model"), ("Printer #3", "gingie")):
                db.execute("INSERT INTO machines (name, material, schedule, pool) VALUES (?, 'Printare', '{}', ?)", (n, p))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('printers_v1', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='tw_step_link'").fetchone():
        # plățile vechi pe etape: legăm rândul de plată de etapa bifată (pentru „nu se plătește a doua oară”)
        for r in db.execute("SELECT work_id, item_id, step_id FROM step_done WHERE work_id IS NOT NULL").fetchall():
            db.execute("UPDATE tech_work SET item_id=?, step_id=? WHERE id=? AND step_id IS NULL", (r["item_id"], r["step_id"], r["work_id"]))
        db.execute("INSERT INTO app_meta (k, v) VALUES ('tw_step_link', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='mods_since'").fetchone():
        # de când se numără „Modificări la cazuri” (ce era înainte nu apare ca nou)
        db.execute("INSERT INTO app_meta (k, v) VALUES ('mods_since', ?)", (datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),))
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='qc_late_vc_v1'").fetchone():
        # Control calitate pentru lucrările cu termen depășit: Cosnicean Veaceslav (cerut de proprietar)
        for u in db.execute("SELECT id, name, role, perms FROM users WHERE active=1").fetchall():
            nm = (u["name"] or "").lower()
            if "cosnicean" not in nm or "veaceslav" not in nm:
                continue
            try:
                cur = set(json.loads(u["perms"])) if u["perms"] else set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            except ValueError:
                cur = set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            cur.add("qc_late")
            db.execute("UPDATE users SET perms=? WHERE id=?", (json.dumps(sorted(cur)), u["id"]))
            print("qc_late_vc_v1: granted to user", u["id"])
        db.execute("INSERT INTO app_meta (k, v) VALUES ('qc_late_vc_v1', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='qc_dorin_v1'").fetchone():
        # Control calitate final 1LAB: dreptul „qc” pentru Munteanu Dorin (cerut de proprietar)
        for u in db.execute("SELECT id, name, role, perms FROM users WHERE active=1").fetchall():
            nm = (u["name"] or "").lower()
            if "munteanu" not in nm or "dorin" not in nm:
                continue
            try:
                cur = set(json.loads(u["perms"])) if u["perms"] else set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            except ValueError:
                cur = set(ROLE_DEFAULT_PERMS.get(u["role"], []))
            cur.add("qc")
            db.execute("UPDATE users SET perms=? WHERE id=?", (json.dumps(sorted(cur)), u["id"]))
            print("qc_dorin_v1: granted to user", u["id"])
        db.execute("INSERT INTO app_meta (k, v) VALUES ('qc_dorin_v1', '1')")
        changed = True
    if not db.execute("SELECT 1 FROM app_meta WHERE k='inbox_tz_fix'").fetchone():
        # emailurile importate la început aveau ora serverului (UTC); le trecem pe ora Moldovei
        for r in db.execute("SELECT id, received_at FROM inbox_mail WHERE received_at!=''").fetchall():
            try:
                t = datetime.strptime(r["received_at"], "%Y-%m-%d %H:%M:%S") + timedelta(hours=2)
                db.execute("UPDATE inbox_mail SET received_at=? WHERE id=?", (t.strftime("%Y-%m-%d %H:%M:%S"), r["id"]))
            except ValueError:
                pass
        db.execute("INSERT INTO app_meta (k, v) VALUES ('inbox_tz_fix', '1')")
        changed = True
    # Etapa internă pentru cazurile vechi, dedusă din status
    if db.execute("""UPDATE cases SET stage = CASE status WHEN 'productie' THEN 'frezare' WHEN 'corecturi' THEN 'design'
                     WHEN 'anulat' THEN 'nou' ELSE status END WHERE stage IS NULL""").rowcount:
        changed = True
    db.commit()
    return changed


def ensure_internal_client(db):
    """1LAB apare în 1LAB CAM ca un client obișnuit („1LAB · laborator intern”)."""
    if db.execute("SELECT 1 FROM users WHERE email=?", (INTERNAL_CLIENT_EMAIL,)).fetchone():
        return False
    db.execute("""INSERT INTO users (email, name, role, clinic, password_hash, division, notify_email, notify_telegram)
                  VALUES (?, '1LAB', 'doctor', '1LAB · laborator intern', '!', 'cam', 0, 0)""", (INTERNAL_CLIENT_EMAIL,))
    return True


# Etapele de lucru pentru serviciile 1LAB CAM (lista oficială de prețuri pentru laboratoare). Tarifele se pun din „Etape și manopere”.
_ZR = ["Frezare zirconiu", "Sinterizare zirconiu"]
_MET, _MET_P = ["Sinterizare metal"], ["Sinterizare metal", "Prelucrare"]
CAM_STEPS = {
    "Capă sinterizată metal (neprelucrată)": _MET, "Capă sinterizată metal (prelucrată)": _MET_P,
    "Zirconiu — capă": _ZR, "Zirconiu Multilayer": _ZR, "PMMA": ["Frezare PMMA"],
    "Titan frezat — bară": ["Frezare titan", "Prelucrare"], "Titan frezat — Toronto / platformă": ["Frezare titan", "Prelucrare"],
    "Scheletată arcada superioară (neprelucrată)": _MET, "Scheletată arcada superioară (prelucrată)": _MET_P,
    "Scheletată arcada inferioară (neprelucrată)": _MET, "Scheletată arcada inferioară (prelucrată)": _MET_P,
    "Litiu disilicat, Amber/Rosetta": ["Frezare disilicat de litiu", "Cristalizare"],
    "Model printat": ["Printare 3D"], "Gutieră frezată PMMA transparent (din STL)": ["Frezare PMMA", "Finisare și lustruire"],
    "Bară Thimble/Toronto, Cr-Co": _MET_P, "Bară simplă, Cr-Co": _MET_P, "Bară cu pini, Cr-Co": _MET_P,
}


def seed_cam_steps(db):
    """O singură dată: serviciile din lista de prețuri pentru laboratoare primesc etape de CAM
    (Design CAD când se cere, frezare, sinterizare, prelucrare). Nu atinge etapele deja bifate pe vreo comandă."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='cam_steps'").fetchone():
        return False
    for w in db.execute("SELECT id, name, unit, price_cad FROM work_types WHERE division='cam'").fetchall():
        flow = CAM_STEPS.get(w["name"])
        if not flow or db.execute("""SELECT 1 FROM step_done d JOIN work_steps s ON s.id=d.step_id
                                      WHERE s.work_type_id=? LIMIT 1""", (w["id"],)).fetchone():
            continue
        db.execute("UPDATE work_steps SET active=0 WHERE work_type_id=?", (w["id"],))
        for i, name in enumerate((["Design CAD"] if w["price_cad"] else []) + flow):
            db.execute("INSERT INTO work_steps (work_type_id, name, pos, price, unit) VALUES (?,?,?,NULL,?)",
                       (w["id"], name, i, "dinte" if w["unit"] == "element" else "caz"))  # arcadă / bucată → o dată pe lucrare
    db.execute("INSERT INTO app_meta (k, v) VALUES ('cam_steps', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


# 1LAB CAM: fiecare serviciu e o singură etapă (frezăm sau sinterizăm, atât). La 1LAB pot fi una sau mai multe.
CAM_STEP_NAME = {
    "Capă sinterizată metal (neprelucrată)": "Sinterizare metal", "Capă sinterizată metal (prelucrată)": "Sinterizare și prelucrare metal",
    "Zirconiu — capă": "Frezare zirconiu", "Zirconiu Multilayer": "Frezare zirconiu multilayer", "PMMA": "Frezare PMMA",
    "Titan frezat — bară": "Frezare titan", "Titan frezat — Toronto / platformă": "Frezare titan",
    "Scheletată arcada superioară (neprelucrată)": "Sinterizare schelet", "Scheletată arcada superioară (prelucrată)": "Sinterizare și prelucrare schelet",
    "Scheletată arcada inferioară (neprelucrată)": "Sinterizare schelet", "Scheletată arcada inferioară (prelucrată)": "Sinterizare și prelucrare schelet",
    "Litiu disilicat, Amber/Rosetta": "Frezare disilicat de litiu", "Model printat": "Printare model",
    "Gutieră frezată PMMA transparent (din STL)": "Frezare gutieră PMMA",
    "Bară Thimble/Toronto, Cr-Co": "Sinterizare și prelucrare bară", "Bară simplă, Cr-Co": "Sinterizare și prelucrare bară",
    "Bară cu pini, Cr-Co": "Sinterizare și prelucrare bară",
}


def cam_single_step(db):
    """O singură dată: serviciile CAM din lista de prețuri rămân cu o singură etapă. Păstrăm etapa principală
    (cu tariful și tarifele personale deja puse), o redenumim, iar celelalte ies din flux (istoricul rămâne)."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='cam_single_step'").fetchone():
        return False
    for w in db.execute("SELECT id, name FROM work_types WHERE division='cam'").fetchall():
        name = CAM_STEP_NAME.get(w["name"])
        steps = db.execute("SELECT id, name FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (w["id"],)).fetchall()
        if not name or not steps:
            continue
        keep = next((x for x in steps if x["name"] != "Design CAD"), steps[0])
        db.execute("UPDATE work_steps SET name=?, pos=0 WHERE id=?", (name, keep["id"]))
        db.execute("UPDATE work_steps SET active=0 WHERE work_type_id=? AND id<>?", (w["id"], keep["id"]))
    db.execute("INSERT INTO app_meta (k, v) VALUES ('cam_single_step', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


# Cele mai folosite lucrări la 1LAB (se adaugă o singură dată, doar cele care lipsesc). Prețul pentru clinici se pune din lista de prețuri.
LAB_POPULAR = [
    ("Zirconiu", "Coroană zirconiu integral (monolit)", "element", "zirconiu"),
    ("Zirconiu", "Coroană zirconiu stratificat", "element", "zirconiu_strat"),
    ("Ceramică presată (e.max)", "Coroană e.max", "element", "emax_mono"),
    ("Ceramică presată (e.max)", "Coroană e.max stratificată", "element", "emax"),
    ("Ceramică presată (e.max)", "Fațetă e.max", "element", "fateta"),
    ("Ceramică presată (e.max)", "Inlay / onlay e.max", "element", "inlay"),
    ("Metalo-ceramică", "Coroană metalo-ceramică", "element", "metaloceramica"),
    ("Provizorii", "Coroană PMMA (provizorie)", "element", "pmma"),
    ("Pe implant", "Coroană zirconiu integral pe implant", "element", "impl_zr"),
    ("Pe implant", "Coroană zirconiu stratificat pe implant", "element", "impl_zr_strat"),
    ("Pe implant", "Coroană PMMA pe implant (provizorie)", "element", "impl_pmma"),
    ("Pe implant", "Coroană e.max pe implant", "element", "impl_emax"),
    ("Pe implant", "Coroană metalo-ceramică pe implant", "element", "impl_mc"),
    ("Pe implant", "Bont individual zirconiu (Ti-base)", "element", "bont_zr"),
    ("Pe implant", "Bont individual titan", "element", "bont_ti"),
    ("All-on-X", "All-on-X provizoriu PMMA", "arcadă", "allx_pmma"),
    ("All-on-X", "All-on-X zirconiu pe bară de titan", "arcadă", "allx_zr"),
    ("Proteze", "Proteză totală acrilică", "arcadă", "proteza"),
    ("Proteze", "Proteză parțială acrilică", "arcadă", "proteza"),
    ("Proteze", "Proteză scheletată", "arcadă", "scheletata"),
    ("Gutiere și ghiduri", "Gutieră bruxism", "arcadă", "gutiera"),
    ("Gutiere și ghiduri", "Gutieră albire", "arcadă", "gutiera"),
    ("Gutiere și ghiduri", "Ghid chirurgical", "bucată", "ghid"),
    ("Planificare", "Wax-up / mock-up", "element", "waxup"),
]


def seed_lab_popular(db):
    if db.execute("SELECT 1 FROM app_meta WHERE k='lab_popular'").fetchone():
        return False
    have = {r["name"].strip().lower() for r in db.execute("SELECT name FROM work_types WHERE division='lab'").fetchall()}
    for cat, name, unit, flow in LAB_POPULAR:
        if name.lower() in have:
            continue
        wt_id = db.execute("INSERT INTO work_types (name, unit, price, currency, category, division) VALUES (?,?,0,'MDL',?,'lab')",
                           (name, unit, cat)).lastrowid
        insert_flow(db, wt_id, flow)
    db.execute("INSERT INTO app_meta (k, v) VALUES ('lab_popular', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True

_LEGAL_FORMS = {"srl", "sa", "ii", "ici", "scm", "sc", "ics", "ip", "im", "ltd", "llc"}


def clinic_key(name):
    """Cheie de comparare pentru denumiri: fără majuscule, diacritice, spații, punctuație și forma juridică.
    „Rotari Dent SRL”, „RotariDent” și „S.R.L. Rotari-Dent” sunt aceeași clinică."""
    import unicodedata
    t = unicodedata.normalize("NFKD", (name or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    words = re.findall(r"[a-z0-9]+", t.replace("s.r.l", " srl ").replace("î.i", " ii ").replace("i.i.", " ii "))
    return "".join(w for w in words if w not in _LEGAL_FORMS)


def find_clinic(db, name, div):
    k = clinic_key(name)
    if not k:
        return None
    rows = db.execute("SELECT * FROM clinics WHERE division=? ORDER BY status='client' DESC, id", (div,)).fetchall()
    return next((r for r in rows if clinic_key(r["name"]) == k), None)


def crm_sync_client(db, u):
    """Un client nou (sau modificat) intră automat în CRM-ul părții lui (Clinici (CRM) la 1LAB, CRM la 1LAB CAM) și e legat
    de fișa clinicii. Dacă clinica există deja (aceeași denumire, scrisă oricum), nu se dublează: doctorul se adaugă la ea."""
    if not u or u["role"] != "doctor":
        return None
    div = u["division"] or "lab"
    name = (u["clinic"] or "").strip() or u["name"]
    person = u["name"] if (u["clinic"] or "").strip() else ""
    row = find_clinic(db, name, div)

    def add(old, val, sep="; "):
        old, val = (old or "").strip(), (val or "").strip()
        return old if not val or val.lower() in old.lower() else (f"{old}{sep}{val}" if old else val)
    if row:
        db.execute("""UPDATE clinics SET status='client', phones=?, emails=?, contacts=?, updated_at=datetime('now') WHERE id=?""",
                   (add(row["phones"], u["phone"]), add(row["emails"], u["email"]), add(row["contacts"], person), row["id"]))
        cid, cname = row["id"], row["name"]
    else:
        key = f"user-{u['id']}"
        if db.execute("SELECT 1 FROM clinics WHERE ext_key=?", (key,)).fetchone():
            key = f"user-{u['id']}-{int(datetime.utcnow().timestamp())}"
        cid = db.execute("""INSERT INTO clinics (ext_key, name, idno, legal_address, phones, emails, contacts, status, notes, division)
                            VALUES (?,?,?,?,?,?,?,'client',?,?)""",
                         (key, name, u["idno"] or "", u["legal_address"] or "", u["phone"] or "", u["email"] or "",
                          person, f"Client în platformă din {now_local().strftime('%d.%m.%Y')} (cont: {u['email']}).", div)).lastrowid
        cname = name
    # doctorul primește denumirea exactă a clinicii din CRM (fără variante scrise diferit)
    db.execute("UPDATE users SET clinic_id=?, clinic=? WHERE id=?", (cid, cname if (u["clinic"] or "").strip() else u["clinic"], u["id"]))
    return cid


def crm_backfill(db):
    """O singură dată: doctorii existenți se leagă de fișa clinicii lor; fișele dublate create automat se unesc."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='crm_clinic_link'").fetchone():
        return False
    for u in db.execute("SELECT * FROM users WHERE role='doctor' ORDER BY id").fetchall():
        crm_sync_client(db, u)
    # fișele create automat pentru clienți, rămase fără niciun doctor după unire
    for r in db.execute("""SELECT id FROM clinics WHERE ext_key LIKE 'user-%' AND notes LIKE 'Client în platformă din%'
                           AND NOT EXISTS (SELECT 1 FROM users u WHERE u.clinic_id=clinics.id)""").fetchall():
        db.execute("DELETE FROM clinics WHERE id=?", (r["id"],))
    db.execute("INSERT INTO app_meta (k, v) VALUES ('crm_clinic_link', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True



# Departamentele 1LAB, la început. Etapele existente primesc departamentul după denumire (doar o dată).
DEFAULT_DEPTS = ["Ghipsare", "Design CAD", "Producție CAM", "Departament Proteze", "Departament Ceramică"]
DEPT_GUESS = [  # (cuvinte din denumirea etapei, departament) — primul care se potrivește
    (("design", "cad", "transfer check", "separare", "modelare", "planificare"), "Design CAD"),
    (("producție cam", "productie cam", "frezare", "sinterizare", "printare", "presare", "cristalizare"), "Producție CAM"),
    (("ceramic", "stratific", "pictare", "glazur", "cut-back", "machiaj"), "Departament Ceramică"),
    (("protez", "montare dinți", "montare dinti", "lingur", "șablon", "sablon", "polimeriz", "gutier", "acrilic"), "Departament Proteze"),
    (("model", "ghips", "soclare", "analog"), "Ghipsare"),
]


SEPARATION_NAME = "Separare structură în Blender"
DEMO_SEP_EMAIL = "demo-separare@1lab.md"


CAM_ONLY_TECHS = [("ion", "don"), ("culis", "mihai"), ("tudor", "condrea")]   # cerut 14.12.2026: lucrează doar la 1LAB CAM


def fix_cam_only_techs(db):
    """O singură dată: tehnicienii de la 1LAB CAM au acces doar la 1LAB CAM (nu mai bifează etapele 1LAB)."""
    import unicodedata
    if db.execute("SELECT 1 FROM app_meta WHERE k='cam_only_techs'").fetchone():
        return False
    fold = lambda t: unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    done = []
    for u in db.execute("SELECT id, name FROM users WHERE role='tech'").fetchall():
        words = re.findall(r"[a-z]+", fold(u["name"]))
        for want in CAM_ONLY_TECHS:
            if all(any(w.startswith(x) for w in words) for x in want):
                db.execute("UPDATE users SET divisions='cam', division='cam' WHERE id=?", (u["id"],))
                done.append(u["name"])
                break
    db.execute("INSERT OR IGNORE INTO app_meta (k, v) VALUES ('cam_only_techs', ?)", (json.dumps(done, ensure_ascii=False),))
    app.logger.warning("Doar 1LAB CAM: %s", ", ".join(done) or "niciunul găsit")
    return True


CAD_ONLY_TECHS = [("arteom",), ("artiom",), ("dmitri", "statov"), ("baltat", "andrei")]   # cerut 14.12.2026: doar Design CAD


def fix_cad_only_techs(db):
    """O singură dată: designerii CAD lucrează la 1LAB și bifează doar etapele departamentului Design CAD."""
    import unicodedata
    if db.execute("SELECT 1 FROM app_meta WHERE k='cad_only_techs'").fetchone():
        return False
    dep = next((d for d in db.execute("SELECT id, name FROM departments").fetchall()
                if "design" in (d["name"] or "").lower() or "cad" in (d["name"] or "").lower().split()), None)
    fold = lambda t: unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    done = []
    if dep:
        for u in db.execute("SELECT id, name FROM users WHERE role='tech'").fetchall():
            words = re.findall(r"[a-z]+", fold(u["name"]))
            if any(all(any(w.startswith(x) for w in words) for x in want) for want in CAD_ONLY_TECHS):
                db.execute("UPDATE users SET divisions='lab', depts=?, dept_only=1 WHERE id=?", (str(dep["id"]), u["id"]))
                done.append(u["name"])
    db.execute("INSERT OR IGNORE INTO app_meta (k, v) VALUES ('cad_only_techs', ?)", (json.dumps(done, ensure_ascii=False),))
    app.logger.warning("Doar Design CAD (%s): %s", dep["name"] if dep else "departament negăsit", ", ".join(done) or "niciunul găsit")
    return True


def seed_separation(db):
    """O singură dată: serviciul „Separare structură în Blender” la 1LAB CAM (îl face un tehnician 1LAB, se face primul:
    frezarea din același caz îl așteaptă) și un caz demo cu separare + bară titan + zirconiu, la un client DEMO."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='separation_seed'").fetchone():
        return False
    wt = db.execute("SELECT id FROM work_types WHERE division='cam' AND name=? AND deleted=0", (SEPARATION_NAME,)).fetchone()
    if wt:
        sep_id = wt["id"]
        db.execute("UPDATE work_types SET gate=1 WHERE id=?", (sep_id,))
    else:
        pos = (db.execute("SELECT MAX(pos) AS m FROM work_types WHERE division='cam'").fetchone()["m"] or 0) + 1
        sep_id = db.execute("""INSERT INTO work_types (name, unit, price, currency, category, division, gate, pos)
                               VALUES (?, 'lucrare', 20, 'EUR', 'Colaborare laboratoare', 'cam', 1, ?)""", (SEPARATION_NAME, pos)).lastrowid
        db.execute("""INSERT INTO work_steps (work_type_id, name, pos, price, unit, currency)
                      VALUES (?, 'Separare Blender', 0, 8, 'caz', 'EUR')""", (sep_id,))
    # cazul demo
    bar = db.execute("""SELECT id, name, price, currency FROM work_types WHERE division='cam' AND deleted=0 AND active=1
                        AND lower(name) LIKE '%titan%' AND lower(name) LIKE '%bar%' ORDER BY (lower(name) LIKE '%platform%') DESC, id LIMIT 1""").fetchone()
    zr = db.execute("""SELECT id, name, price, currency FROM work_types WHERE division='cam' AND deleted=0 AND active=1
                       AND lower(name) LIKE '%zirconiu%' ORDER BY (lower(name) LIKE '%multilayer%') DESC, id LIMIT 1""").fetchone()
    cli = db.execute("SELECT * FROM users WHERE email=?", (DEMO_SEP_EMAIL,)).fetchone()
    if not cli:
        uid = db.execute("""INSERT INTO users (email, name, role, clinic, password_hash, division, notify_email, notify_telegram)
                            VALUES (?, 'Tehnician DEMO', 'doctor', 'Laborator DEMO (test)', '!', 'cam', 0, 0)""", (DEMO_SEP_EMAIL,)).lastrowid
        cli = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        try:
            crm_sync_client(db, cli)
        except Exception:
            pass
    lines = [(sep_id, 1, 20.0, "EUR")]
    if bar:
        lines.append((bar["id"], 6, round((bar["price"] or 0) * 6, 2), bar["currency"] or "EUR"))
    if zr:
        lines.append((zr["id"], 12, round((zr["price"] or 0) * 12, 2), zr["currency"] or "EUR"))
    px, year = DIVISIONS["cam"]["prefix"], today_local().year
    n = db.execute("SELECT COUNT(*) AS n FROM cases WHERE code LIKE ?", (f"{px}-{year}-%",)).fetchone()["n"] + 1
    while db.execute("SELECT 1 FROM cases WHERE code=?", (f"{px}-{year}-{n:04d}",)).fetchone():
        n += 1
    names = [SEPARATION_NAME] + ([bar["name"]] if bar else []) + ([zr["name"]] if zr else [])
    cid = db.execute("""INSERT INTO cases (code, doctor_id, patient_code, work_type_id, teeth, quantity, due_date, notes,
                        price_total, variant, currency, stage, work_summary, division)
                        VALUES (?,?,?,?,?,?,?,?,?,'stl','EUR','nou',?, 'cam')""",
                     (f"{px}-{year}-{n:04d}", cli["id"], "DEMO-ALLONX", sep_id, "17, 16, 15, 14, 13, 12, 11, 21, 22, 23, 24, 25, 26, 27",
                      sum(l[1] for l in lines), (today_local() + timedelta(days=4)).isoformat(),
                      "CAZ DEMO pentru test: All-on-X superior, STL gata modelat. Se cere separare în Blender, bară de titan pe 6 platforme și structură de zirconiu.",
                      round(sum(l[2] for l in lines), 2), " + ".join(names))).lastrowid
    for pos, (wid, qty, price, cur) in enumerate(lines):
        db.execute("INSERT INTO case_items (case_id, pos, work_type_id, quantity, variant, price, currency) VALUES (?,?,?,?,?,?,?)",
                   (cid, pos, wid, qty, "stl", price, cur))
    db.execute("INSERT INTO events (case_id, action) VALUES (?, 'Caz demo creat (separare Blender + frezare)')", (cid,))
    db.execute("INSERT INTO app_meta (k, v) VALUES ('separation_seed', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


def reset_cam_step_prices(db):
    """O singură dată: la 1LAB CAM tehnicienii sunt pe salariu fix, deci etapele nu au tarif (nici personal)."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='cam_step_prices_reset'").fetchone():
        return False
    db.execute("""DELETE FROM step_rates WHERE step_id IN
                  (SELECT s.id FROM work_steps s JOIN work_types w ON w.id=s.work_type_id WHERE w.division='cam')""")
    db.execute("""UPDATE work_steps SET price=NULL WHERE work_type_id IN (SELECT id FROM work_types WHERE division='cam')""")
    db.execute("INSERT INTO app_meta (k, v) VALUES ('cam_step_prices_reset', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


def seed_departments(db):
    if db.execute("SELECT 1 FROM app_meta WHERE k='depts_seeded'").fetchone():
        return False
    ids = {}
    for i, n in enumerate(DEFAULT_DEPTS):
        row = db.execute("SELECT id FROM departments WHERE division='lab' AND name=?", (n,)).fetchone()
        ids[n] = row["id"] if row else db.execute("INSERT INTO departments (name, pos, division) VALUES (?,?,'lab')", (n, i)).lastrowid
    for st in db.execute("""SELECT s.id, s.name FROM work_steps s JOIN work_types w ON w.id=s.work_type_id
                            WHERE w.division='lab' AND s.dept_id IS NULL""").fetchall():
        low = st["name"].lower()
        hit = next((d for words, d in DEPT_GUESS if any(wd in low for wd in words)), None)
        if hit:
            db.execute("UPDATE work_steps SET dept_id=? WHERE id=?", (ids[hit], st["id"]))
    db.execute("INSERT INTO app_meta (k, v) VALUES ('depts_seeded', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


def departments(div="lab"):
    return q("SELECT * FROM departments WHERE division=? AND active=1 ORDER BY pos, id", (div,))


def user_dept_ids(u):
    return {int(x) for x in ((u["depts"] if u and "depts" in u.keys() else "") or "").split(",") if x.strip().isdigit()}

def remove_internal_client(db):
    """Clientul automat „1LAB · laborator intern” nu se mai folosește: îl scoatem, dacă nu are nicio comandă."""
    row = db.execute("SELECT id FROM users WHERE email=?", (INTERNAL_CLIENT_EMAIL,)).fetchone()
    if not row or db.execute("SELECT 1 FROM cases WHERE doctor_id=? LIMIT 1", (row["id"],)).fetchone():
        return False
    for sql in ("DELETE FROM client_prices WHERE doctor_id=?", "DELETE FROM events WHERE user_id=?",
                "DELETE FROM users WHERE id=?"):
        db.execute(sql, (row["id"],))
    return True


def seed_demo_cam(db):
    """Demo: un operator CAM, un laborator partener și câteva comenzi la 1LAB CAM."""
    if db.execute("SELECT 1 FROM users WHERE email='cam@1lab.md'").fetchone():
        return False
    from werkzeug.security import generate_password_hash
    pw = generate_password_hash(os.environ.get("DEMO_PASSWORD", "demo1234"))
    db.execute("""INSERT INTO users (email, name, role, clinic, password_hash, divisions) VALUES
                  ('cam@1lab.md', 'Andrei Lungu', 'tech', 'Untiladent Lab', ?, 'cam')""", (pw,))
    db.execute("""INSERT INTO users (email, name, role, clinic, phone, password_hash, division) VALUES
                  ('laborator@1lab.md', 'Tehn. Sergiu Ursu', 'doctor', 'DentArt Lab', '069111222', ?, 'cam')""", (pw,))
    db.execute("UPDATE users SET divisions='lab,cam' WHERE email='receptie@1lab.md'")
    cam_tech = db.execute("SELECT id FROM users WHERE email='cam@1lab.md'").fetchone()[0]
    partner = db.execute("SELECT id FROM users WHERE email='laborator@1lab.md'").fetchone()[0]
    intern = db.execute("SELECT id FROM users WHERE email=?", (INTERNAL_CLIENT_EMAIL,)).fetchone()[0]
    wt = {r["name"]: r for r in db.execute("SELECT * FROM work_types WHERE division='cam'")}
    year = today_local().year
    # lucrările demo cu prețuri CAM puse pe clinici devin comenzile laboratorului partener
    moved = db.execute("""SELECT c.id FROM cases c JOIN users u ON u.id=c.doctor_id
                          WHERE c.division='cam' AND u.division='lab' ORDER BY c.id""").fetchall()
    for k, r in enumerate(moved, 101):
        db.execute("UPDATE cases SET doctor_id=?, code=? WHERE id=?", (partner, f"1C-{year}-{k:04d}", r["id"]))
    plan = [(partner, "Zirconiu Multilayer", "14, 15, 16, 24, 25, 26", 6, "frezare", "productie", 2),
            (partner, "Titan frezat — bară", "", 1, "nou", "nou", 5),
            (intern, "Zirconiu — capă", "11, 21", 2, "sinterizare", "productie", 1),
            (partner, "Capă sinterizată metal (prelucrată)", "35, 36, 37", 3, "gata", "gata", -1)]
    for n, (doc, wname, teeth, qty, stage, status, due) in enumerate(plan, 1):
        w = wt.get(wname)
        if not w:
            continue
        price = round((w["price"] or 0) * qty, 2)
        cid = db.execute("""INSERT INTO cases (code, doctor_id, tech_id, patient_code, work_type_id, teeth, quantity, due_date,
                            status, price_total, variant, currency, stage, division)
                            VALUES (?,?,?,?,?,?,?,?,?,?,'stl',?,?, 'cam')""",
                         (f"1C-{year}-{n:04d}", doc, cam_tech if stage != "nou" else None, f"L-{300 + n}", w["id"], teeth, qty,
                          (today_local() + timedelta(days=due)).isoformat(), status, price, w["currency"], stage)).lastrowid
        db.execute("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency)
                      VALUES (?,0,?,?,?,'stl',?,?)""", (cid, w["id"], teeth, qty, price, w["currency"]))
        db.execute("INSERT INTO events (case_id, user_id, action) VALUES (?,?,'Comandă creată')", (cid, doc))
    return True


def log_event(case_id, action):
    ex("INSERT INTO events (case_id, user_id, action) VALUES (?,?,?)",
       (case_id, g.user["id"] if g.get("user") else None, action))


# --------------------------------------------------------------------------
# Autentificare, roluri, CSRF
# --------------------------------------------------------------------------
_booted = False


CANONICAL_HOST = os.environ.get("CANONICAL_HOST", "1lab.md")


@app.before_request
def perf_start():
    g._t0 = time.perf_counter()
    dbmod.STATS["n"] = 0
    dbmod.STATS["t"] = 0.0


@app.after_request
def security_headers(resp):
    """Antete de siguranță: pagina nu poate fi încadrată de alte site-uri (clickjacking), browserul nu ghicește
    tipul fișierelor, linkurile nu trimit adresa completă în afară, camera/microfonul doar pentru 1lab."""
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
    if not (request.path.startswith("/tv/") or request.path.startswith("/ecran/") or request.path.startswith("/static/")):
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
    if ON_VERCEL:
        h.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    if g.get("user") and request.endpoint not in ("static",) and (resp.mimetype or "").startswith("text/html"):
        h.setdefault("Cache-Control", "no-store")     # paginile cu date nu rămân în cache-ul browserului / proxy
    return resp


@app.after_request
def perf_log(resp):
    """Jurnal de viteză: durata cererii și câte interogări a făcut (vizibil în logurile Vercel și în DevTools)."""
    t0 = g.get("_t0")
    if t0 is not None and request.endpoint != "static":
        ms = (time.perf_counter() - t0) * 1000
        dbms = dbmod.STATS["t"] * 1000
        resp.headers["Server-Timing"] = f'app;dur={ms:.0f}, db;dur={dbms:.0f};desc="{dbmod.STATS["n"]} q"'
        if ON_VERCEL:
            print(f"perf {request.method} {request.path} {ms:.0f}ms db={dbms:.0f}ms q={dbmod.STATS['n']}", flush=True)
    return resp


@app.before_request
def canonical_host():
    """Pe producție, adresele tehnice *.vercel.app trimit la 1lab.md (aceeași pagină), ca toată lumea să lucreze pe un singur
    domeniu — altfel sesiunea și linkurile se împart între două adrese."""
    host = (request.host or "").split(":")[0].lower()
    if ON_VERCEL and os.environ.get("VERCEL_ENV") == "production" and host.endswith(".vercel.app") \
            and request.endpoint not in ("telegram_webhook", "healthz"):
        return redirect(f"https://{CANONICAL_HOST}{request.full_path.rstrip('?')}", code=308)


# ---------------------------------------------------------------- liniște noaptea: baza de date poate „adormi”
# Neon oprește baza după 5 minute fără nicio interogare (și atunci nu consumă ore de calcul). Ecranul TV (la 12 s)
# și notificările din colț (la 20 s) o țineau trează non-stop. În orele fără lucru, răspunsul lor se refolosește
# 10 minute fără să atingă baza — dacă pe acest server nu s-a modificat nimic între timp.
_POLL = {}            # cheie -> (moment, status, corp, tip)
_POLL_OK = {"tv": set(), "uid": set()}
_LAST_LOCAL_WRITE = [0.0]


def quiet_ttl():
    n = now_local()
    wd, hm = n.weekday(), n.hour * 60 + n.minute
    night = hm >= 21 * 60 + 45 or hm < 5 * 60 + 45
    weekend = (wd == 5 and hm >= 10 * 60) or (wd == 6 and hm < 20 * 60 + 30)
    return 600 if (night or weekend) else 0


def _poll_key():
    if request.method != "GET":
        return None
    if request.path.startswith("/tv/") and request.path.endswith("/date"):
        return ("tv", request.full_path)
    if request.path == "/cam/comenzi-1lab/noi.json":
        return ("noi", "")
    return None


@app.before_request
def quiet_poll():
    k = _poll_key()
    if not k:
        return None
    ttl = quiet_ttl()
    hit = _POLL.get(k)
    if not ttl or not hit or time.time() - hit[0] > ttl or _LAST_LOCAL_WRITE[0] > hit[0]:
        return None
    if k[0] == "tv" and request.path.split("/")[2] not in _POLL_OK["tv"]:
        return None
    if k[0] == "noi" and session.get("uid") not in _POLL_OK["uid"]:
        return None
    g._poll_cached = True
    return app.response_class(hit[2], status=hit[1], mimetype=hit[3])


@app.after_request
def quiet_poll_store(resp):
    k = _poll_key()
    if k and not g.get("_poll_cached") and resp.status_code == 200 and not resp.direct_passthrough:
        _POLL[k] = (time.time(), resp.status_code, resp.get_data(), resp.mimetype)
        if k[0] == "tv":
            _POLL_OK["tv"].add(request.path.split("/")[2])
        elif g.get("user"):
            _POLL_OK["uid"].add(g.user["id"])
        if len(_POLL) > 100:
            _POLL.clear()
    return resp


@app.before_request
def boot_and_sync():
    """La prima cerere: aduce baza de date din Blob (sau o creează). Apoi o ține sincronizată."""
    global _booted
    if request.endpoint == "static":
        return
    if dbmod.IS_PG:
        if not _booted:
            for attempt in range(3):
                try:
                    boot_pg()
                    break
                except Exception as e:  # noqa: BLE001 - la publicare, două servere pornesc deodată: blocaj reciproc → reîncercăm
                    if attempt == 2 or not any(t in type(e).__name__ for t in ("Deadlock", "LockNotAvailable", "SerializationFailure")):
                        raise
                    get_db().rollback()
                    time.sleep(0.6 + attempt)
            _booted = True
        return
    try:
        if not _booted:
            restored = storage.sync_db_down(db_path(), force=True)
            if not restored and not os.path.exists(db_path()):
                if storage.db_exists_remote():
                    raise storage.StorageUnavailable("baza de date există, dar nu a putut fi descărcată")
                if DEMO_MODE:
                    import demo
                    demo.seed(get_db(), init_db, upload_dir)
                    storage.state["db"] = "seeded"
                    if storage.ENABLED:
                        for f in q("SELECT case_id, stored_name FROM files"):
                            path = os.path.join(upload_dir(f["case_id"]), f["stored_name"])
                            if os.path.exists(path):
                                storage.push_file(f["case_id"], f["stored_name"], path)
                        storage.push_db(db_path())
                else:
                    init_db()
            init_db()  # creează tabelele noi, dacă lipsesc (nu atinge datele)
            if migrate():
                storage.push_db(db_path())
            _booted = True
        else:
            storage.sync_db_down(db_path(), force=request.method == "POST")
    except storage.StorageUnavailable:
        if not _booted or request.method == "POST":
            abort(503)  # nu scriem peste o bază de date pe care n-am putut-o verifica


DEMO_EMAILS = ("admin@1lab.md", "admin2@1lab.md", "tehnician@1lab.md", "tehnician2@1lab.md",
               "receptie@1lab.md", "doctor@1lab.md", "doctor2@1lab.md", "cam@1lab.md", "laborator@1lab.md")


def wipe_demo_once(db):
    """La ieșirea din modul demo, o singură dată: șterge toate datele de test (conturi, cazuri, plăți...).
    Rămân tabelele; lista de prețuri, manoperele și etapele se recreează imediat din migrări."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='demo_wiped'").fetchone():
        return False
    marks = ",".join("?" * len(DEMO_EMAILS))
    if db.execute(f"SELECT 1 FROM users WHERE email IN ({marks}) LIMIT 1", DEMO_EMAILS).fetchone():
        if dbmod.IS_PG:
            names = [r[0] for r in db.execute(
                """SELECT table_name FROM information_schema.tables
                   WHERE table_schema = current_schema() AND table_type='BASE TABLE' AND table_name <> 'app_meta'""")]
            if names:
                db.executescript("TRUNCATE " + ", ".join(f'"{n}"' for n in names) + " RESTART IDENTITY CASCADE")
        else:
            db.execute("PRAGMA foreign_keys = OFF")
            for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name <> 'app_meta'").fetchall():
                db.execute(f'DELETE FROM "{n}"')
            db.execute("PRAGMA foreign_keys = ON")
        app.logger.warning("Datele demo au fost șterse (ieșire din modul demo).")
    db.execute("INSERT INTO app_meta (k, v) VALUES ('demo_wiped', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    db.commit()
    return True


def boot_pg():
    """PostgreSQL (Neon): creează tabelele, la nevoie datele demo, apoi migrările. Datele stau în Neon, fișierele în Blob."""
    db = get_db()
    sha = os.environ.get("VERCEL_GIT_COMMIT_SHA", "")
    if sha and not DEMO_MODE:
        # aceeași versiune a fost deja pregătită de alt server: fără tabele / migrări la fiecare pornire
        try:
            row = db.execute("SELECT v FROM app_meta WHERE k='boot_sha'").fetchone()
            if row and row["v"] == sha:
                db.commit()
                if storage.state["db"] == "local":
                    storage.state["db"] = "postgres"
                return
        except Exception:  # noqa: BLE001 - baza nouă (fără app_meta): inițializare completă
            db.rollback()
    db.lock()
    try:
        init_db()
        if not DEMO_MODE:
            wipe_demo_once(db)
        if DEMO_MODE and not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            import demo
            demo.seed(db, init_db, upload_dir)
            storage.state["db"] = "seeded"
            if storage.ENABLED:
                for f in q("SELECT case_id, stored_name FROM files"):
                    path = os.path.join(upload_dir(f["case_id"]), f["stored_name"])
                    if os.path.exists(path):
                        storage.push_file(f["case_id"], f["stored_name"], path)
        migrate()
        db.commit()
        try:
            digital_model_backfill()
            scan_skip_backfill()
            fix_nou_in_lucru()
        except Exception as e:  # noqa: BLE001
            db.rollback()
            print("digital backfill error", repr(e), flush=True)
        if storage.ENABLED:   # încărcarea directă din browser: o pornim doar dacă tot drumul merge
            try:
                import blobsign
                res = blobsign.selftest(storage.PREFIX)
                if res.get("path"):
                    storage.delete(res["path"][len(storage.PREFIX):])
                pre_ok = str(res.get("preflight")) in ("200", "204") and res.get("preflight_allow") in ("*", "https://1lab.md")
                flags = {"put": bool(res.get("ok") and pre_ok), "get": bool(res.get("get") == 200 and res.get("get_cors")),
                         "test": {k: v for k, v in res.items() if k != "path"}}
                print("blob-direct", json.dumps(flags), flush=True)
                db.execute("DELETE FROM app_meta WHERE k='blob_direct'")
                db.execute("INSERT INTO app_meta (k, v) VALUES ('blob_direct', ?)", (json.dumps(flags),))
                db.commit()
            except Exception as e:  # noqa: BLE001
                db.rollback()
                print("blob-direct error", repr(e), flush=True)
        try:   # statistici de stocare în jurnal (o dată pe versiune)
            st = db.execute("""SELECT pg_database_size(current_database()) AS dbsize,
                                      (SELECT COUNT(*) FROM files) AS nf, (SELECT COALESCE(SUM(size),0) FROM files) AS sf,
                                      (SELECT COUNT(*) FROM inbox_files) AS ni, (SELECT COALESCE(SUM(size),0) FROM inbox_files) AS si,
                                      (SELECT COUNT(*) FROM cases) AS nc""").fetchone()
            tops = db.execute("""SELECT relname, pg_total_relation_size(relid) AS b FROM pg_catalog.pg_statio_user_tables
                                 ORDER BY 2 DESC LIMIT 6""").fetchall()
            print("storage-stats db=%.1fMB files=%d (%.2fGB) inbox=%d (%.2fGB) cases=%d top=%s" % (
                st["dbsize"] / 1048576, st["nf"], st["sf"] / 1073741824, st["ni"], st["si"] / 1073741824, st["nc"],
                ", ".join(f'{t["relname"]}:{t["b"] / 1048576:.1f}MB' for t in tops)), flush=True)
            db.commit()
        except Exception as e:  # noqa: BLE001
            db.rollback()
            print("storage-stats error", e, flush=True)
        if sha and not DEMO_MODE:
            try:   # alt server pornit în paralel poate să-l fi scris deja
                db.execute("DELETE FROM app_meta WHERE k='boot_sha'")
                db.execute("INSERT INTO app_meta (k, v) VALUES ('boot_sha', ?)", (sha,))
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
        if storage.state["db"] == "local":
            storage.state["db"] = "postgres"
    except Exception:
        db.rollback()
        raise
    finally:
        db.unlock()


@app.after_request
def push_changes(resp):
    if dbmod.IS_PG:
        return resp
    if request.method == "POST" and resp.status_code < 400 and "db" in g:
        storage.push_db(db_path())
    return resp


def lang_ru():
    u = g.get("user")
    return bool(u) and u["role"] == "tech" and "lang" in u.keys() and u["lang"] == "ru"


@app.after_request
def translate_ru(resp):
    """Tehnicienii care au ales rusa primesc paginile traduse (datele scrise de oameni rămân cum sunt)."""
    try:
        if lang_ru() and request.endpoint not in ("cad_align", "cad_index", "cad_separare") and resp.status_code < 400 and resp.mimetype == "text/html" and not resp.direct_passthrough:
            resp.set_data(i18n_ru.translate_html(resp.get_data(as_text=True)))
    except Exception as e:  # traducerea nu trebuie să strice pagina
        app.logger.warning("ru translate: %s", e)
    return resp


@app.route("/healthz")
def healthz():
    return {"ok": True, "storage": storage.state["backend"], "db": storage.state["db"],
            "database": "postgres" if dbmod.IS_PG else "sqlite",
            "error": (storage.state["error"] or "").split(":")[0] or None}


@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        user = q("SELECT * FROM users WHERE id=? AND active=1", (uid,), one=True)
        if user:
            g.user = user
        else:
            session.clear()
    # bucățile de fișier: doar utilizator logat, se folosesc numai prin formularul final (care are CSRF)
    if request.method == "POST" and request.endpoint not in ("telegram_webhook", "upload_chunk"):
        token = request.form.get("csrf_token", "")
        if not token or token != session.get("csrf_token"):
            app.logger.warning("csrf mismatch on %s (session has token: %s, form has token: %s)",
                               request.path, bool(session.get("csrf_token")), bool(token))
            abort(400, "Sesiune expirată. Reîncarcă pagina și încearcă din nou.")


_static_ver = {}
START_TIME = time.time()


@app.url_defaults
def static_version(endpoint, values):
    """?v=<hash> la fișierele statice, ca browserul să ia mereu ultima versiune după o actualizare."""
    if endpoint == "static" and "filename" in values and "v" not in values and not values["filename"].startswith("brand/"):
        fn = values["filename"]
        if fn not in _static_ver:
            try:
                with open(os.path.join(app.static_folder, fn), "rb") as fh:
                    _static_ver[fn] = hashlib.md5(fh.read()).hexdigest()[:10]
            except OSError:  # pe Vercel fișierele din public/ sunt la CDN, nu lângă funcție
                _static_ver[fn] = (os.environ.get("VERCEL_GIT_COMMIT_SHA") or os.environ.get("VERCEL_DEPLOYMENT_ID")
                                   or str(int(START_TIME)))[:10]
        if _static_ver[fn]:
            values["v"] = _static_ver[fn]


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        return view(*a, **kw)
    return wrapped


def roles_required(*roles):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if g.user["role"] not in roles:
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


@app.route("/parte/<div>")
@login_required
def switch_div(div):
    if div not in user_divs():
        abort(404)
    session["div"] = div
    nxt = request.args.get("next") or ""
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("/cazuri/") else url_for("cases"))


def is_lab():
    """Orice cont din echipa laboratorului (nu doctor)."""
    return g.user is not None and g.user["role"] in STAFF_ROLES


def sees_own_pay(u=None):
    """„Manoperele mele” (salariul pe manopere) — doar pentru cei care lucrează la 1LAB; la 1LAB CAM salariul e fix."""
    return can("salaries") or "lab" in user_divs(u)


def user_divs(u=None):
    """Părțile la care are acces utilizatorul, în ordine (lab, cam)."""
    u = u if u is not None else g.get("user")
    if not u:
        return ["lab"]
    if u["role"] == "doctor":
        return [u["division"] if u["division"] in DIVISIONS else "lab"]
    if u["role"] == "admin" and u["is_owner"]:
        return list(DIVISIONS)
    have = {d.strip() for d in (u["divisions"] or "").split(",")}
    return [d for d in DIVISIONS if d in have] or ["lab"]


def cur_div():
    """Partea în care lucrează acum utilizatorul (aleasă din butoanele de sub logo)."""
    allowed = user_divs()
    d = session.get("div")
    return d if d in allowed else allowed[0]


def DIV():
    return DIVISIONS[cur_div()]


def is_owner(u=None):
    u = u if u is not None else g.get("user")
    return bool(u and u["role"] == "admin" and u["is_owner"])


def user_perms(u):
    if not u or u["role"] == "doctor":
        return set()
    if is_owner(u):
        return set(PERM_KEYS)
    perms = None
    if u["perms"]:
        try:
            perms = {p for p in json.loads(u["perms"]) if p in PERM_KEYS}
        except ValueError:
            pass
    if perms is None:
        perms = set(ROLE_DEFAULT_PERMS.get(u["role"], []))
    if u["role"] != "admin":
        perms.discard("case_prices")  # prețul clientului pe caz îl văd doar administratorii
    perms -= OWNER_ONLY_PERMS  # salarii, rapoarte, totaluri și finanțe: doar administratorul principal
    return perms


def can(*perms):
    """Utilizatorul curent are cel puțin unul dintre drepturi."""
    if g.get("user") is None:
        return False
    if "perms_cache" not in g:
        g.perms_cache = user_perms(g.user)
    return any(p in g.perms_cache for p in perms)


def perm_required(*perms):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if not can(*perms):
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


def get_case_or_404(case_id):
    c = q("""SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, d.phone AS doctor_phone,
                    t.name AS tech_name, COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name, w.unit AS work_unit, w.price_cad AS work_price_cad
             FROM cases c
             JOIN users d ON d.id = c.doctor_id
             LEFT JOIN users t ON t.id = c.tech_id
             LEFT JOIN work_types w ON w.id = c.work_type_id
             WHERE c.id=?""", (case_id,), one=True)
    if c is None:
        abort(404)
    if g.user["role"] == "doctor" and c["doctor_id"] != g.user["id"] and c["created_by"] != g.user["id"]:
        abort(404)  # doctorii nu văd cazurile altor doctori (doar pe ale lor și pe cele trimise de ei pentru un coleg)
    if is_lab():
        if c["division"] not in user_divs():
            # Excepție: echipa 1LAB CAM vede și lucrează cazurile 1LAB ajunse la „Producție CAM” (sau deja trecute pe acolo)
            if not (c["division"] == "lab" and "cam" in user_divs() and lab_case_for_cam(c)):
                abort(404)  # angajatul nu are acces la partea respectivă
        else:
            session["div"] = c["division"]  # deschizi o comandă CAM → meniul trece pe 1LAB CAM
    return c


# --------------------------------------------------------------------------
# Etape de producție și notificări
# --------------------------------------------------------------------------
def public_url(path):
    base = (os.environ.get("PUBLIC_URL") or (f"https://{CANONICAL_HOST}" if ON_VERCEL else request.url_root)).rstrip("/")
    return base + path


def case_line(c):
    work = c["work_name"] or "lucrare"
    many = c["quantity"] > 1 and not c["work_summary"]
    return f"Pacient {c['patient_code']} · {work}" + (f" ×{c['quantity']}" if many else "")


def send_to_user(u, case_id, title, lines, link=None, link_label="Deschide în 1LAB"):
    """Trimite pe canalele alese de utilizator și notează rezultatul în jurnal."""
    sent = []
    if u["notify_email"] and u["email"] and notify.email_ready():
        sent.append(("email",) + notify.send_email(u["email"], title, title, lines, link, link_label))
    if u["notify_telegram"] and u["tg_chat_id"] and notify.telegram_ready():
        sent.append(("telegram",) + notify.send_telegram(u["tg_chat_id"], title, lines, link, link_label))
    for channel, ok, info in sent:
        ex("INSERT INTO notif_log (user_id, case_id, channel, title, ok, error) VALUES (?,?,?,?,?,?)",
           (u["id"], case_id, channel, title[:200], 1 if ok else 0, "" if ok else info))
    return sent


DOCTOR_MESSAGES = {
    "primit": ("Lucrarea {code} a fost primită", "Laboratorul a început lucrul. Te anunțăm când designul e gata."),
    "aprobare": ("Designul pentru {code} așteaptă aprobarea ta", "Verifică modelul 3D și aprobă sau cere corecturi."),
    "livrat": ("Lucrarea {code} a fost livrată", "Lucrarea a plecat spre clinică."),
}


def notify_doctor(c, event, extra=None):
    d = q("SELECT * FROM users WHERE id=? AND active=1", (c["doctor_id"],), one=True)
    if not d:
        return
    if event == "comentariu":
        title, lines = f"Mesaj nou de la 1LAB · {c['code']}", [case_line(c), "", extra or ""]
    else:
        t, line = DOCTOR_MESSAGES[event]
        title, lines = t.format(code=c["code"]), [case_line(c), line]
    send_to_user(d, c["id"], title, lines, public_url(url_for("case_detail", case_id=c["id"])),
                 "Vezi designul" if event == "aprobare" else "Deschide lucrarea")


def notify_lab(c, title, lines):
    """Administratorii + tehnicianul responsabil (fără cel care a făcut acțiunea)."""
    me = g.user["id"] if g.get("user") else None
    users = q("""SELECT * FROM users WHERE active=1 AND id != ? AND (role IN ('admin','reception') OR id=?)""", (me or 0, c["tech_id"] or 0))
    link = public_url(url_for("case_detail", case_id=c["id"]))
    for u in users:
        send_to_user(u, c["id"], title, lines, link, "Deschide lucrarea")


def qc_needed(c):
    """Lucrare 1LAB care n-a trecut încă de controlul calitate final."""
    return c["division"] == "lab" and ("qc_status" not in c.keys() or c["qc_status"] != "ok")


def move_case(c, new_status, new_stage, note=""):
    """Schimbă statusul (vizibil doctorului) și etapa internă, cu istoric și notificări."""
    if new_status == "livrat" and c["status"] != "livrat" and qc_needed(c):
        if has_request_context() and g.get("user") and case_late(c) and qc_can(c):
            # închidere din urmă: lucrare cu termen depășit, deja livrată fizic — se marchează și verificată
            ex("UPDATE cases SET qc_status='ok', qc_by=?, qc_at=datetime('now'), qc_note=? WHERE id=?",
               (g.user["id"], "închis din urmă (termen depășit)", c["id"]))
            log_event(c["id"], "Control calitate: închis din urmă (termen depășit, deja livrată)")
        else:
            flash(f"{c['code']}: nu se poate elibera înainte de controlul calitate final (Dorin).", "error")
            return False
    old_status, old_stage = c["status"], c["stage"]
    ex("UPDATE cases SET status=?, stage=?, updated_at=datetime('now') WHERE id=?", (new_status, new_stage, c["id"]))
    if new_status not in ("gata", "livrat") and "qc_status" in c.keys() and c["qc_status"] == "ok":
        ex("UPDATE cases SET qc_status='' WHERE id=?", (c["id"],))   # lucrarea s-a întors în lucru: se verifică din nou
    redo_open = "redo_open" in c.keys() and c["redo_open"]
    if new_status in BILLABLE:
        ex("UPDATE cases SET done_at=datetime('now') WHERE id=? AND done_at IS NULL", (c["id"],))
        if redo_open:  # refacerea s-a terminat: cazul se arhivează din nou
            ex("UPDATE cases SET redo_open=0 WHERE id=?", (c["id"],))
            ex("UPDATE case_reopens SET closed_at=datetime('now') WHERE case_id=? AND closed_at IS NULL", (c["id"],))
            log_event(c["id"], f"Refacerea #{c['redo_count']} s-a încheiat: {STATUS_LABEL[new_status]}")
    elif not redo_open:
        ex("UPDATE cases SET done_at=NULL WHERE id=?", (c["id"],))  # cazul s-a întors în lucru
        # (la refacere rămâne data inițială: lucrarea a fost deja facturată o dată, în luna ei)
    if new_stage != old_stage and is_lab():
        log_event(c["id"], f"Etapă: {STAGE_LABEL.get(old_stage, '—')} → {STAGE_LABEL.get(new_stage, '—')}")
    elif new_status != old_status:
        log_event(c["id"], f"Status: {STATUS_LABEL[old_status]} → {STATUS_LABEL[new_status]}")
    if note:
        ex("INSERT INTO comments (case_id, user_id, body) VALUES (?,?,?)", (c["id"], g.user["id"], note[:5000]))
    if new_status == old_status:
        return
    if is_lab():
        if new_status in DOCTOR_MESSAGES:
            notify_doctor(c, new_status)
        elif note:
            notify_doctor(c, "comentariu", note)
    else:  # acțiunea doctorului
        what = {"productie": f"Designul pentru {c['code']} a fost aprobat",
                "corecturi": f"Corecturi cerute la {c['code']}",
                "anulat": f"Cazul {c['code']} a fost anulat de doctor"}.get(new_status)
        if what:
            notify_lab(c, what, [case_line(c), f"Doctor: {c['doctor_name']}"] + ([f"„{note}”"] if note else []))


def stage_for_status(c, status):
    if status in STAGE_STATUS:
        return status
    if status == "productie":
        return c["stage"] if c["stage"] in PROD_STAGES else PROD_STAGES[0]
    if status == "corecturi":
        return "design"
    return c["stage"]


def next_stage(c):
    """Etapa următoare la scanare. Lucrările din STL-ul clientului sar peste design și aprobare."""
    cur = c["stage"] or c["status"]
    if c["status"] == "corecturi":
        return "aprobare"
    if cur not in STAGE_KEYS or cur == "livrat":
        return None
    nxt = STAGE_KEYS[STAGE_KEYS.index(cur) + 1]
    if c["variant"] == "stl" and nxt in ("design", "aprobare"):
        nxt = PROD_STAGES[0]
    return nxt


@app.context_processor
def inject_globals():
    return dict(csrf_token=csrf_token, ROLES=ROLES, STATUSES=STATUSES,
                STATUS_LABEL=STATUS_LABEL, FILE_KINDS=FILE_KINDS,
                FILE_KIND_LABEL=FILE_KIND_LABEL, is_lab=is_lab, can=can, sees_own_pay=sees_own_pay, link_items=filelinks.load, strip_links=filelinks.strip_links, links_from=filelinks.items_from, OWNER_ONLY_PERMS=OWNER_ONLY_PERMS, is_owner=is_owner, can_edit_case=can_edit_case, lang_ru=lang_ru, ru_dict=i18n_ru.client_dict, today=today_local().isoformat(),
                CURRENCIES=CURRENCIES, VARIANTS=VARIANTS, STAGES=STAGES, STAGE_LABEL=STAGE_LABEL,
                DIVISIONS=DIVISIONS, user_divs=user_divs, cur_div=cur_div, DIV=DIV,
                DEMO_MODE=DEMO_MODE, PERSISTENT=storage.ENABLED, BLOB_DIRECT_PUT=bool(g.get("user") and storage.ENABLED and blob_direct_flags().get("put")), DEMO_PW_PUBLIC=not os.environ.get("DEMO_PASSWORD"), MAX_MB=app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024))


@app.template_filter("size")
def fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


CURRENCIES = ("MDL", "EUR")
CURRENCY_SYMBOL = {"EUR": "€", "MDL": "MDL"}


@app.template_filter("money")
def fmt_money(v, cur="MDL"):
    return f"{(v or 0):,.2f}".replace(",", " ") + " " + CURRENCY_SYMBOL.get(cur or "MDL", cur)


@app.template_filter("moneys")
def fmt_moneys(d):
    """{moneda: sumă} -> „1 200.00 MDL · 35.00 €”"""
    parts = [fmt_money(v, c) for c, v in sorted((d or {}).items()) if v]
    return " · ".join(parts) or fmt_money(0)


def client_prices(doctor_id):
    """Prețurile unui client pentru fiecare lucrare: {work_type_id: {"price", "price_cad", "custom"}}.

    Ordinea: prețul personalizat al clientului → reducerea generală a clientului (%) → lista generală.
    Un preț CAD personalizat contează doar dacă lucrarea are variantă CAD în lista generală.
    """
    disc = 0.0
    if doctor_id:
        u = q("SELECT discount FROM users WHERE id=?", (doctor_id,), one=True)
        disc = (u["discount"] or 0) if u else 0
    custom = {r["work_type_id"]: r for r in q("SELECT * FROM client_prices WHERE doctor_id=?", (doctor_id or 0,))}
    k = 1 - disc / 100
    out = {}
    for w in q("SELECT id, price, price_cad FROM work_types"):
        c = custom.get(w["id"])
        p = c["price"] if c and c["price"] is not None else round(w["price"] * k, 2)
        pc = None
        if w["price_cad"] is not None:
            pc = c["price_cad"] if c and c["price_cad"] is not None else round(w["price_cad"] * k, 2)
        out[w["id"]] = {"price": p, "price_cad": pc,
                        "custom": bool(c and (c["price"] is not None or c["price_cad"] is not None)),
                        "discounted": bool(disc) and not (c and c["price"] is not None)}
    return out


def unit_price(wt, variant, doctor_id=None):
    """Prețul pe unitate pentru client și varianta efectivă (STL = doar producție, CAD = design + producție)."""
    p = client_prices(doctor_id).get(wt["id"]) if doctor_id else None
    price = p["price"] if p else wt["price"]
    price_cad = p["price_cad"] if p else wt["price_cad"]
    if variant == "stl" or price_cad is None:
        return price, variant
    return price_cad, "cad"


@app.template_filter("phones")
def fmt_phones(s):
    out = []
    for p in (s or "").replace(";", ",").split(","):
        d = "".join(ch for ch in p if ch.isdigit())
        if not d:
            continue
        if d.startswith("373") and len(d) == 11:
            out.append(("+" + d, f"+373 {d[3:5]} {d[5:8]} {d[8:]}"))
        else:
            out.append(("+" + d if len(d) > 9 else d, p.strip()))
    return out


@app.template_filter("split")
def fmt_split(s):
    return [x.strip() for x in (s or "").replace(";", ",").split(",") if x.strip()]


@app.template_filter("mdl")
def fmt_mdl(v):
    if v is None:
        return "—"
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.1f}".replace(".", ",") + " mil. MDL"
    return f"{v:,.0f}".replace(",", " ") + " MDL"


@app.template_filter("dt")
def fmt_dt(s):
    if not s:
        return ""
    try:
        return to_local(datetime.fromisoformat(s)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return s


@app.template_filter("hm")
def fmt_hm(s):
    """Doar ora locală: „14:35”."""
    try:
        return to_local(datetime.fromisoformat(s)).strftime("%H:%M") if s else ""
    except ValueError:
        return s


def clean_time(v):
    """„9:5” / „09:05” → „09:05”; altceva → „”."""
    v = (v or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", v)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return ""
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def due_text(c):
    """„Termen: 05.12.2026 · fixare la 14:30” pentru notificări."""
    if not c["due_date"]:
        return "Fără termen"
    return f"Termen: {fmt_d(c['due_date'])}" + (f" · fixare la {c['due_time']}" if c["due_time"] else "")


@app.template_filter("d")
def fmt_d(s):
    if not s:
        return "—"
    try:
        d = datetime.fromisoformat(s)
        return (to_local(d) if len(s) > 10 else d).strftime("%d.%m.%Y")
    except ValueError:
        return s


@app.route("/configurare", methods=["GET", "POST"])
def first_setup():
    """O singură dată: creează contul administratorului principal pe o platformă nouă (fără date demo).
    Pagina merge doar cu codul din variabila SETUP_TOKEN și doar cât timp nu există niciun administrator."""
    import hmac
    token = os.environ.get("SETUP_TOKEN", "")
    given = request.values.get("cod", "")
    if DEMO_MODE or not token or not hmac.compare_digest(given, token):
        abort(404)
    if q("SELECT 1 FROM users WHERE role='admin'", one=True):
        flash("Administratorul principal există deja. Intră în cont.", "ok")
        return redirect(url_for("login"))
    error = None
    if request.method == "POST":
        f = request.form
        email = f.get("email", "").strip().lower()
        name = f.get("name", "").strip()
        pw = f.get("password", "")
        if not email or "@" not in email or not name:
            error = "Completează numele și emailul."
        elif len(pw) < 10:
            error = "Parola trebuie să aibă cel puțin 10 caractere."
        elif pw != f.get("password2", ""):
            error = "Parolele nu coincid."
        else:
            ex("""INSERT INTO users (email, name, role, clinic, password_hash, is_owner, divisions)
                  VALUES (?, ?, 'admin', '1LAB', ?, 1, 'lab,cam')""",
               (email, name, generate_password_hash(pw)))
            flash("Contul de administrator principal a fost creat. Intră cu emailul și parola alese.", "ok")
            return redirect(url_for("login"))
    return render_template("setup.html", error=error, cod=given)


# ---- Am uitat parola: doar pentru echipă (tehnicieni, recepție, admini din 1LAB și 1LAB CAM), nu pentru clienți ----
RESET_MAX_AGE = 3600  # linkul e valabil o oră


def _reset_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.secret_key, salt="parola-uitata")


def _reset_fp(user):
    # amprenta parolei actuale: după schimbare, linkul vechi nu mai merge (o singură folosire)
    return hashlib.sha256((user["password_hash"] or "").encode()).hexdigest()[:16]


def _reset_user(token):
    try:
        data = _reset_serializer().loads(token, max_age=RESET_MAX_AGE)
    except Exception:
        return None
    user = q("SELECT * FROM users WHERE id=? AND active=1", (data.get("u"),), one=True)
    if not user or user["role"] not in STAFF_ROLES or data.get("h") != _reset_fp(user):
        return None
    return user


@app.route("/parola-uitata", methods=["GET", "POST"])
def forgot_password():
    sent = False
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:160]
        user = q("SELECT * FROM users WHERE email=? AND active=1", (email,), one=True) if email else None
        if login_blocked("", client_ip()):
            user = None
        else:
            login_fail_add("reset:" + email, client_ip())   # contează la limita pe adresa IP
        if user and user["role"] in STAFF_ROLES:
            key = f"pwreset:{user['id']}"
            last = q("SELECT v FROM app_meta WHERE k=?", (key,), one=True)
            now = int(time.time())
            if not last or now - int(last["v"] or 0) > 120:  # cel mult un email la 2 minute
                if last:
                    ex("UPDATE app_meta SET v=? WHERE k=?", (str(now), key))
                else:
                    ex("INSERT INTO app_meta (k, v) VALUES (?, ?)", (key, str(now)))
                token = _reset_serializer().dumps({"u": user["id"], "h": _reset_fp(user)})
                ok, info = notify.send_reset_email(user["email"], (user["name"] or "").split()[0] if user["name"] else "",
                                                   public_url(url_for("reset_password", token=token)))
                if not ok:
                    app.logger.warning("email resetare neexpediat pentru user %s: %s", user["id"], info)
        # același răspuns pentru orice adresă (nu dezvăluim cine are cont)
        sent = True
    return render_template("forgot_password.html", sent=sent)


@app.route("/parola-noua/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = _reset_user(token)
    if not user:
        return render_template("reset_password.html", invalid=True, error=None, email=None)
    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        if len(pw) < 8:
            error = "Parola trebuie să aibă minim 8 caractere."
        elif pw != request.form.get("password2", ""):
            error = "Parolele nu coincid."
        else:
            ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), user["id"]))
            session.clear()
            flash("Parola a fost schimbată. Intră cu parola nouă.", "ok")
            return redirect(url_for("login"))
    return render_template("reset_password.html", invalid=False, error=error, email=user["email"])


LOGIN_MAX_EMAIL, LOGIN_MAX_IP, LOGIN_WINDOW_MIN = 5, 30, 15   # tot laboratorul iese pe aceeași adresă IP


def client_ip():
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()[:60]


def login_blocked(email, ip):
    """Contra ghicirii parolei: după 5 încercări greșite pe un cont (sau 30 de pe aceeași adresă IP)
    în 15 minute, autentificarea se blochează temporar."""
    since = (datetime.utcnow() - timedelta(minutes=LOGIN_WINDOW_MIN)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        ne = q("SELECT COUNT(*) AS n FROM login_fail WHERE email=? AND at>?", (email, since), one=True)["n"] if email else 0
        ni = q("SELECT COUNT(*) AS n FROM login_fail WHERE ip=? AND at>?", (ip, since), one=True)["n"] if ip else 0
    except Exception:  # noqa: BLE001
        get_db().rollback()
        return False
    return ne >= LOGIN_MAX_EMAIL or ni >= LOGIN_MAX_IP


def login_fail_add(email, ip):
    try:
        ex("INSERT INTO login_fail (email, ip) VALUES (?,?)", (email[:160], ip))
        if random.random() < 0.05:   # curățenie din când în când
            ex("DELETE FROM login_fail WHERE at<?", ((datetime.utcnow() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),))
        since = (datetime.utcnow() - timedelta(minutes=LOGIN_WINDOW_MIN)).strftime("%Y-%m-%d %H:%M:%S")
        n = q("SELECT COUNT(*) AS n FROM login_fail WHERE email=? AND at>?", (email, since), one=True)["n"]
        if n == LOGIN_MAX_EMAIL:
            print(f"securitate: cont blocat temporar după {n} parole greșite: {email} ip={ip}", flush=True)
    except Exception:  # noqa: BLE001
        get_db().rollback()


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        ip = client_ip()
        if login_blocked(email, ip):
            flash(f"Prea multe încercări greșite. Din motive de siguranță, autentificarea e blocată {LOGIN_WINDOW_MIN} minute. "
                  "Dacă ți-ai uitat parola, folosește „Am uitat parola”.", "error")
            return render_template("login.html"), 429
        user = q("SELECT * FROM users WHERE email=?", (email,), one=True)
        if user and user["active"] and check_password_hash(user["password_hash"], pw):
            ex("DELETE FROM login_fail WHERE email=?", (email,))
            session.clear()
            session["uid"] = user["id"]
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        login_fail_add(email, ip)
        flash("Email sau parolă greșită.", "error")
    return render_template("login.html")


# Pagina publică are și versiune rusă: /ru și /ru/parteneriat (platforma rămâne în română)
PUB_ALT = {"index": "index_ru", "index_ru": "index", "partner_apply": "partner_apply_ru", "partner_apply_ru": "partner_apply"}


def is_ru():
    return (request.endpoint or "").endswith("_ru")


@app.context_processor
def inject_pub_lang():
    ru = is_ru()
    return dict(ru=ru, t=lambda ro_txt, ru_txt: Markup(ru_txt if ru else ro_txt),
                home_url=url_for("index_ru" if ru else "index"),
                partner_url=url_for("partner_apply_ru" if ru else "partner_apply"),
                alt_lang_url=url_for(PUB_ALT[request.endpoint]) if request.endpoint in PUB_ALT else None)


@app.route("/parteneriat", methods=["GET", "POST"])
@app.route("/ru/parteneriat", methods=["GET", "POST"], endpoint="partner_apply_ru")
def partner_apply():
    """Cererea unei clinici noi de a deveni parteneră. Contul îl creează laboratorul."""
    import reports
    sent = False
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        f = request.form
        if f.get("website"):  # câmp ascuns pentru roboți
            return redirect(url_for(request.endpoint, ok=1))
        clinic, contact = f.get("clinic", "").strip()[:160], f.get("contact", "").strip()[:120]
        phone, email = f.get("phone", "").strip()[:40], f.get("email", "").strip().lower()[:160]
        if not clinic or not contact or not (phone or email):
            flash("Укажите название клиники, контактное лицо и телефон или email." if is_ru() else
                  "Completați denumirea clinicii, persoana de contact și un telefon sau email.", "error")
        else:
            recent = q("SELECT COUNT(*) n FROM partner_requests WHERE created_at > datetime('now','-1 hour')", one=True)["n"]
            if recent < 20:
                ex("""INSERT INTO partner_requests (clinic, contact, phone, email, city, message) VALUES (?,?,?,?,?,?)""",
                   (clinic, contact, phone, email, f.get("city", "").strip()[:80], f.get("message", "").strip()[:2000]))
                link = public_url(url_for("admin_users", tab="cereri"))
                for u in q("SELECT * FROM users WHERE active=1 AND role IN ('admin','reception')"):
                    if "users" in user_perms(u):
                        send_to_user(u, None, f"Cerere de parteneriat: {clinic}",
                                     [f"Contact: {contact}", " · ".join(x for x in (phone, email) if x),
                                      f.get("city", "").strip(), f.get("message", "").strip()[:400]]
                                     + (["(cerere din versiunea rusă a site-ului)"] if is_ru() else []), link, "Vezi cererea")
            return redirect(url_for(request.endpoint, ok=1))
    if request.args.get("ok"):
        sent = True
    return render_template("partner.html", LAB=reports.LAB, sent=sent, form=form)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/cont/limba", methods=["POST"])
@login_required
def set_lang():
    if g.user["role"] != "tech":
        abort(403)
    lang = "ru" if request.form.get("lang") == "ru" else "ro"
    ex("UPDATE users SET lang=? WHERE id=?", (lang, g.user["id"]))
    flash("Язык интерфейса: русский." if lang == "ru" else "Limba interfeței: română.", "ok")
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") else url_for("account"))


# ---------------------------------------------------------------- Politica de confidențialitate, Termeni, acceptare
LEGAL_FIELDS = ("company", "idno", "address", "email", "phone", "date", "court", "ret_partner", "ret_account",
                "ret_cases", "ret_logs", "breach_hours", "notice_days")


def legal_settings():
    if "_legal" not in g:
        row = q("SELECT v FROM app_meta WHERE k='legal'", one=True)
        try:
            d = json.loads(row["v"]) if row else {}
        except ValueError:
            d = {}
        d.setdefault("published", False)
        d.setdefault("version", 0)
        g._legal = d
    return g._legal


@app.context_processor
def inject_legal():
    return dict(daily_left=daily_left, qc_can=qc_can, qc_full=qc_full, qc_left=qc_left, mods_left=mods_left, mods_scope=mods_scope, legal_published=lambda: bool(legal_settings().get("published")))


def _legal_page(kind):
    L = legal_settings()
    if not L.get("published") and not is_owner():
        abort(404)
    return render_template("legal_page.html", kind=kind, L=L)


@app.route("/confidentialitate")
def legal_privacy():
    return _legal_page("policy")


@app.route("/termeni")
def legal_terms():
    return _legal_page("terms")


TERMS_FREE = {"legal_accept", "legal_privacy", "legal_terms", "logout", "static", "manifest", "web_manifest", "healthz",
              "upload_chunk", "favicon"}


@app.before_request
def require_terms():
    """Clienții (medici, clinici, laboratoare-client) acceptă Termenii și Acordul de prelucrare o dată pe versiune."""
    u = g.get("user")
    if not u or u["role"] != "doctor" or request.endpoint in TERMS_FREE or request.method != "GET" \
            or u["email"] == INTERNAL_CLIENT_EMAIL:
        return
    if request.endpoint and request.endpoint.startswith("static"):
        return
    L = legal_settings()
    if L.get("published") and int(u["terms_ver"] or 0) < int(L.get("version") or 0):
        return redirect(url_for("legal_accept", next=request.full_path.rstrip("?")))


@app.route("/acceptare", methods=["GET", "POST"])
@login_required
def legal_accept():
    L = legal_settings()
    nxt = request.values.get("next") or url_for("index")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = url_for("index")
    if not L.get("published"):
        return redirect(nxt)
    if request.method == "POST":
        if not request.form.get("ok"):
            flash("Bifați căsuța de acord ca să continuați.", "error")
            return redirect(url_for("legal_accept", next=nxt))
        ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()[:60]
        ex("UPDATE users SET terms_ver=?, terms_at=datetime('now'), terms_ip=? WHERE id=?", (int(L["version"]), ip, g.user["id"]))
        return redirect(nxt)
    return render_template("legal_accept.html", L=L, nxt=nxt)


@app.route("/admin/date-juridice", methods=["GET", "POST"])
@login_required
def admin_legal():
    """Datele firmei din Politica de confidențialitate și Termeni; publicarea și cererea de acceptare."""
    if not is_owner():
        abort(403)
    L = dict(legal_settings())
    if request.method == "POST":
        f = request.form
        for k in LEGAL_FIELDS:
            L[k] = f.get(k, "").strip()[:300]
        was = bool(L.get("published"))
        L["published"] = bool(f.get("published"))
        if L["published"] and (not was or f.get("reaccept") or not L.get("version")):
            L["version"] = int(L.get("version") or 0) + 1   # clienții acceptă (din nou) la următoarea intrare
        ex("DELETE FROM app_meta WHERE k='legal'")
        ex("INSERT INTO app_meta (k, v) VALUES ('legal', ?)", (json.dumps(L, ensure_ascii=False),))
        g.pop("_legal", None)
        flash("Am salvat." + (" Paginile sunt publice; clienții vor accepta Termenii la următoarea intrare." if L["published"] and not was else ""), "ok")
        return redirect(url_for("admin_legal"))
    missing = [lab for k, lab in (("company", "denumirea juridică"), ("idno", "IDNO"), ("address", "adresa"),
                                  ("email", "emailul pentru date personale"), ("date", "data publicării")) if not L.get(k)]
    clients = q("""SELECT id, name, clinic, email, terms_ver, terms_at FROM users WHERE role='doctor' AND active=1 AND email!=?
                   ORDER BY terms_at IS NULL, terms_at DESC, name""", (INTERNAL_CLIENT_EMAIL,))
    return render_template("admin/legal.html", L=L, missing=missing, clients=clients)


@app.route("/cont", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        old, new = request.form.get("old", ""), request.form.get("new", "")
        if not check_password_hash(g.user["password_hash"], old):
            flash("Parola actuală este greșită.", "error")
        elif len(new) < 8:
            flash("Parola nouă trebuie să aibă minim 8 caractere.", "error")
        else:
            ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), g.user["id"]))
            flash("Parola a fost schimbată.", "ok")
            return redirect(url_for("account"))
    return render_template("account.html", email_ready=notify.email_ready(),
                           telegram_ready=notify.telegram_ready(), bot=notify.bot_name())


# --------------------------------------------------------------------------
# Cazuri
# --------------------------------------------------------------------------
@app.route("/favicon.ico")
def favicon():
    # Safari și browserele vechi caută iconița aici, nu în SVG
    return send_from_directory(os.path.join(app.static_folder, "brand"), "favicon.ico", mimetype="image/x-icon",
                               max_age=86400)


@app.route("/manifest.webmanifest")
def web_manifest():
    """Pentru „Adaugă pe ecranul principal”: iconița 1LAB în loc de o captură a paginii."""
    icon = lambda n, sz: {"src": url_for("static", filename=f"brand/{n}"), "sizes": sz, "type": "image/png"}
    return jsonify(name="1LAB", short_name="1LAB", start_url="/", display="standalone",
                   background_color="#0b0b0c", theme_color="#0b0b0c",
                   icons=[icon("icon-192.png", "192x192"), icon("icon-512.png", "512x512"),
                          dict(icon("icon-512.png", "512x512"), purpose="maskable")]), 200, {"Content-Type": "application/manifest+json",
                                                                         "Cache-Control": "public, max-age=86400"}


@app.route("/")
@app.route("/ru", endpoint="index_ru")
def index():
    if g.user is None:
        import reports
        works = site_works()
        allx = next((w for w in works if re.search(r"all.?on", w["file"], re.I)), None)  # poza pentru secțiunea All-on-X
        return render_template("site.html", LAB=reports.LAB, IMPLANT_SYSTEMS=IMPLANT_SYSTEMS, ALLX_PHOTO=allx,
                               WORKS=[w for w in works if w is not allx])
    if can("dashboard"):
        return redirect(url_for("admin_dashboard"))
    if can("production") and g.user["role"] == "tech":
        return redirect(url_for("production"))
    return redirect(url_for("cases"))


def site_works():
    """Pozele din public/static/work/ apar în galeria site-ului; numele fișierului devine descrierea
    (ex. „01_All-on-4 zirconiu pe bara.jpg” → „All-on-4 zirconiu pe bara”)."""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public", "static", "work")
    if not os.path.isdir(d):
        return []
    out = []
    for f in sorted(os.listdir(d)):
        stem, ext = os.path.splitext(f)
        if ext.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            cap = re.sub(r"^\d+[_\- ]*", "", stem).replace("_", " ").strip()
            out.append({"file": f, "caption": cap})
    return out


@app.route("/cazuri")
@login_required
def cases():
    status = request.args.get("status", "")
    search = request.args.get("q", "").strip()
    mine = request.args.get("mine", "")
    if not status and not search:
        status = "active"  # lucrările livrate / anulate stau în „Arhivă” (căutarea găsește oricum tot)
    if search:
        status = "toate"   # căutarea caută în toate lucrările (și în cele livrate / arhivate), din orice filă ai pornit-o
    sql = """SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, t.name AS tech_name,
                    COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name,
                    (SELECT COUNT(*) FROM files f WHERE f.case_id=c.id""" + ("" if is_lab() else " AND f.lab_only=0") + """) AS n_files,
                    (SELECT COUNT(*) FROM comments m WHERE m.case_id=c.id) AS n_comments
             FROM cases c JOIN users d ON d.id=c.doctor_id
             LEFT JOIN users t ON t.id=c.tech_id
             LEFT JOIN work_types w ON w.id=c.work_type_id WHERE 1=1"""
    args = []
    if g.user["role"] == "doctor":
        sql += " AND (c.doctor_id=? OR c.created_by=?)"
        args += [g.user["id"], g.user["id"]]
    elif search:
        # căutarea găsește lucrarea în ambele părți la care are acces utilizatorul (1LAB și 1LAB CAM)
        divs = user_divs()
        sql += f" AND c.division IN ({','.join('?' * len(divs))})"
        args += divs
    else:
        sql += " AND c.division=?"
        args.append(cur_div())
    if g.user["role"] != "doctor":
        if mine and g.user["role"] == "tech":
            sql += " AND c.tech_id=?"
            args.append(g.user["id"])
    if status == "active":
        sql += " AND c.status NOT IN ('livrat','anulat')"
    elif status == "arhiva":
        sql += " AND c.status IN ('livrat','anulat')"
    elif status == "toate":
        pass
    elif status == "intarziate":     # din Panou: termen depășit și încă nefinalizate
        sql += " AND c.due_date < date('now') AND c.status NOT IN ('gata','livrat','anulat')"
    elif status == "luna":           # din Panou: cazuri noi luna aceasta
        sql += " AND strftime('%Y-%m', c.created_at)=?"
        args.append(today_local().strftime("%Y-%m"))
    elif status in ("delalab",):
        sql += " AND 1=0"
    elif status:
        sql += " AND c.status=?"
        args.append(status)
    code_ids = case_ids_by_code(search) if search and re.fullmatch(r"(?i)(1[lc][\s-]*)?(20\d\d[\s-]+)?\d{1,6}", search.strip()) else []
    if code_ids:     # „1L-18”, „1C 18”, „18”: lucrările cu acest număr (la „18” — și 1LAB, și 1LAB CAM)
        sql += f" AND c.id IN ({','.join(str(int(i)) for i in code_ids)})"
    elif search:
        cols = ["c.code", "c.patient_code", "d.name", "d.clinic", "w.name", "c.work_summary"]
        if g.user["role"] != "doctor":
            cols.append("t.name")
        for word in search.split()[:5]:  # fiecare cuvânt trebuie găsit undeva („ion 0123”)
            sql += " AND (" + " OR ".join(f"COALESCE({c},'') LIKE ?" for c in cols) + ")"
            args += [f"%{word}%"] * len(cols)
    sql += " ORDER BY c.created_at DESC, c.id DESC"  # cele mai recent înregistrate sus
    rows = q(sql, args)

    count_sql = "SELECT status, COUNT(*) n FROM cases"
    count_args = []
    if g.user["role"] == "doctor":
        count_sql += " WHERE doctor_id=?"
        count_args.append(g.user["id"])
    else:
        count_sql += " WHERE division=?"
        count_args.append(cur_div())
    counts = {r["status"]: r["n"] for r in q(count_sql + " GROUP BY status", count_args)}
    todo = []
    if g.user["role"] == "doctor" and status == "active" and not search:
        todo = q("""SELECT c.*, COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name FROM cases c
                    LEFT JOIN work_types w ON w.id=c.work_type_id
                    WHERE c.doctor_id=? AND c.status IN ('aprobare','gata') ORDER BY c.status, c.due_date""", (g.user["id"],))
    prefetch_case_steps([r["id"] for r in rows[:200] if r["status"] not in ("livrat", "anulat", "gata")])
    progress = {r["id"]: tracks_summary(case_tracks(r)) for r in rows[:200]
                if r["status"] not in ("livrat", "anulat", "gata")}
    # 1LAB CAM: cazurile 1LAB ajunse acum la o etapă CAM apar în aceeași listă (eticheta „1LAB”), ca să nu se piardă
    if status == "delalab" and cur_div() == "cam" and not search:
        return redirect(url_for("cases_1lab", tab={"predate": "predate", "acum": "acum"}.get(request.args.get("sub", ""), "acum")))
    lab_rows, lab_done, lab_all, n_all, sub = [], [], [], 0, request.args.get("sub", "")
    if g.user["role"] != "doctor" and cur_div() == "cam":
        lab_rows = cam_lab_rows()
        if mine and g.user["role"] == "tech":
            lab_rows = [r for r in lab_rows if g.user["name"] in r["cam_takers"]]
        lab_all = cam_lab_all_rows(lab_rows) if status == "delalab" and sub not in ("predate", "acum") else []
        n_all = len(lab_all) if lab_all else cam_lab_all_count()
        if status in ("delalab", "arhiva") or search:
            lab_done = cam_lab_done_rows({r["id"] for r in lab_rows}, days=30 if status == "delalab" else None)
            if mine and g.user["role"] == "tech":
                lab_done = [r for r in lab_done if g.user["name"] in r["cam_takers"]]
        for r in lab_rows + lab_done:
            progress[r["id"]] = r["cam_progress"]
        bycreated = lambda rs: sorted(rs, key=lambda r: (str(r["created_at"] or ""), r["id"]), reverse=True)
        if search:
            # căutarea din 1LAB CAM găsește și cazurile 1LAB trecute pe la CAM (acum acolo sau deja predate)
            words = [w.lower() for w in search.split()[:5]]
            hay = lambda r: " ".join(str(r.get(k) or "") for k in ("code", "patient_code", "doctor_name", "clinic", "work_name", "tech_name")).lower()
            seen = {r["id"] for r in rows}
            if code_ids:
                words = ["\x00"]   # căutare după cod: doar cazurile cu acel număr
                pool = {r["id"]: r for r in lab_done + lab_all + lab_rows}
                for cid in code_ids:
                    if cid not in seen:
                        r = pool.get(cid)
                        if r is None:
                            c0 = q("SELECT * FROM cases WHERE id=?", (cid,), one=True)
                            if c0 and c0["division"] == "lab" and lab_case_for_cam(c0):
                                r = next(iter(q(BOARD_SQL + " WHERE c.id=?", (cid,))), None)
                                r = dict(r, from_lab=True, n_files=0, n_comments=0) if r else None
                        if r is not None:
                            rows = list(rows) + [r]
                            seen.add(cid)
            extra = [r for r in lab_rows + lab_done if r["id"] not in seen and all(w in hay(r) for w in words)]
            # plus orice caz 1LAB care are în flux o etapă CAM (chiar dacă etapa a fost sărită sau încă n-a ajuns acolo)
            seen |= {r["id"] for r in extra}
            cams = cam_step_ids() if not code_ids else set()
            if cams:
                ids = ",".join(str(int(x)) for x in cams)
                lsql = f"""SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, t.name AS tech_name,
                            COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name,
                            (SELECT COUNT(*) FROM files f WHERE f.case_id=c.id) AS n_files,
                            (SELECT COUNT(*) FROM comments m WHERE m.case_id=c.id) AS n_comments
                         FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN users t ON t.id=c.tech_id
                         LEFT JOIN work_types w ON w.id=c.work_type_id
                         WHERE c.division='lab' AND (
                           EXISTS (SELECT 1 FROM work_steps s WHERE s.id IN ({ids}) AND (s.work_type_id=c.work_type_id
                                   OR s.work_type_id IN (SELECT i.work_type_id FROM case_items i WHERE i.case_id=c.id)))
                           OR EXISTS (SELECT 1 FROM step_done x WHERE x.case_id=c.id AND x.step_id IN ({ids})))"""
                largs = []
                for word in words:
                    lsql += " AND (" + " OR ".join(f"LOWER(COALESCE({k},'')) LIKE ?" for k in
                                                  ("c.code", "c.patient_code", "d.name", "d.clinic", "w.name", "c.work_summary")) + ")"
                    largs += [f"%{word}%"] * 6
                more = [dict(r, from_lab=True) for r in q(lsql + " ORDER BY c.created_at DESC LIMIT 50", largs) if r["id"] not in seen]
                prefetch_case_steps([r["id"] for r in more])
                for r in more:
                    progress[r["id"]] = tracks_summary(case_tracks(r)) if r["status"] not in ("livrat", "anulat") else ""
                extra += more
                app.logger.warning("căutare CAM %r: %d la CAM, %d predate, %d găsite în 1LAB", search, len(lab_rows), len(lab_done), len(more))
            rows = bycreated(list(rows) + extra)
        elif status == "delalab":
            if sub == "predate":
                rows = lab_done
            elif sub == "acum":
                rows = lab_rows
            else:      # „În lucru”: toate cazurile 1LAB active care trec prin CAM, cu bifă verde unde CAM a terminat
                rows = lab_all
                for r in rows:
                    progress[r["id"]] = r["cam_progress"]
        elif status in ("active", "productie"):
            pass        # cazurile 1LAB au meniul lor: „Comenzi 1LAB”
        elif status == "arhiva":
            rows = sorted(list(rows) + lab_done, key=lambda r: (str((r["cam_done_at"] if "cam_done_at" in r.keys() else r["created_at"]) or ""), r["id"]), reverse=True)
    return render_template("cases.html", rows=rows, status=status, search=search, mine=mine, counts=counts, todo=todo,
                           progress=progress, n_from_lab=len(lab_rows), sub=sub, n_lab_all=n_all,
                           n_lab_done=len(lab_done) if status == "delalab" else None)


MAT_DOT = {"Sinter CrCo": "🟧", "Zirconiu": "🟦", "Titan": "⬜", "PMMA": "🟪", "Printare": "🟩", "Altele": "⬛"}


def cam_lab_rows():
    """Cazurile 1LAB aflate acum la o etapă CAM, ca rânduri pentru lista Comenzi · 1LAB CAM (unul pe caz)."""
    by = {}
    for r in lab_cases_at_cam():
        c = r["c"]
        row = by.get(c["id"])
        if row is None:
            n = q("""SELECT (SELECT COUNT(*) FROM files WHERE case_id=?) AS f, (SELECT COUNT(*) FROM comments WHERE case_id=?) AS m""",
                  (c["id"], c["id"]), one=True)
            row = by[c["id"]] = dict(c, n_files=n["f"], n_comments=n["m"], from_lab=True, cam_parts=[], cam_takers=set(),
                                     cam_untaken=[], tech_name=None, status="productie")
        nm = r["step"]["name"]
        short = re.split(r"\s[-–—]\s", nm, maxsplit=1)
        short = short[1] if len(short) > 1 else nm
        mats = list(dict.fromkeys(p["material"] for p in r["parts"])) or ["Altele"]
        for m in mats:
            row["cam_parts"].append(f"{MAT_DOT.get(m, '⬛')} {m} · {short}" + (f" · {r['taker']}" if r["taker"] else ""))
        if r["taker"]:
            row["cam_takers"].add(r["taker"])
            row["tech_name"] = row["tech_name"] or r["taker"]
        elif short not in row["cam_untaken"]:
            row["cam_untaken"].append(short)
    out = list(by.values())
    cams = cam_step_ids()
    ids = ",".join(str(int(x)) for x in cams) or "0"
    for row in out:
        row["cam_progress"] = "; ".join(dict.fromkeys(row["cam_parts"]))
        # nouă = are cel puțin o etapă CAM sosită și nepreluată (chiar dacă altele din același caz sunt deja în lucru)
        row["cam_new"] = bool(row["cam_untaken"])
        # a ajuns la CAM când s-a predat ultima etapă de dinainte (design, ghipsare…)
        a = q(f"""SELECT d.done_at, u.name AS who FROM step_done d LEFT JOIN users u ON u.id=d.done_by
                  WHERE d.case_id=? AND d.step_id NOT IN ({ids}) ORDER BY d.done_at DESC LIMIT 1""", (row["id"],), one=True)
        row["arrived"] = str(a["done_at"]) if a and a["done_at"] else str(row["created_at"] or "")
        row["sent_by"] = a["who"] if a else ""
    return out


def cam_lab_done_rows(exclude=(), days=None):
    """Cazurile 1LAB la care 1LAB CAM și-a predat deja partea (pentru Arhiva CAM, fila „Predate” și căutare)."""
    cams = cam_step_ids()
    if not cams:
        return []
    ids = ",".join(str(int(x)) for x in cams)
    since = ""
    if days:
        since = f" AND sd.done_at >= '{(now_local() - timedelta(days=days)).strftime('%Y-%m-%d')}'"
    done = q(f"""SELECT sd.case_id, sd.item_id, sd.step_id, sd.step_name, sd.done_at, u.name AS who
                 FROM step_done sd JOIN cases c ON c.id=sd.case_id LEFT JOIN users u ON u.id=sd.done_by
                 WHERE c.division='lab' AND sd.step_id IN ({ids}) AND COALESCE(sd.skipped,0)=0{since}
                 ORDER BY sd.done_at""")
    by = {}
    for d in done:
        if d["case_id"] in exclude:
            continue
        by.setdefault(d["case_id"], []).append(d)
    if not by:
        return []
    cids = ",".join(str(int(x)) for x in by)
    rows = q(f"""SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, t.name AS tech_name,
                    COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name,
                    (SELECT COUNT(*) FROM files f WHERE f.case_id=c.id) AS n_files,
                    (SELECT COUNT(*) FROM comments m WHERE m.case_id=c.id) AS n_comments
                 FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN users t ON t.id=c.tech_id
                 LEFT JOIN work_types w ON w.id=c.work_type_id WHERE c.id IN ({cids})""")
    wt_of = {r["id"]: r["work_type_id"] for r in q(f"SELECT id, work_type_id FROM case_items WHERE case_id IN ({cids})")}
    out = []
    for c in rows:
        parts, takers, last = [], set(), ""
        for d in by[c["id"]]:
            special = CAM_STEP_PARTS.get(step_suffix(d["step_name"]))
            if special:
                mat = special[1]
            else:
                maps = cam_maps().get(wt_of.get(d["item_id"], c["work_type_id"]), [])
                mat = cam_mat(maps[0]["material"], maps[0]["cam_name"], d["step_name"]) if maps else guess_material(d["step_name"])
            when = fmt_dt(str(d["done_at"]))[:-5].rstrip(" .")[:5] + " " + fmt_dt(str(d["done_at"]))[-5:] if d["done_at"] else ""
            parts.append(f"✓ {mat or 'Altele'} predat" + (f" · {d['who']}" if d["who"] else "") + (f" · {when}" if when else ""))
            if d["who"]:
                takers.add(d["who"])
            last = max(last, str(d["done_at"] or ""))
        r = dict(c, from_lab=True, cam_done=True, cam_takers=takers, cam_done_at=last,
                 cam_progress="; ".join(dict.fromkeys(parts)))
        r["tech_name"] = ", ".join(sorted(takers)) or None
        out.append(r)
    return sorted(out, key=lambda r: r["cam_done_at"], reverse=True)


def cam_lab_all_count():
    """Doar numărul pentru fila „De la 1LAB” (fără să calculez etapele fiecărui caz)."""
    cams = cam_step_ids()
    if not cams:
        return 0
    ids = ",".join(str(int(x)) for x in cams)
    return q(f"""SELECT COUNT(*) AS n FROM cases c WHERE c.division='lab' AND c.status NOT IN ('livrat','anulat') AND (
                   EXISTS (SELECT 1 FROM work_steps s WHERE s.id IN ({ids}) AND (s.work_type_id=c.work_type_id
                           OR s.work_type_id IN (SELECT i.work_type_id FROM case_items i WHERE i.case_id=c.id)))
                   OR EXISTS (SELECT 1 FROM step_done x WHERE x.case_id=c.id AND x.step_id IN ({ids})))""", one=True)["n"]


def cam_lab_all_rows(at_cam_rows):
    """Toate cazurile 1LAB active care au în flux o etapă CAM: înainte de CAM, la CAM acum sau cu partea CAM gata."""
    cams = cam_step_ids()
    if not cams:
        return []
    ids = ",".join(str(int(x)) for x in cams)
    at = {r["id"]: r for r in at_cam_rows}
    rows = q(f"""SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, t.name AS tech_name,
                    COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name,
                    (SELECT COUNT(*) FROM files f WHERE f.case_id=c.id) AS n_files,
                    (SELECT COUNT(*) FROM comments m WHERE m.case_id=c.id) AS n_comments
                 FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN users t ON t.id=c.tech_id
                 LEFT JOIN work_types w ON w.id=c.work_type_id
                 WHERE c.division='lab' AND c.status NOT IN ('livrat','anulat') AND (
                   EXISTS (SELECT 1 FROM work_steps s WHERE s.id IN ({ids}) AND (s.work_type_id=c.work_type_id
                           OR s.work_type_id IN (SELECT i.work_type_id FROM case_items i WHERE i.case_id=c.id)))
                   OR EXISTS (SELECT 1 FROM step_done x WHERE x.case_id=c.id AND x.step_id IN ({ids})))
                 ORDER BY c.created_at DESC, c.id DESC""")
    if not rows:
        return []
    cids = ",".join(str(int(r["id"])) for r in rows)
    items = {}
    for it in q(f"SELECT id, case_id, work_type_id FROM case_items WHERE case_id IN ({cids})"):
        items.setdefault(it["case_id"], []).append((it["id"], it["work_type_id"]))
    steps_of = {}
    for st in q(f"SELECT id, work_type_id FROM work_steps WHERE id IN ({ids}) AND active=1"):
        steps_of.setdefault(st["work_type_id"], []).append(st["id"])
    done = {}
    for d in q(f"""SELECT sd.case_id, sd.item_id, sd.step_id, sd.skipped, sd.done_at, u.name AS who FROM step_done sd
                   LEFT JOIN users u ON u.id=sd.done_by WHERE sd.case_id IN ({cids}) AND sd.step_id IN ({ids})"""):
        done.setdefault(d["case_id"], {})[(d["item_id"], d["step_id"])] = d
    out = []
    for c in rows:
        if c["id"] in at:
            r = dict(at[c["id"]], cam_state="acum")
            out.append(r)
            continue
        its = items.get(c["id"]) or [(0, c["work_type_id"])]
        need = [(i, s) for i, wt in its for s in steps_of.get(wt, [])]
        dn = done.get(c["id"], {})
        real = [dn[k] for k in need if k in dn and not dn[k]["skipped"]]
        r = dict(c, from_lab=True, cam_takers={d["who"] for d in real if d["who"]})
        if need and all(k in dn for k in need) and real:
            last = max(real, key=lambda d: str(d["done_at"] or ""))
            r["cam_state"] = "gata"
            r["cam_progress"] = "✓ CAM gata" + (f" · {last['who']}" if last["who"] else "") + (f" · {fmt_dt(str(last['done_at']))}" if last["done_at"] else "")
        elif need and all(k in dn for k in need):
            r["cam_state"] = "sarit"
            r["cam_progress"] = "Etapa CAM sărită"
        else:
            r["cam_state"] = "inainte"
            r["cam_progress"] = "La 1LAB · " + (tracks_summary(case_tracks(c)) or "")
        out.append(r)
    return out


@app.route("/cad")
@perm_required("cad")
def cad_index():
    """1LAB CAD: pagina de start, de unde se alege modulul (Align sau Split Bar)."""
    resp = Response(render_template("cad/index.html", ru=lang_ru()), mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@app.route("/cad/align")
@perm_required("cad")
def cad_align():
    """1LAB CAD Align: suprapunerea scanărilor (doar echipa internă, nu clienții). Aplicație de sine stătătoare, totul în browser."""
    with open(os.path.join(BASE_DIR, "templates", "cad", "align.html"), encoding="utf-8") as fh:
        html = fh.read()
    if lang_ru():   # tehnicienii cu interfața în rusă pornesc Align în rusă (se poate schimba din buton)
        html = html.replace('<html lang="ro">', '<html lang="ro" data-ulang="ru">', 1)
    resp = Response(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


# ------------------------------------------------------------------ 1LAB CAD Separare
# Separarea wax-up-ului în bară de titan + zirconiu („separare de tip Blender simplă”). Calculul rulează în proiectul
# Vercel separat „1lab-sep” (folderul sep/), pe compartimente sub 4 GB: analiză → 4 segmente în paralel → asamblare.
# 1lab doar emite bilete semnate (HMAC, SEP_SECRET) cu linkuri Blob semnate pentru fiecare etapă; browserul le duce la serviciu.
SEP_URL = os.environ.get("SEP_URL", "").rstrip("/")
SEP_SECRET = os.environ.get("SEP_SECRET", "")
SEP_STAGES = ("analyze", "tile", "assemble")
SEP_TMP = ["ctx.pkl", "_w.stl"] + [f"tile_{i}.npz" for i in range(4)]


# Setările reglabile din Split Bar (cheie motor: (eticheta, min, max, implicit = standardul „separare de tip blender simplă”))
SEP_PARAMS = {
    "gap": ("Spațiu de cementare (mm)", 0.03, 0.25, 0.10),
    "taper": ("Conicitatea barei (° pe perete)", 1.0, 10.0, 5.0),
    "zmin": ("Grosime minimă zirconiu (mm)", 0.6, 2.5, 1.2),
    "zmin_ling": ("Zirconiu minim pe lingual (mm)", 0.5, 2.0, 0.9),
    "minw": ("Lățimea minimă a barei la gingie (mm)", 2.0, 7.0, 3.2),
    "lip": ("Prăguleț titan (mm)", 0.0, 0.6, 0.30),
    "crest_off": ("Limita vestibulară față de creastă (mm, + spre lingual)", -2.0, 2.0, -0.3),
    "mz": ("Înălțimea limitei deasupra gingiei (mm)", 0.3, 3.0, 1.0),
}


def sep_params(raw):
    """Doar cheile cunoscute, în limitele permise (restul rămân pe standard)."""
    try:
        d = json.loads(raw or "{}")
    except ValueError:
        d = {}
    out = {}
    for k, (_, lo, hi, dflt) in SEP_PARAMS.items():
        try:
            v = float(d.get(k, dflt))
        except (TypeError, ValueError):
            v = dflt
        v = min(hi, max(lo, v))
        if abs(v - dflt) > 1e-9:
            out[k] = round(v, 3)
    return out


def sep_now(minutes=0):
    return (datetime.utcnow() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def sep_ready():
    import blobsign
    return bool(SEP_URL and SEP_SECRET and storage.ENABLED and blobsign.ENABLED)


def sep_key(job, name):
    return storage.PREFIX + f"sep/{job}/{name}"


def sep_safe(label):
    return re.sub(r"[^0-9A-Za-z._ -]+", "_", label or "").strip().replace(" ", "_")[:80] or "lucrare"


def sep_job_or_404(job):
    if not re.fullmatch(r"[0-9a-f]{20}", job or ""):
        abort(404)
    r = q("SELECT * FROM sep_jobs WHERE id=?", (job,), one=True)
    if not r:
        abort(404)
    return r


def sep_row(r):
    try:
        rep = json.loads(r["report"]) if r["report"] else None
    except ValueError:
        rep = None
    return dict(id=r["id"], label=r["label"], status=r["status"], stage=r["stage"], wax=r["wax_name"],
                created=r["created_at"], updated=r["updated_at"], report=rep,
                params=sep_params(r["params"]) if "params" in r.keys() else {}, gum=r["gum_name"] if "gum_name" in r.keys() else "",
                src=r["src_job"] if "src_job" in r.keys() else "")


@app.route("/cad/separare")
@perm_required("cad")
def cad_separare():
    """1LAB CAD Separare (doar echipa internă cu dreptul CAD)."""
    with open(os.path.join(BASE_DIR, "templates", "cad", "separare.html"), encoding="utf-8") as fh:
        html = fh.read()
    html = html.replace("__CSRF__", csrf_token()).replace("__READY__", "1" if sep_ready() else "0")
    if lang_ru():   # tehnicienii cu interfața în rusă pornesc Split Bar în rusă (se poate schimba din buton)
        html = html.replace('<html lang="ro">', '<html lang="ro" data-ulang="ru">', 1)
    resp = Response(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@app.route("/cad/separare/api/lista")
@perm_required("cad")
def cad_sep_list():
    rows = q("SELECT * FROM sep_jobs ORDER BY created_at DESC LIMIT 30")
    return jsonify(ok=True, ready=sep_ready(), jobs=[sep_row(r) for r in rows],
                   params=[dict(k=k, label=v[0], min=v[1], max=v[2], std=v[3]) for k, v in SEP_PARAMS.items()])


@app.route("/cad/separare/api/nou", methods=["POST"])
@perm_required("cad")
def cad_sep_new():
    """Lucrare nouă: întoarce linkul semnat pentru încărcarea wax-up-ului direct în Blob.
    O singură separare odată (fiecare segment are 4 GB; două lucrări simultane s-ar putea încurca)."""
    import blobsign
    if not sep_ready():
        return jsonify(ok=False, error="Serviciul de calcul nu e configurat (SEP_URL / SEP_SECRET)."), 503
    busy = q("SELECT label FROM sep_jobs WHERE status='lucru' AND updated_at > ? ORDER BY updated_at DESC LIMIT 1",
             (sep_now(-15),), one=True)
    if busy:
        return jsonify(ok=False, error=f"Rulează deja o separare ({busy['label']}). Încearcă peste câteva minute."), 409
    label = (request.form.get("label") or "").strip()[:120]
    wax_name = secure_filename(request.form.get("name") or "waxup.stl")[:160] or "waxup.stl"
    job = uuid.uuid4().hex[:20]
    lbl = label or os.path.splitext(wax_name)[0]
    gum_name = secure_filename(request.form.get("gum") or "")[:160]
    params = sep_params(request.form.get("params"))
    ex("""INSERT INTO sep_jobs (id, label, wax_name, status, stage, user_id, zip_name, created_at, updated_at, params, gum_name)
          VALUES (?, ?, ?, 'nou', '', ?, ?, ?, ?, ?, ?)""",
       (job, lbl, wax_name, g.user["id"], sep_safe(lbl) + "_separare_AUTO.zip", sep_now(), sep_now(), json.dumps(params), gum_name))
    url = blobsign.presign_put(sep_key(job, "in.stl"), 2 * 3600)
    gum = blobsign.presign_put(sep_key(job, "gum.stl"), 2 * 3600) if gum_name else None
    return jsonify(ok=True, job=job, put=url, gum_put=gum, headers=blobsign.PUT_HEADERS)


@app.route("/cad/separare/api/<job>/bilet", methods=["POST"])
@perm_required("cad")
def cad_sep_ticket(job):
    """Biletul pentru o etapă: linkurile semnate de citire / scriere ale etapei + semnătura HMAC, valabil 20 de minute."""
    import blobsign
    r = sep_job_or_404(job)
    stage = request.form.get("stage", "")
    if stage not in SEP_STAGES or not sep_ready():
        abort(400)
    k = int(request.form.get("k", "0")) if stage == "tile" else None
    if k is not None and not 0 <= k <= 3:
        abort(400)
    tok = blobsign.issue()
    G = lambda n: blobsign.presign_get(sep_key(job, n), 3600, tok)          # noqa: E731
    W = lambda n: blobsign.presign_put(sep_key(job, n), 3600, tok)          # noqa: E731
    if stage == "analyze":
        src = (r["src_job"] if "src_job" in r.keys() else "") or job   # ajustare după separare: același wax-up ca la prima separare
        get = {"wax": blobsign.presign_get(sep_key(src, "in.stl"), 3600, tok)}
        put = {"ctx.pkl": W("ctx.pkl"), "_w.stl": W("_w.stl")}
        if r["gum_name"]:
            get["gum"] = G("gum.stl")
    elif stage == "tile":
        get, put = {"ctx.pkl": G("ctx.pkl"), "_w.stl": G("_w.stl")}, {"tile": W(f"tile_{k}.npz")}
    else:
        get = {n: G(n) for n in SEP_TMP}
        put = {"result.zip": W(r["zip_name"]), "preview.json": W("preview.json"), "report.json": W("report.json")}
    payload = json.dumps(dict(job=job, stage=stage, k=k, exp=int(time.time()) + 1200, label=r["label"],
                              params=sep_params(r["params"]) if stage == "analyze" else {},
                              get=get, put=put, headers=blobsign.PUT_HEADERS), separators=(",", ":"))
    sig = hmac.new(SEP_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    ex("UPDATE sep_jobs SET status='lucru', stage=?, updated_at=? WHERE id=?",
       (stage + ("" if k is None else str(k)), sep_now(), job))
    name = "sep_tile%d" % k if stage == "tile" else "sep_" + stage
    return jsonify(ok=True, url=f"{SEP_URL}/api/{name}", body={"p": payload, "s": sig})


@app.route("/cad/separare/api/<job>/stare", methods=["POST"])
@perm_required("cad")
def cad_sep_state(job):
    """Rezultatul final (gata / eroare). La „gata” se șterg din Blob fișierele intermediare."""
    sep_job_or_404(job)
    st = request.form.get("status", "")
    if st == "gata":
        rep = request.form.get("report", "")[:20000]
        ex("UPDATE sep_jobs SET status='gata', stage='', report=?, updated_at=? WHERE id=?", (rep, sep_now(), job))
        for n in SEP_TMP + ["gum.stl"]:
            storage.delete(f"sep/{job}/{n}")
    elif st == "eroare":
        msg = request.form.get("error", "")[:2000]
        ex("UPDATE sep_jobs SET status='eroare', report=?, updated_at=? WHERE id=?",
           (json.dumps({"error": msg}), sep_now(), job))
    else:
        abort(400)
    return jsonify(ok=True)


@app.route("/cad/separare/api/<job>/sterge", methods=["POST"])
@perm_required("cad")
def cad_sep_delete(job):
    """Șterge o separare din listă, cu toate fișierele ei din Blob (nu și dacă rulează chiar acum)."""
    r = sep_job_or_404(job)
    if r["status"] == "lucru" and r["updated_at"] > sep_now(-15):
        return jsonify(ok=False, error="Separarea rulează acum. O poți șterge după ce se termină."), 409
    keep_in = q("SELECT 1 FROM sep_jobs WHERE src_job=? LIMIT 1", (job,), one=True)   # wax-up-ul folosit și de o versiune ajustată rămâne
    for n in SEP_TMP + ([] if keep_in else ["in.stl"]) + ["gum.stl", "preview.json", "report.json", r["zip_name"]]:
        storage.delete(f"sep/{job}/{n}")
    ex("DELETE FROM sep_jobs WHERE id=?", (job,))
    print(f"[sep] sters {job} ({r['label']}) de {g.user['id']}", flush=True)
    return jsonify(ok=True)


@app.route("/cad/separare/api/<job>/ajusteaza", methods=["POST"])
@perm_required("cad")
def cad_sep_adjust(job):
    """Ajustări după separare: o versiune nouă a aceleiași lucrări, cu alte valori, din același wax-up (fără reîncărcare)."""
    r = sep_job_or_404(job)
    if not sep_ready():
        return jsonify(ok=False, error="Serviciul de calcul nu e configurat (SEP_URL / SEP_SECRET)."), 503
    busy = q("SELECT label FROM sep_jobs WHERE status='lucru' AND updated_at > ? LIMIT 1", (sep_now(-15),), one=True)
    if busy:
        return jsonify(ok=False, error=f"Rulează deja o separare ({busy['label']}). Încearcă peste câteva minute."), 409
    src = (r["src_job"] if "src_job" in r.keys() else "") or job
    base = re.sub(r"\s·\sv\d+$", "", r["label"])
    n = (q("SELECT COUNT(*) AS c FROM sep_jobs WHERE id=? OR src_job=?", (src, src), one=True) or {"c": 1})["c"] + 1
    label = f"{base} · v{n}"
    params = sep_params(request.form.get("params"))
    new = uuid.uuid4().hex[:20]
    ex("""INSERT INTO sep_jobs (id, label, wax_name, status, stage, user_id, zip_name, created_at, updated_at, params, gum_name, src_job)
          VALUES (?, ?, ?, 'nou', '', ?, ?, ?, ?, ?, '', ?)""",
       (new, label, r["wax_name"], g.user["id"], sep_safe(label) + "_separare_AUTO.zip", sep_now(), sep_now(), json.dumps(params), src))
    return jsonify(ok=True, job=new, label=label)


@app.route("/cad/separare/api/limita", methods=["POST"])
@perm_required("cad")
def cad_sep_mark():
    """Salvează limita de separare trasată manual (pentru învățarea regulii de separare)."""
    raw = request.form.get("data", "")
    if len(raw) > 3_000_000:
        abort(413)
    try:
        d = json.loads(raw)
        pts = [[float(p[0]), float(p[1]), float(p[2]), int(p[3])] for p in d.get("points", [])][:40000]
    except (ValueError, TypeError, IndexError):
        return jsonify(ok=False, error="date invalide"), 400
    if len(pts) < 2:
        return jsonify(ok=False, error="prea puține puncte"), 400
    d["points"] = pts
    mid = ex("INSERT INTO sep_marks (label, wax_name, gum_name, data, user_id) VALUES (?,?,?,?,?)",
             (str(d.get("label", ""))[:120], str(d.get("wax", ""))[:160], str(d.get("gum", ""))[:160], json.dumps(d), g.user["id"]))
    print(f"split-bar: limită salvată #{mid} ({d.get('label', '')}, {len(pts)} puncte)", flush=True)
    return jsonify(ok=True, id=mid, n=sum(1 for p in pts if p[3]))


@app.route("/cad/separare/api/limite")
@perm_required("cad")
def cad_sep_marks():
    rows = q("SELECT id, label, wax_name, gum_name, created_at FROM sep_marks ORDER BY id DESC LIMIT 50")
    return jsonify(ok=True, marks=[dict(r) for r in rows])


@app.route("/cad/separare/api/limita/<int:mid>.json")
@perm_required("cad")
def cad_sep_mark_get(mid):
    r = q("SELECT * FROM sep_marks WHERE id=?", (mid,), one=True) or abort(404)
    resp = Response(r["data"], mimetype="application/json")
    resp.headers["Content-Disposition"] = f'attachment; filename="{sep_safe(r["label"])}_limita_{mid}.json"'
    return resp


@app.route("/cad/separare/api/<job>/fisiere")
@perm_required("cad")
def cad_sep_files(job):
    import blobsign
    r = sep_job_or_404(job)
    if r["status"] != "gata":
        return jsonify(ok=False), 409
    tok = blobsign.issue()
    return jsonify(ok=True, preview=blobsign.presign_get(sep_key(job, "preview.json"), 3600, tok),
                   zip=blobsign.presign_get(sep_key(job, r["zip_name"]), 3600, tok), zip_name=r["zip_name"])


@app.route("/cam/comenzi-1lab")
@roles_required(*STAFF_ROLES)
def cases_1lab():
    """Comenzile clinicii 1LAB care trec prin 1LAB CAM: la CAM acum (nepreluate sus), vin spre CAM, predate."""
    session["div"] = "cam"
    tab = request.args.get("tab", "acum")
    at = cam_lab_rows()
    at.sort(key=lambda r: r["arrived"], reverse=True)          # cele ajunse cel mai recent la CAM, sus
    at_new = [r for r in at if r["cam_new"]]
    at_taken = [r for r in at if not r["cam_new"]]
    rows, progress = [], {}
    if tab == "vin":
        rows = [r for r in cam_lab_all_rows(at) if r.get("cam_state") == "inainte"]
    elif tab == "predate":
        rows = cam_lab_done_rows({r["id"] for r in at}, days=30)
    if tab == "vin":
        rows.sort(key=lambda r: (str(r["created_at"] or ""), r["id"]), reverse=True)
    for r in at + rows:
        progress[r["id"]] = r.get("cam_progress", "")
    counts = dict(acum=len(at), vin=cam_lab_all_count() - len(at), predate=None)
    return render_template("cases_1lab.html", tab=tab, at_new=at_new, at_taken=at_taken, rows=rows, progress=progress,
                           counts=counts, today=today_local().isoformat(),
                           tomorrow=(today_local() + timedelta(days=1)).isoformat(), now_hm=now_local().strftime("%H:%M"))


@app.route("/cam/comenzi-1lab/noi.json")
@roles_required(*STAFF_ROLES)
def cases_1lab_new_json():
    """Pentru mesajul din colț: cazurile 1LAB ajunse la CAM și nepreluate."""
    def build():
        out = []
        for r in cam_lab_rows():
            if r["cam_new"]:
                # cheia include etapele sosite: o etapă nouă într-un caz deja anunțat apare din nou în colț
                out.append(dict(id=f'{r["id"]}:{"|".join(sorted(r["cam_untaken"]))}', code=r["code"],
                                patient=r["patient_code"] or "", work=", ".join(r["cam_untaken"]) or r["work_name"] or "",
                                by=r["sent_by"] or "", urgent=bool(r["urgent"]), arrived=r["arrived"],
                                url=url_for("case_detail", case_id=r["id"])))
        return out
    return jsonify(items=data_cached(("noi1lab",), 300, build))


def due_soon(c):
    """Termen în mai puțin de 24 de ore (și încă nedepășit): se colorează în listă."""
    try:
        if not c["due_date"] or c["status"] in ("gata", "livrat", "anulat"):
            return False
        t = (c["due_time"] if "due_time" in c.keys() and c["due_time"] else "18:00")[:5]
        due = datetime.strptime(f"{str(c['due_date'])[:10]} {t}", "%Y-%m-%d %H:%M")
        left = (due - now_local().replace(tzinfo=None)).total_seconds() / 3600
        return 0 <= left < 24
    except (ValueError, TypeError, KeyError):
        return False


app.jinja_env.globals["due_soon"] = due_soon


_lab_at_cam_n = {"t": 0, "n": 0}


@app.context_processor
def inject_lab_at_cam():
    """Cercul roșu de lângă „Comenzi” la 1LAB CAM: câte cazuri 1LAB așteaptă acum la CAM (recalculat cel mult o dată pe minut)."""
    if g.get("user") is None or g.user["role"] == "doctor" or not is_lab() or cur_div() != "cam":
        return {}
    if time.time() - _lab_at_cam_n["t"] > 60:
        try:
            rows = lab_cases_at_cam()
            taken = {r["c"]["id"] for r in rows if r["taken"]}
            _lab_at_cam_n["n"] = len({r["c"]["id"] for r in rows} - taken)        # nepreluate încă de CAM
            _lab_at_cam_n["cam_new"] = header_counts()["new_cam"]
        except Exception:
            get_db().rollback()
        _lab_at_cam_n["t"] = time.time()
    return dict(lab_at_cam=_lab_at_cam_n["n"], cam_new=_lab_at_cam_n.get("cam_new", 0))


FDI_TEETH = [str(q_ * 10 + n) for q_ in (1, 2, 3, 4) for n in range(1, 9)]


def normalize_teeth(raw):
    """„11, 21” / „13-23” → listă FDI sortată pe arcade. Textul neînțeles se păstrează așa cum e."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    order = [str(x) for x in (18, 17, 16, 15, 14, 13, 12, 11, 21, 22, 23, 24, 25, 26, 27, 28,
                              48, 47, 46, 45, 44, 43, 42, 41, 31, 32, 33, 34, 35, 36, 37, 38)]
    out = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            if a in order and b in order:
                i, j = sorted((order.index(a), order.index(b)))
                out.update(order[i:j + 1])
                continue
        if part in order:
            out.add(part)
        else:
            return raw[:200]
    return ", ".join(sorted(out, key=order.index))


ARCH_ROWS = [["18", "17", "16", "15", "14", "13", "12", "11", "21", "22", "23", "24", "25", "26", "27", "28"],
             ["48", "47", "46", "45", "44", "43", "42", "41", "31", "32", "33", "34", "35", "36", "37", "38"]]
ADJACENT = {f"{r[i]}-{r[i + 1]}" for r in ARCH_ROWS for i in range(len(r) - 1)}


def parse_connectors(raw, teeth):
    """Perechi de dinți vecini unite („14-15”), doar dacă ambii dinți sunt marcați."""
    out = []
    for p in (raw or "").replace(";", ",").split(","):
        p = p.strip()
        if p in ADJACENT and all(t in teeth for t in p.split("-")):
            out.append(p)
    return ", ".join(sorted(set(out), key=lambda k: (ARCH_ROWS[0] + ARCH_ROWS[1]).index(k.split("-")[0])))


def shade_summary(general, raw, marked):
    """Culoarea generală + culorile pe dinți → „A2 · A3: 31, 32, 41, 42”."""
    try:
        per = json.loads(raw or "{}")
    except ValueError:
        per = {}
    order = ARCH_ROWS[0] + ARCH_ROWS[1]
    per = {t: str(v).strip()[:30] for t, v in per.items() if t in marked and str(v).strip() and str(v).strip() != general}
    if not per:
        return general
    by = {}
    for t in sorted(per, key=order.index):
        by.setdefault(per[t], []).append(t)
    rest = [t for t in order if t in marked and t not in per]
    parts = ([f"{general}" + (": " + ", ".join(rest) if by else "")] if general and rest else [])
    parts += [f"{sh}: {', '.join(ts)}" for sh, ts in by.items()]
    return " · ".join(parts)[:400]


def splint_groups(raw):
    """„14-15, 15-16, 42-43” → ["14–16", "42–43"] (blocuri de coroane unite)."""
    conns = {p.strip() for p in (raw or "").split(",") if p.strip()}
    groups = []
    for r in ARCH_ROWS:
        run = [r[0]]
        for a, b in zip(r, r[1:]):
            if f"{a}-{b}" in conns:
                run.append(b)
            else:
                if len(run) > 1:
                    groups.append(f"{run[0]}–{run[-1]}")
                run = [b]
        if len(run) > 1:
            groups.append(f"{run[0]}–{run[-1]}")
    return groups


def teeth_set(s):
    """Dinții FDI ai unui caz, sau un set gol dacă textul nu e o listă FDI (atunci se afișează doar textul)."""
    ts = {t.strip() for t in (s or "").split(",") if t.strip()}
    return ts if ts and ts <= set(FDI_TEETH) else set()


def parse_items(raw, doctor_id):
    """Lucrările din fișă (JSON din formular) → listă validată, cu prețul clientului. Întoarce (items, eroare)."""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        data = []
    items, used = [], set()
    for d in data[:12]:
        try:
            wt_id = int(d.get("work_type_id") or 0)
        except (TypeError, ValueError):
            wt_id = 0
        wt = q("SELECT * FROM work_types WHERE id=? AND active=1", (wt_id,), one=True) if wt_id else None
        if not wt:
            continue
        # un dinte poate fi la mai multe lucrări diferite (ex. abutment titan + coroană zirconiu pe 13),
        # dar nu de două ori la aceeași lucrare
        teeth = [t for t in normalize_teeth(", ".join(map(str, d.get("teeth") or []))).split(", ")
                 if t in FDI_TEETH and (wt_id, t) not in used]
        used.update((wt_id, t) for t in teeth)
        try:
            qty = max(1, min(99, int(d.get("qty") or 1)))
        except (TypeError, ValueError):
            qty = 1
        if wt["unit"] in PER_TOOTH and teeth:
            qty = len(teeth)  # câte un element pe dinte marcat
        unit, variant = unit_price(wt, "stl" if d.get("variant") == "stl" else "cad", doctor_id)
        items.append(dict(wt=wt, teeth=teeth, qty=qty, variant=variant, price=round(unit * qty, 2)))
    if not items:
        return [], "Alege cel puțin un tip de lucrare."
    if len({it["wt"]["currency"] for it in items}) > 1:
        return [], "Lucrările dintr-un caz trebuie să fie în aceeași monedă (MDL sau EUR). Fă un caz separat pentru celelalte."
    return items, None


def items_summary(items):
    if len(items) < 2:
        return ""
    return " + ".join(f"{it['wt']['name']}" + (f" ×{it['qty']}" if it["qty"] > 1 else "") for it in items)[:300]


CASE_ITEMS_SQL = """SELECT i.*, w.name AS work_name, w.unit, w.price_cad AS wt_cad FROM case_items i
                LEFT JOIN work_types w ON w.id=i.work_type_id WHERE i.case_id{} ORDER BY i.case_id, i.pos, i.id"""


def case_items(case_id):
    if _rc_ok():
        return list(_case_pf(case_id)["items"])
    return q(CASE_ITEMS_SQL.format("=?"), (case_id,))


# ------------------------------------------------ cache pe cerere (doar la citire, GET): fără N+1 interogări în liste
def _rc_ok():
    return has_request_context() and request.method in ("GET", "HEAD")


def _steps_all():
    """Toate etapele (o singură interogare pe cerere): pe tip de lucrare (doar active, în ordine) și după id."""
    if "_steps_all" not in g:
        def load():
            by_wt, by_id = {}, {}
            for r in q("SELECT * FROM work_steps ORDER BY work_type_id, pos, id"):
                r = dict(r)
                by_id[r["id"]] = r
                if r["active"]:
                    by_wt.setdefault(r["work_type_id"], []).append(r)
            return by_wt, by_id
        g._steps_all = cfg_cached("steps", load)
    return g._steps_all


def step_row(step_id):
    if _rc_ok():
        return _steps_all()[1].get(step_id)
    return q("SELECT * FROM work_steps WHERE id=?", (step_id,), one=True)


def wt_row(wt_id):
    if _rc_ok():
        if "_wt_all" not in g:
            g._wt_all = cfg_cached("wt", lambda: {r["id"]: dict(r) for r in q("SELECT * FROM work_types")})
        return g._wt_all.get(wt_id)
    return q("SELECT * FROM work_types WHERE id=?", (wt_id,), one=True)


def dept_names():
    if "_dept_names" not in g or not _rc_ok():
        g._dept_names = cfg_cached("depts", lambda: {d["id"]: d["name"] for d in q("SELECT id, name FROM departments")})
    return g._dept_names


_PF_SQL = {
    "items": CASE_ITEMS_SQL.format(" IN ({})"),
    "done": "SELECT d.*, u.name AS tech FROM step_done d LEFT JOIN users u ON u.id=d.done_by WHERE d.case_id IN ({})",
    "taken": "SELECT d.*, u.name AS tech FROM step_taken d LEFT JOIN users u ON u.id=d.taken_by WHERE d.case_id IN ({})",
    "redo": """SELECT r.*, u.name AS prev_name, a.name AS req_name FROM step_redo r LEFT JOIN users u ON u.id=r.prev_by
               LEFT JOIN users a ON a.id=r.requested_by WHERE r.case_id IN ({}) ORDER BY r.id""",
    "design": "SELECT DISTINCT case_id FROM files WHERE kind='design' AND case_id IN ({})",
}


def _pf_load(kind, ids):
    pf = g.__dict__.setdefault("_case_pf", {}).setdefault(kind, {})
    ids = [i for i in dict.fromkeys(ids) if i is not None and i not in pf]
    for k in range(0, len(ids), 400):
        chunk = ids[k:k + 400]
        for i in chunk:
            pf[i] = False if kind == "design" else []
        for r in q(_PF_SQL[kind].format(",".join("?" * len(chunk))), chunk):
            if kind == "design":
                pf[r["case_id"]] = True
            else:
                pf[r["case_id"]].append(r)
    return pf


def prefetch_case_steps(ids, kinds=("items", "done", "taken", "redo", "design")):
    """Încarcă dintr-o dată lucrările, etapele bifate / preluate și refacerile pentru mai multe cazuri (liste, TV, Șarje)."""
    if not _rc_ok():
        return
    ids = list(ids)
    for kind in kinds:
        _pf_load(kind, ids)


class _CasePF:
    def __init__(self, case_id):
        self.case_id = case_id

    def __getitem__(self, kind):
        return _pf_load(kind, [self.case_id])[self.case_id]


def _case_pf(case_id):
    return _CasePF(case_id)


def next_case_code(division="lab"):
    year = today_local().year
    px = DIVISIONS.get(division, DIVISIONS["lab"])["prefix"]
    row = q("SELECT COUNT(*) n FROM cases WHERE code LIKE ?", (f"{px}-{year}-%",), one=True)
    n = row["n"] + 1
    while q("SELECT 1 FROM cases WHERE code=?", (f"{px}-{year}-{n:04d}",), one=True):
        n += 1
    return f"{px}-{year}-{n:04d}"


@app.route("/cazuri/nou", methods=["GET", "POST"])
@login_required
def case_new():
    if g.user["role"] != "doctor" and not can("case_create"):
        abort(403)
    div = user_divs()[0] if g.user["role"] == "doctor" else cur_div()
    work_types = cat_sorted(q("""SELECT * FROM work_types WHERE active=1 AND division=?
                      ORDER BY category = 'Colaborare laboratoare' DESC, category, id""", (div,)), div)
    # Clinica întâi, apoi doctorul ei. Laboratorul alege din toate clinicile; un doctor vede doar clinica lui,
    # cu el primul și colegii lui de clinică după (poate trimite o lucrare și în numele unui coleg).
    if g.user["role"] != "doctor":
        doctors = q("""SELECT u.*, COALESCE(u.clinic_id, -u.id) AS ckey,
                              COALESCE(NULLIF(cl.name,''), NULLIF(u.clinic,''), u.name) AS cname
                       FROM users u LEFT JOIN clinics cl ON cl.id=u.clinic_id
                       WHERE u.role='doctor' AND u.active=1 AND u.division=? ORDER BY lower(u.name)""", (div,))
    elif g.user["clinic_id"]:
        doctors = q("""SELECT u.*, u.clinic_id AS ckey, COALESCE(NULLIF(cl.name,''), u.clinic) AS cname
                       FROM users u LEFT JOIN clinics cl ON cl.id=u.clinic_id
                       WHERE u.role='doctor' AND u.active=1 AND u.clinic_id=?
                       ORDER BY u.id<>?, lower(u.name)""", (g.user["clinic_id"], g.user["id"]))
        doctors = doctors if len(doctors) > 1 else []
    else:
        doctors = []
    clinics = []
    for d in doctors:
        if (d["ckey"], d["cname"]) not in clinics:
            clinics.append((d["ckey"], d["cname"]))
    clinics.sort(key=lambda x: x[1].lower())
    # Doctorul vede prețurile lui; administratorul vede lista generală (prețul clientului se aplică la salvare)
    prices = client_prices(g.user["id"]) if g.user["role"] == "doctor" else {}
    if request.method == "POST":
        f = request.form
        if g.user["role"] != "doctor":
            doctor_id = int(f.get("doctor_id") or 0)
        else:  # doctorul: el sau un coleg din aceeași clinică
            doctor_id = int(f.get("doctor_id") or g.user["id"])
            if doctor_id not in [d["id"] for d in doctors]:
                doctor_id = g.user["id"]
        if g.user["role"] != "doctor" and not q("SELECT 1 FROM users WHERE id=? AND role='doctor' AND division=?", (doctor_id, div), one=True):
            flash("Alege laboratorul și tehnicianul." if div == "cam" else "Alege clinica și doctorul.", "error")
            return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form=f, prices=prices)
        patient = f.get("patient_code", "").strip()[:80]
        if div == "lab":
            patient = name_case(patient)
        if not patient and div != "cam":   # la 1LAB CAM e doar referința clientului, opțională
            flash("Codul pacientului este obligatoriu.", "error")
            return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form=f, prices=prices)
        if patient and not f.get("confirm_new"):
            dup = q("""SELECT id, code FROM cases WHERE doctor_id=? AND lower(patient_code)=lower(?)
                       AND status NOT IN ('livrat','anulat') ORDER BY id DESC""", (doctor_id, patient), one=True)
            if dup:
                return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form=f, prices=prices, dup=dup)
        urgent = 1 if f.get("urgent") == "1" else 0
        if urgent and not f.get("due_date"):
            flash("Pentru un caz urgent alege și termenul dorit.", "error")
            return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form=f, prices=prices)
        items, err = parse_items(f.get("items", ""), doctor_id)
        if err:
            flash(err, "error")
            return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form=f, prices=prices)
        code = next_case_code(div)
        implant = ""
        if f.get("on_implant"):
            info = {k: f.get("imp_" + k, "").strip()[:120] for k in ("connection", "retention", "count")}
            info["system"] = (f.get("imp_system_other", "") if f.get("imp_system") == "__other" else f.get("imp_system", "")).strip()[:120]
            implant = json.dumps(info, ensure_ascii=False)
        all_teeth = normalize_teeth(", ".join(t for it in items for t in it["teeth"]))
        marked = {t for it in items for t in it["teeth"]}
        connectors = parse_connectors(f.get("connectors", ""), marked)
        general = (f.get("shade_custom", "") if f.get("shade") == "__other" else f.get("shade", "")).strip()[:40]
        shade = shade_summary(general, f.get("tooth_shades", ""), marked)
        first = items[0]
        case_id = ex("""INSERT INTO cases (code, doctor_id, patient_code, work_type_id, teeth, shade, quantity,
                        due_date, notes, price_total, variant, currency, stage, implant, work_summary, connectors,
                        urgent, urgent_note, due_time, division, created_by)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'nou',?,?,?,?,?,?,?,?)""",
                     (code, doctor_id, patient, first["wt"]["id"], all_teeth, shade,
                      sum(it["qty"] for it in items), f.get("due_date") or None, f.get("notes", "").strip(),
                      round(sum(it["price"] for it in items), 2), first["variant"], first["wt"]["currency"], implant,
                      items_summary(items), connectors, urgent, f.get("urgent_note", "").strip()[:200] if urgent else "",
                      clean_time(f.get("due_time")) if f.get("due_date") else "", div, g.user["id"]))
        for pos, it in enumerate(items):
            ex("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency)
                  VALUES (?,?,?,?,?,?,?,?)""", (case_id, pos, it["wt"]["id"], ", ".join(it["teeth"]), it["qty"],
                                                it["variant"], it["price"], it["wt"]["currency"]))
        log_event(case_id, "Caz creat")
        saved = save_uploads(case_id, request_files("files"), f.get("kind", "scan"))
        if saved:
            log_event(case_id, f"Încărcate {saved} fișiere")
        if saved and div == "lab" and has_scan_models(case_id):
            skip_model_steps(case_id)
        voice_id = save_voice(case_id, request.files.get("voice"))
        if voice_id:
            ex("INSERT INTO comments (case_id, user_id, body, audio_file_id) VALUES (?,?,?,?)", (case_id, g.user["id"], "", voice_id))
            log_event(case_id, "Mesaj vocal atașat la fișă")
        if g.user["role"] == "doctor":
            c = get_case_or_404(case_id)
            notify_lab(c, ("🔴 URGENT · " if urgent else "") + f"Lucrare nouă: {code}", [case_line(c), f"Doctor: {c['doctor_name']}"
                       + (f" · {c['clinic']}" if c["clinic"] else "")
                       + (f" (trimis de {g.user['name']})" if doctor_id != g.user["id"] else ""),
                       due_text(c)] + (["🎙 Are un mesaj vocal atașat"] if voice_id else [])
                       + ([f"Motiv urgență: {c['urgent_note']}"] if urgent and c["urgent_note"] else []))
        flash(f"Cazul {code} a fost creat.", "ok")
        return redirect(url_for("case_detail", case_id=case_id))
    return render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics, form={}, prices=prices)


def resync_step_pay(case_id):
    """După editarea cazului: cantitatea plătită pe etapele deja predate se recalculează din fișa nouă
    (dinți / platforme), ca salariul tehnicianului să corespundă. Etapele pe model rămân cu numărul ales la predare."""
    c = q("SELECT teeth, quantity FROM cases WHERE id=?", (case_id,), one=True)
    items = {i["id"]: i for i in case_items(case_id)}
    changed = []
    for r in q("""SELECT d.item_id, d.step_name, w.id AS wid, w.qty, w.rate, w.tech_id, s.unit
                  FROM step_done d JOIN tech_work w ON w.id=d.work_id LEFT JOIN work_steps s ON s.id=d.step_id
                  WHERE d.case_id=? AND d.work_id IS NOT NULL""", (case_id,)):
        it = items.get(r["item_id"])
        unit = r["unit"] or "caz"
        if unit == "dinte":
            qty = float(len(teeth_set(normalize_teeth(it["teeth"] if it else c["teeth"]))) or (it["quantity"] if it else c["quantity"]) or 1)
        elif unit == "platforma":
            qty = float((it["quantity"] if it else c["quantity"]) or 1)
        else:
            continue
        if abs(qty - float(r["qty"] or 0)) > 1e-9:
            ex("UPDATE tech_work SET qty=?, amount=? WHERE id=?", (qty, round(qty * float(r["rate"] or 0), 2), r["wid"]))
            changed.append(f"{r['step_name']}: {r['qty']:g} → {qty:g}")
    return changed


def can_edit_case():
    return bool(g.get("user")) and (g.user["role"] == "admin" or is_owner(g.user))


def shade_form(shade):
    """Textul culorii salvat („A2 · A3: 31, 32”) → câmpurile formularului (generală, altă, pe dinți)."""
    parts = [p.strip() for p in (shade or "").split(" · ") if p.strip()]
    general, per = "", {}
    for i, p in enumerate(parts):
        sh, _, teeth = p.partition(":")
        sh = sh.strip()
        if i == 0:
            general = sh
            if not teeth or len(parts) == 1:
                continue
            continue
        for t in teeth.split(","):
            if t.strip():
                per[t.strip()] = sh
    if not general:
        return {"shade": ""}
    if general in VITA_SHADES:
        out = {"shade": general}
    else:
        out = {"shade": "__other", "shade_custom": general}
    if per:
        out["tooth_shades"] = json.dumps(per)
    return out


def case_edit_form(c):
    """Cazul salvat → aceleași câmpuri ca la înregistrare."""
    its = [it for it in case_items(c["id"]) if not it["extra"]]
    if not its and c["work_type_id"]:
        its = [{"work_type_id": c["work_type_id"], "teeth": c["teeth"] or "", "quantity": c["quantity"] or 1, "variant": c["variant"] or "cad"}]
    items = [{"work_type_id": str(it["work_type_id"] or ""), "variant": it["variant"] or "cad", "qty": it["quantity"] or 1,
              "teeth": [t.strip() for t in (it["teeth"] or "").split(",") if t.strip()]} for it in its]
    f = {"doctor_id": str(c["doctor_id"]), "patient_code": c["patient_code"] or "", "due_date": c["due_date"] or "",
         "due_time": c["due_time"] or "", "urgent": "1" if c["urgent"] else "0", "urgent_note": c["urgent_note"] or "",
         "items": json.dumps(items), "connectors": c["connectors"] or "", "notes": c["notes"] or ""}
    f.update(shade_form(c["shade"]))
    if c["implant"]:
        try:
            info = json.loads(c["implant"])
        except ValueError:
            info = {}
        f["on_implant"] = "1"
        sysname = info.get("system", "")
        f["imp_system"] = sysname if not sysname or sysname in IMPLANT_SYSTEMS else "__other"
        if f["imp_system"] == "__other":
            f["imp_system_other"] = sysname
        for k in ("connection", "retention", "count"):
            f["imp_" + k] = info.get(k, "")
    return f


@app.route("/cazuri/<int:case_id>/editare", methods=["GET", "POST"])
@login_required
def case_edit(case_id):
    """Corectarea unui caz deja înregistrat (doar administratorii). Etapele deja făcute rămân, cu plata lor."""
    if not can_edit_case():
        abort(403)
    c = get_case_or_404(case_id)
    div = c["division"] or "lab"
    work_types = cat_sorted(q("""SELECT * FROM work_types WHERE active=1 AND division=?
                      ORDER BY category = 'Colaborare laboratoare' DESC, category, id""", (div,)), div)
    doctors = q("""SELECT u.*, COALESCE(u.clinic_id, -u.id) AS ckey,
                          COALESCE(NULLIF(cl.name,''), NULLIF(u.clinic,''), u.name) AS cname
                   FROM users u LEFT JOIN clinics cl ON cl.id=u.clinic_id
                   WHERE u.role='doctor' AND (u.active=1 OR u.id=?) AND u.division=? ORDER BY lower(u.name)""", (c["doctor_id"], div))
    clinics = []
    for d in doctors:
        if (d["ckey"], d["cname"]) not in clinics:
            clinics.append((d["ckey"], d["cname"]))
    clinics.sort(key=lambda x: x[1].lower())
    view = lambda f: render_template("case_new.html", work_types=work_types, doctors=doctors, clinics=clinics,
                                     form=f, prices={}, edit=c, edit_div=div)
    if request.method == "GET":
        return view(case_edit_form(c))
    f = request.form
    reason = f.get("edit_reason", "").strip()[:500]
    if not reason:
        flash("Scrie pe scurt motivul modificării.", "error")
        return view(f)
    try:
        doctor_id = int(f.get("doctor_id") or 0)
    except ValueError:
        doctor_id = 0
    if not any(d["id"] == doctor_id for d in doctors):
        flash("Alege laboratorul și tehnicianul." if div == "cam" else "Alege clinica și doctorul.", "error")
        return view(f)
    patient = f.get("patient_code", "").strip()[:80]
    if div == "lab":
        patient = name_case(patient)
    if not patient and div != "cam":
        flash("Codul pacientului este obligatoriu.", "error")
        return view(f)
    urgent = 1 if f.get("urgent") == "1" else 0
    items, err = parse_items(f.get("items", ""), doctor_id)
    if err:
        flash(err, "error")
        return view(f)
    before = get_case_or_404(case_id)
    old_items = [it for it in case_items(case_id) if not it["extra"]]
    if not old_items and before["work_type_id"]:
        ensure_main_item(before)
        old_items = [it for it in case_items(case_id) if not it["extra"]]
    old_desc = "; ".join(f"{it['work_name']} ×{it['quantity']}" + (f" ({teeth_ranges(it['teeth'])})" if it["teeth"] else "") for it in old_items)
    # Liniile vechi se păstrează (cu bifele lor) dacă tipul de lucrare rămâne; cele noi se adaugă; cele scoase se șterg.
    unused = list(old_items)
    kept_ids = []
    for pos, it in enumerate(items):
        m = next((o for o in unused if o["work_type_id"] == it["wt"]["id"]), None)
        if m:
            unused.remove(m)
            ex("""UPDATE case_items SET pos=?, teeth=?, quantity=?, variant=?, price=?, currency=? WHERE id=?""",
               (pos, ", ".join(it["teeth"]), it["qty"], it["variant"], it["price"], it["wt"]["currency"], m["id"]))
            kept_ids.append(m["id"])
        else:
            kept_ids.append(ex("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency)
                                  VALUES (?,?,?,?,?,?,?,?)""", (case_id, pos, it["wt"]["id"], ", ".join(it["teeth"]), it["qty"],
                                                                it["variant"], it["price"], it["wt"]["currency"])))
    # Etapele deja făcute din lucrările scoase trec pe lucrarea nouă: întâi pe etapa cu același nume, apoi pe etapa
    # din același departament (CAD → CAD, CAM → CAM, Ceramică → Ceramică…). Plata tehnicianului se recalculează
    # după tariful etapei noi; etapele noi în plus dintr-un departament deja făcut se bifează pe același tehnician.
    moved, dropped, repaid = [], [], []
    new_by_item = {}
    for npos, (iid, it) in enumerate(zip(kept_ids, items)):
        new_by_item[iid] = (npos, it, q("SELECT * FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (it["wt"]["id"],)))
    for o in unused:
        opos = o["pos"] if "pos" in o.keys() and o["pos"] is not None else 0
        cands = sorted(new_by_item.items(), key=lambda kv: abs(kv[1][0] - opos))   # întâi lucrarea de pe aceeași poziție
        old_steps = q("SELECT * FROM work_steps WHERE work_type_id=? ORDER BY pos, id", (o["work_type_id"],))
        old_rank = {}
        for st0 in old_steps:
            old_rank[st0["id"]] = sum(1 for x in old_steps if x["dept_id"] == st0["dept_id"] and (x["pos"], x["id"]) < (st0["pos"], st0["id"]))
        taken_new = set()

        def pick(sid, sname, dept):
            for iid, (_, _, nst) in cands:          # 1) același nume
                for x in nst:
                    if (iid, x["id"]) not in taken_new and x["name"].strip().lower() == (sname or "").strip().lower():
                        return iid, x
            for iid, (_, _, nst) in cands:          # 2) același departament, aceeași poziție în departament
                same = [x for x in nst if dept and x["dept_id"] == dept]
                free = [x for x in same if (iid, x["id"]) not in taken_new]
                if free:
                    rk = old_rank.get(sid, 0)
                    return iid, (same[rk] if rk < len(same) and (iid, same[rk]["id"]) not in taken_new else free[0])
            return None
        done_rows = q("""SELECT r.*, s.name AS sname, s.dept_id AS sdept FROM step_done r JOIN work_steps s ON s.id=r.step_id
                         WHERE r.case_id=? AND r.item_id=? ORDER BY r.done_at, r.id""", (case_id, o["id"]))
        dept_last = {}
        for r in done_rows:
            tgt = pick(r["step_id"], r["sname"], r["sdept"])
            if tgt and not q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, tgt[0], tgt[1]["id"]), one=True):
                iid, nst = tgt
                taken_new.add((iid, nst["id"]))
                ex("UPDATE step_done SET item_id=?, step_id=?, step_name=? WHERE id=?", (iid, nst["id"], nst["name"], r["id"]))
                moved.append(nst["name"])
                if r["work_id"]:
                    w = q("SELECT * FROM tech_work WHERE id=?", (r["work_id"],), one=True)
                    tech = q("SELECT * FROM users WHERE id=?", (w["tech_id"],), one=True) if w else None
                    if w and tech:
                        nit = new_by_item[iid][1]
                        rate = step_rate(tech, nst) if (w["rate"] or 0) > 0 else 0.0
                        qty = edit_step_qty(nst, nit, before, w["qty"])
                        ex("""UPDATE tech_work SET op_name=?, unit=?, qty=?, rate=?, amount=?, item_id=?, step_id=? WHERE id=?""",
                           (f"{nit['wt']['name']}: {nst['name']}", nst["unit"], qty, rate, round(qty * rate, 2), iid, nst["id"], w["id"]))
                        if round(qty * rate, 2) != round(w["amount"] or 0, 2):
                            repaid.append(f"{tech['name']}: {w['amount']:g} → {round(qty * rate, 2):g}")
                if not r["skipped"] and r["sdept"]:
                    dept_last[(iid, r["sdept"])] = r
            elif not r["skipped"]:
                # etapa nu mai există în tipul nou: dacă departamentul ei există, plata se scoate (s-a recalculat pe etapele noi)
                in_new = any(r["sdept"] and any(x["dept_id"] == r["sdept"] for x in nst) for _, (_, _, nst) in cands)
                if in_new and r["work_id"]:
                    ex("DELETE FROM tech_work WHERE id=?", (r["work_id"],))
                dropped.append(r["sname"] + ("" if in_new else " (plata rămâne)"))
        # etapele noi în plus dintr-un departament deja terminat: făcute de același tehnician, plătite după tariful nou
        for (iid, dept), r in dept_last.items():
            nit, nst_all = new_by_item[iid][1], new_by_item[iid][2]
            for x in nst_all:
                if x["dept_id"] != dept or (iid, x["id"]) in taken_new:
                    continue
                if q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, iid, x["id"]), one=True):
                    continue
                taken_new.add((iid, x["id"]))
                tech = q("SELECT * FROM users WHERE id=?", (r["done_by"],), one=True)
                wid = None
                old_w = q("SELECT rate FROM tech_work WHERE id=?", (r["work_id"],), one=True) if r["work_id"] else None
                if tech and old_w and (old_w["rate"] or 0) > 0:
                    rate = step_rate(tech, x)
                    if rate > 0:
                        qty = edit_step_qty(x, nit, before, 1)
                        cur_x = x["currency"] if "currency" in x.keys() and x["currency"] in CURRENCIES else "MDL"
                        wid = ex("""INSERT INTO tech_work (case_id, tech_id, operation_id, op_name, unit, qty, rate, amount, currency, created_by, done_on, item_id, step_id)
                                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                 (case_id, tech["id"], None, f"{nit['wt']['name']}: {x['name']}", x["unit"], qty, rate, round(qty * rate, 2),
                                  cur_x, g.user["id"], (r["done_at"] or "")[:10] or today_local().isoformat(), iid, x["id"]))
                        repaid.append(f"{tech['name']}: + {x['name']} {round(qty * rate, 2):g}")
                ex("""INSERT INTO step_done (case_id, item_id, step_id, step_name, done_by, done_at, work_id, skipped, skip_reason)
                      VALUES (?,?,?,?,?,?,?,0,'')""", (case_id, iid, x["id"], x["name"], r["done_by"], r["done_at"], wid))
                moved.append(x["name"])
        for r in q("""SELECT r.*, s.name AS sname, s.dept_id AS sdept FROM step_taken r JOIN work_steps s ON s.id=r.step_id
                      WHERE r.case_id=? AND r.item_id=?""", (case_id, o["id"])):
            tgt = pick(r["step_id"], r["sname"], r["sdept"])
            if tgt and not q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, tgt[0], tgt[1]["id"]), one=True) \
                    and not q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, tgt[0], tgt[1]["id"]), one=True):
                ex("UPDATE step_taken SET item_id=?, step_id=? WHERE id=?", (tgt[0], tgt[1]["id"], r["id"]))
        for tbl in ("step_done", "step_taken", "step_redo"):
            ex(f"DELETE FROM {tbl} WHERE case_id=? AND item_id=?", (case_id, o["id"]))
        ex("DELETE FROM case_items WHERE id=?", (o["id"],))
    implant = ""
    if f.get("on_implant"):
        info = {k: f.get("imp_" + k, "").strip()[:120] for k in ("connection", "retention", "count")}
        info["system"] = (f.get("imp_system_other", "") if f.get("imp_system") == "__other" else f.get("imp_system", "")).strip()[:120]
        implant = json.dumps(info, ensure_ascii=False)
    all_items = case_items(case_id)
    marked = {t.strip() for it in all_items for t in (it["teeth"] or "").split(",") if t.strip()}
    all_teeth = normalize_teeth(", ".join(sorted(marked)))
    connectors = parse_connectors(f.get("connectors", ""), marked)
    general = (f.get("shade_custom", "") if f.get("shade") == "__other" else f.get("shade", "")).strip()[:40]
    shade = shade_summary(general, f.get("tooth_shades", ""), marked)
    first = items[0]
    ex("""UPDATE cases SET doctor_id=?, patient_code=?, work_type_id=?, teeth=?, shade=?, due_date=?, due_time=?, notes=?,
                 variant=?, currency=?, implant=?, connectors=?, urgent=?, urgent_note=?, updated_at=datetime('now') WHERE id=?""",
       (doctor_id, patient, first["wt"]["id"], all_teeth, shade, f.get("due_date") or None,
        clean_time(f.get("due_time")) if f.get("due_date") else "", f.get("notes", "").strip(),
        first["variant"], first["wt"]["currency"], implant, connectors, urgent,
        f.get("urgent_note", "").strip()[:200] if urgent else "", case_id))
    refresh_case_summary(case_id)
    recalc_case_total(case_id)
    after = get_case_or_404(case_id)
    new_desc = "; ".join(f"{it['work_name']} ×{it['quantity']}" + (f" ({teeth_ranges(it['teeth'])})" if it["teeth"] else "")
                         for it in case_items(case_id) if not it["extra"])
    changes = []
    if old_desc != new_desc:
        changes.append(f"lucrări: {old_desc or '—'} → {new_desc}")
    for key, label in (("doctor_name", "doctor"), ("patient_code", "pacient"), ("shade", "culoare"), ("due_date", "termen"),
                       ("due_time", "ora"), ("notes", "observații")):
        a, b = (before[key] if key in before.keys() else ""), (after[key] if key in after.keys() else "")
        if (a or "") != (b or ""):
            changes.append(f"{label}: {a or '—'} → {b or '—'}" if key != "notes" else "observații modificate")
    if before["urgent"] != after["urgent"]:
        changes.append("urgent" if after["urgent"] else "nu mai e urgent")
    if (before["implant"] or "") != (after["implant"] or ""):
        changes.append("implanturi modificate")
    pay = resync_step_pay(case_id)
    if pay:
        changes.append("plata tehnicienilor recalculată: " + ", ".join(pay))
    if moved:
        changes.append("etape păstrate: " + ", ".join(dict.fromkeys(moved)))
    if dropped:
        changes.append("bife scoase: " + ", ".join(dict.fromkeys(dropped)))
    if repaid:
        changes.append("salarizare recalculată: " + "; ".join(repaid))
    ex("UPDATE cases SET edit_req_by=NULL, edit_req_note='', edit_req_at=NULL WHERE id=?", (case_id,))
    log_event(case_id, f"Caz modificat de {g.user['name']} — {reason}" + (" · " + " · ".join(changes) if changes else ""))
    flash("Cazul a fost modificat." if changes else "Nu s-a schimbat nimic în afară de motiv.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


_hdr = {"t": 0.0, "v": None}


def header_counts():
    """Toate cifrele din meniu (comenzi noi, cereri, emailuri) dintr-o singură interogare, păstrată 15 s."""
    if _hdr["v"] is None or time.time() - _hdr["t"] > 15:
        try:
            r = q("""SELECT (SELECT COUNT(*) FROM cases WHERE status='nou' AND division='lab') AS new_lab,
                            (SELECT COUNT(*) FROM cases WHERE status='nou' AND division='cam') AS new_cam,
                            (SELECT COUNT(*) FROM cases WHERE edit_req_by IS NOT NULL) AS edit_req,
                            (SELECT COUNT(*) FROM cases WHERE del_req_by IS NOT NULL) AS del_req,
                            (SELECT COUNT(*) FROM inbox_mail WHERE status='nou') AS inbox_new""", one=True)
            _hdr["v"] = {k: r[k] or 0 for k in ("new_lab", "new_cam", "edit_req", "del_req", "inbox_new")}
        except Exception:
            get_db().rollback()
            _hdr["v"] = _hdr["v"] or dict(new_lab=0, new_cam=0, edit_req=0, del_req=0, inbox_new=0)
        _hdr["t"] = time.time()
    return _hdr["v"]


@app.after_request
def bump_versions(resp):
    for cid, ids in list((g.pop("_new_scans", None) or {}).items()):
        try:
            if resp.status_code < 400:
                scan_skip_ghips(cid, ids)
        except Exception as e:  # noqa: BLE001
            get_db().rollback()
            app.logger.warning("scan skip %s: %r", cid, e)
    try:
        if request.method == "POST" or g.get("_wrote"):
            _LAST_LOCAL_WRITE[0] = time.time()
            _bump("data_ver")
            if request.method == "POST" and request.path.startswith("/admin"):
                _bump("cfg_ver")
    except Exception as e:  # noqa: BLE001
        app.logger.warning("bump: %r", e)
    return resp


@app.after_request
def header_counts_refresh(resp):
    if request.method == "POST":
        _hdr["v"] = None          # după o modificare, cifrele se recalculează la următoarea pagină
        _lab_at_cam_n["t"] = 0
    return resp


@app.context_processor
def inject_div_counts():
    """Câte comenzi noi (neprimite) are cealaltă parte — apare pe butonul ei din meniu."""
    if g.get("user") is None or not is_lab() or len(user_divs()) < 2:
        return dict(div_new={})
    h = header_counts()
    return dict(div_new={"lab": h["new_lab"], "cam": h["new_cam"]})


@app.context_processor
def inject_order_form():
    return dict(splint_groups=splint_groups, ITEM_COLORS=ITEM_COLORS, VITA_SHADES=VITA_SHADES, IMPLANT_SYSTEMS=IMPLANT_SYSTEMS, IMPLANT_CONNECTIONS=IMPLANT_CONNECTIONS,
                IMPLANT_RETENTION=IMPLANT_RETENTION, CASE_UPDATES=CASE_UPDATES, teeth_set=teeth_set,
                implant_info=lambda c: json.loads(c["implant"]) if c["implant"] else None)


@app.route("/cazuri/<int:case_id>")
@login_required
def case_detail(case_id):
    c = get_case_or_404(case_id)
    mods_new = []
    if mods_scope():
        try:
            mods_new = mods_rows(case_id)
            if mods_new:
                mods_mark_seen(case_id)
        except Exception:  # noqa: BLE001
            get_db().rollback()
    files = q("""SELECT f.*, u.name AS uploader, u.role AS uploader_role FROM files f
                 JOIN users u ON u.id=f.uploader_id WHERE f.case_id=? AND f.kind!='voce' ORDER BY f.id DESC""", (case_id,))
    if not is_lab():
        files = [f for f in files if not f["lab_only"]]
    fgroups, all_files = None, files
    if is_lab():
        dm = sort_case_files(c, q("SELECT * FROM files WHERE case_id=? ORDER BY id", (case_id,)))
        if dm:
            parts, _, has_print = case_cam_parts(c)
            want = [d for d in FILE_GROUPS if d not in ("Altele", file_dest.REF)]   # toate compartimentele CAM, ca să poți trage fișierele
            fgroups = []
            for d in FILE_GROUPS:
                fs = [dict(f, why=dm[f["id"]][1], shade=file_shade(c, f["filename"]) if d in SHADE_DESTS else None)
                      for f in files if dm.get(f["id"], (None,))[0] == d]
                shades = {}
                for f in fs:
                    if f["shade"]:
                        shades[f["shade"]] = shades.get(f["shade"], 0) + 1
                if len(shades) > 1:   # culori diferite în același compartiment: fișierele de aceeași culoare stau împreună
                    fs.sort(key=lambda f: (f["shade"] or "~", f["filename"]))
                if fs or d in want or d == file_dest.UNSORTED:
                    fgroups.append(dict(dest=d, label=FILE_GROUP_LABEL.get(d, d), files=fs,
                                        shades=sorted(shades.items()) if len(shades) > 1 else []))
            all_files, files = files, [f for f in files if f["id"] not in dm]
    # pozele (clinice, de la lucrare) stau doar în galeria „Poze” de sus, nu și în lista de fișiere
    files = [f for f in files if os.path.splitext(f["filename"])[1].lower() not in IMAGE_EXT]
    if fgroups:
        for gr in fgroups:
            gr["files"] = [f for f in gr["files"] if os.path.splitext(f["filename"])[1].lower() not in IMAGE_EXT]
    comments = q("""SELECT m.*, u.name AS author, u.role AS author_role, f.id AS audio_id FROM comments m
                    JOIN users u ON u.id=m.user_id LEFT JOIN files f ON f.id=m.audio_file_id
                    WHERE m.case_id=? ORDER BY m.id""", (case_id,))
    events = q("""SELECT e.*, u.name AS author, u.role AS author_role FROM events e LEFT JOIN users u ON u.id=e.user_id
                  WHERE e.case_id=? ORDER BY e.id DESC""", (case_id,))
    if not is_lab():
        # Medicul vede ce s-a întâmplat, dar nu cine din laborator a lucrat la caz
        hidden = ("Atribuit:", "Manopere ", "Manoperă ", "Material consumat", "Refacere", "Control calitate", "Control zilnic")
        events = [dict(e, author=e["author"] if e["author_role"] == "doctor" else None)
                  for e in events if not e["action"].startswith(hidden)]
    qc_who = q("SELECT name FROM users WHERE id=?", (c["qc_by"],), one=True)["name"] if is_lab() and c["qc_by"] else ""
    techs = q("SELECT id, name FROM users WHERE role IN ('tech','reception','admin') AND active=1 ORDER BY name") if is_lab() else []
    stock = q("SELECT * FROM stock_items ORDER BY name") if is_lab() else []
    work_types = cat_sorted(q("""SELECT * FROM work_types WHERE active=1 AND division=?
                      ORDER BY category = 'Colaborare laboratoare' DESC, category, id""", (c["division"],)), c["division"]) if can("case_prices") else []
    models = [f for f in all_files if os.path.splitext(f["filename"])[1].lower() in MODEL_EXT]
    tex_files = [f for f in all_files if os.path.splitext(f["filename"])[1].lower() in (".mtl", ".jpg", ".jpeg", ".png")]
    images = [f for f in all_files if os.path.splitext(f["filename"])[1].lower() in IMAGE_EXT]
    dicoms = [f for f in all_files if is_dicom_file(f)]
    prices = client_prices(c["doctor_id"]) if can("case_prices") else {}
    items = case_items(case_id)
    tooth_color = {}
    for n, it in enumerate(items):
        for t in teeth_set(it["teeth"]):
            tooth_color[t] = ITEM_COLORS[n % len(ITEM_COLORS)]
    if not items:
        tooth_color = {t: ITEM_COLORS[0] for t in teeth_set(c["teeth"])}
    reopens = q("""SELECT r.*, u.name AS who, u.role AS who_role FROM case_reopens r LEFT JOIN users u ON u.id=r.requested_by
                   WHERE r.case_id=? ORDER BY r.id""", (case_id,))
    reprints = {r["file_id"]: r for r in q("SELECT p.*, u.name AS req_name FROM print_redo p LEFT JOIN users u ON u.id=p.requested_by WHERE p.case_id=? AND p.status='open'", (case_id,))} if is_lab() else {}
    frounds = file_rounds(c) if is_lab() else {}
    return render_template("case_detail.html", c=c, reprints=reprints, frounds=frounds, mods_new=mods_new, qc_who=qc_who, files=all_files, rest_files=files, fgroups=fgroups, FILE_GROUPS=FILE_GROUPS, FILE_GROUP_LABEL=FILE_GROUP_LABEL, comments=comments, events=events, reopens=reopens,
                           techs=techs, stock=stock, models=models, tex_files=tex_files, images=images, dicoms=dicoms,
                           work_types=work_types, prices=prices, items=items, tooth_color=tooth_color,
                           conns={p.strip() for p in (c["connectors"] or "").split(",")}, splints=splint_groups(c["connectors"]),
                           ITEM_COLORS=ITEM_COLORS, work=case_work(case_id) if is_lab() else [],
                           ops=ops_for_case(c, g.user["id"]) if can("work_log", "salaries") else [],
                           tracks=group_tracks(c, case_tracks(c, items)), photo_counts=case_photo_counts(case_id) if is_lab() else {},
                           extra_types=extra_work_types(c["division"]) if is_lab() and c["status"] != "anulat" else [])


def is_dicom_file(f):
    ext = os.path.splitext(f["filename"])[1].lower()
    return ext in DICOM_EXT or (f["kind"] == "cbct" and ext in (".zip", "", ".ima"))


def kind_from_name(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in MODEL_EXT:
        return "scan"
    if ext in IMAGE_EXT or ext in (".heic", ".heif"):
        return "foto"
    if ext in DICOM_EXT or ext == ".zip":
        return "cbct"
    return "document"


# ---------------------------------------------------------------- Fișiere mari (peste limita de ~4.5 MB pe cerere)
# Browserul trimite fișierele mari în bucăți de câțiva MB (/incarcare/bucata), apoi formularul trimite doar
# referințele lor în câmpul „<nume>__big”. Bucățile stau în Blob (serverele Vercel nu au disc comun).
CHUNK_MAX = 3_800_000


def _chunk_key(uid, token, i):
    return f"tmpup/{uid}/{token}/{i:05d}"


@app.route("/incarcare/bucata", methods=["POST"])
@login_required
def upload_chunk():
    if g.user is None:
        return jsonify(ok=False, err="nu ești logat — reîncarcă pagina"), 401
    token, i = request.form.get("t", ""), request.form.get("i", type=int)
    part = request.files.get("b")
    if not re.fullmatch(r"[a-f0-9]{16,40}", token or "") or i is None or not (0 <= i < 5000) or part is None:
        app.logger.warning("bad chunk: t=%r i=%r part=%s ct=%s len=%s", token[:8], i, part is not None,
                           request.content_type, request.content_length)
        return jsonify(ok=False, err="cerere incompletă"), 400
    data = part.read(CHUNK_MAX + 1)
    if len(data) > CHUNK_MAX:
        abort(413)
    key = _chunk_key(g.user["id"], token, i)
    if storage.ENABLED:
        try:
            storage.api().put_blob(storage.PREFIX + key, data, access=storage.ACCESS, allow_overwrite=True,
                                   add_random_suffix=False, content_type="application/octet-stream")
        except Exception:  # noqa: BLE001
            return jsonify(ok=False, err="stocarea nu răspunde, încearcă din nou"), 503
    else:
        path = os.path.join(app.config["DATA_DIR"], key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    return jsonify(ok=True)


def blob_direct_flags():
    """Ce a confirmat testul de la pornire: încărcare (put) / citire (get) directă în / din Blob din browser."""
    now = time.time()
    if now - _bd["t"] > 300:
        try:
            row = q("SELECT v FROM app_meta WHERE k='blob_direct'", one=True)
            _bd["v"] = json.loads(row["v"]) if row else {}
        except Exception:  # noqa: BLE001
            _bd["v"] = {}
        _bd["t"] = now
    return _bd["v"]


_bd = {"t": 0.0, "v": {}}


@app.route("/incarcare/semnat", methods=["POST"])
@login_required
def upload_presign():
    """Linkuri semnate: browserul pune fișierele direct în Blob (fără bucăți prin server)."""
    import blobsign
    if not (storage.ENABLED and blobsign.ENABLED and blob_direct_flags().get("put")):
        return jsonify(ok=False)
    try:
        files = json.loads(request.form.get("f") or "[]")[:200]
    except ValueError:
        return jsonify(ok=False), 400
    out = []
    try:
        tok = blobsign.issue()
        for f in files:
            ext = os.path.splitext(secure_filename(str(f.get("name", ""))))[1].lower()[:13]
            ext = ext if re.fullmatch(r"\.[a-z0-9]{1,12}", ext) else ""
            fid = uuid.uuid4().hex + ext
            key = storage.PREFIX + storage.file_key(None, f"@{g.user['id']}/{fid}")
            out.append(dict(id=fid, url=blobsign.presign_put(key, 6 * 3600, tok)))
    except Exception as e:  # noqa: BLE001
        app.logger.warning("presign: %r", e)
        return jsonify(ok=False)
    return jsonify(ok=True, files=out, headers=blobsign.PUT_HEADERS)


@app.route("/incarcare/jurnal", methods=["POST"])
@login_required
def upload_client_log():
    """Browserul raportează o încărcare directă eșuată (apoi trece pe drumul vechi)."""
    app.logger.warning("încărcare directă eșuată în browser: %s", (request.form.get("m") or "")[:500])
    return jsonify(ok=True)


class BigUpload:
    """Un fișier mare reasamblat din bucăți — se comportă ca un fișier încărcat obișnuit."""
    def __init__(self, filename, path):
        self.filename, self._path = filename, path
        self.mimetype = "application/octet-stream"

    def save(self, dst):
        os.replace(self._path, dst)

    def __bool__(self):
        return True


def _assemble(meta):
    token, n, name = meta.get("t", ""), int(meta.get("n", 0)), str(meta.get("name", "fisier"))[:200]
    if not re.fullmatch(r"[a-f0-9]{16,40}", token) or not (0 < n <= 5000):
        return None
    tmp = os.path.join(app.config["DATA_DIR"], "tmpup", uuid.uuid4().hex)
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    with open(tmp, "wb") as out:
        for i in range(n):
            key = _chunk_key(g.user["id"], token, i)
            if storage.ENABLED:
                data = storage.get(key)
            else:
                lp = os.path.join(app.config["DATA_DIR"], key)
                data = open(lp, "rb").read() if os.path.exists(lp) else None
            if data is None:
                out.close()
                os.remove(tmp)
                return None
            out.write(data)
    for i in range(n):  # curățăm bucățile
        key = _chunk_key(g.user["id"], token, i)
        if storage.ENABLED:
            storage.delete(key)
        else:
            try:
                os.remove(os.path.join(app.config["DATA_DIR"], key))
            except OSError:
                pass
    return BigUpload(name, tmp)


class DirectUpload:
    """Fișier pus de browser direct în Blob (link semnat): avem doar cheia, octeții nu trec prin server."""
    def __init__(self, filename, stored, size):
        self.filename, self.direct, self.size = filename, stored, size
        self.mimetype = "application/octet-stream"

    def save(self, dst):
        data = storage.get(storage.file_key(None, self.direct))
        if data is None:
            raise OSError("fișierul nu e în stocare")
        with open(dst, "wb") as fh:
            fh.write(data)

    def __bool__(self):
        return True


DIRECT_ID_RE = re.compile(r"[a-f0-9]{32}(\.[a-z0-9]{1,12})?")


def request_files(name):
    """Fișierele unui câmp de formular: cele trimise direct + cele mari, trimise în bucăți + cele puse direct în Blob."""
    out = [f for f in request.files.getlist(name) if f and f.filename]
    try:
        direct = json.loads(request.form.get(name + "__direct") or "[]")
    except ValueError:
        direct = []
    for meta in direct if isinstance(direct, list) else []:
        fid = str(meta.get("id", "")) if isinstance(meta, dict) else ""
        fname = str(meta.get("name", "fisier"))[:200] if isinstance(meta, dict) else ""
        stored = f"@{g.user['id']}/{fid}"
        size = storage.head_size(storage.file_key(None, stored)) if DIRECT_ID_RE.fullmatch(fid) else None
        if size:
            out.append(DirectUpload(fname, stored, size))
        else:
            app.logger.warning("încărcare directă negăsită: %s %s", fid, fname)
            flash(f"Fișierul {fname[:80]} nu s-a putut încărca complet — încearcă din nou.", "error")
    try:
        metas = json.loads(request.form.get(name + "__big") or "[]")
    except ValueError:
        metas = []
    for meta in metas if isinstance(metas, list) else []:
        up = _assemble(meta) if isinstance(meta, dict) else None
        if up:
            out.append(up)
        else:
            flash(f"Fișierul {str(meta.get('name', ''))[:80]} nu s-a putut încărca complet — încearcă din nou.", "error")
    return out


def save_uploads(case_id, uploads, kind):
    if kind == "auto":
        n = 0
        for up in uploads:
            if up and up.filename:
                n += save_uploads(case_id, [up], kind_from_name(up.filename))
        return n
    if kind not in FILE_KIND_LABEL:
        kind = "document"
    if kind == "design" and not is_lab():
        kind = "document"
    folder = upload_dir(case_id)
    os.makedirs(folder, exist_ok=True)
    n = 0
    for up in uploads:
        if not up or not up.filename:
            continue
        original = os.path.basename(up.filename.replace("\\", "/"))[:200]
        if getattr(up, "direct", None):
            ex("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
               (case_id, g.user["id"], kind, original, up.direct, up.size))
            n += 1
            continue
        ext = os.path.splitext(secure_filename(original))[1].lower()
        stored = uuid.uuid4().hex + ext
        path = os.path.join(folder, stored)
        up.save(path)
        storage.push_file(case_id, stored, path)
        ex("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
           (case_id, g.user["id"], kind, original, stored, os.path.getsize(path)))
        n += 1
    if n:
        ex("UPDATE cases SET updated_at=datetime('now') WHERE id=?", (case_id,))
    return n


VOICE_EXT = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
             "audio/aac": ".aac", "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav"}
VOICE_MAX = 25 * 1024 * 1024


def save_voice(case_id, up):
    """Salvează un mesaj vocal înregistrat în browser. Întoarce id-ul fișierului sau None."""
    if not up or not up.filename:
        return None
    mime = (up.mimetype or "").split(";")[0].strip().lower()
    ext = VOICE_EXT.get(mime) or os.path.splitext(up.filename)[1].lower()
    if ext not in set(VOICE_EXT.values()):
        return None
    folder = upload_dir(case_id)
    os.makedirs(folder, exist_ok=True)
    stored = uuid.uuid4().hex + ext
    path = os.path.join(folder, stored)
    up.save(path)
    size = os.path.getsize(path)
    if size < 200 or size > VOICE_MAX:
        os.remove(path)
        return None
    storage.push_file(case_id, stored, path)
    stamp = now_local().strftime("%d.%m %H:%M")
    return ex("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
              (case_id, g.user["id"], "voce", f"Mesaj vocal {stamp}{ext}", stored, size))


def post_message(case_id, body, voice_id=None):
    """Mesaj în discuția cazului (text și/sau vocal) + notificarea celeilalte părți."""
    ex("INSERT INTO comments (case_id, user_id, body, audio_file_id) VALUES (?,?,?,?)",
       (case_id, g.user["id"], body[:5000], voice_id))
    ex("UPDATE cases SET updated_at=datetime('now') WHERE id=?", (case_id,))
    c = get_case_or_404(case_id)
    text = ("🎙 Mesaj vocal" + (f" · {body[:500]}" if body else "")) if voice_id else body[:600]
    if is_lab():
        notify_doctor(c, "comentariu", text)
    else:
        notify_lab(c, ("🎙 Mesaj vocal" if voice_id else "Mesaj nou") + f" de la {c['doctor_name']} · {c['code']}",
                   [case_line(c), "", text])


@app.route("/cazuri/<int:case_id>/incarca", methods=["POST"])
@login_required
def case_upload(case_id):
    get_case_or_404(case_id)
    kind = request.form.get("kind", "document")
    n = save_uploads(case_id, request_files("files"), kind)
    if n:
        log_event(case_id, f"Încărcate {n} fișiere ({FILE_KIND_LABEL.get(kind, kind)})")
        flash(f"{n} fișier(e) încărcate.", "ok")
    else:
        flash("Nu ai ales niciun fișier.", "error")
    return redirect(url_for("case_detail", case_id=case_id) + "#fisiere")


@app.route("/cazuri/<int:case_id>/poza", methods=["POST"])
@login_required
def case_photo(case_id):
    """Poză făcută cu camera telefonului (de obicei la scanarea fișei QR), legată de o etapă."""
    c = get_case_or_404(case_id)
    if not is_lab():
        abort(403)
    nxt = request.form.get("next", "")
    back = nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("case_detail", case_id=case_id)
    ajax = request.headers.get("X-Requested-With") == "fetch"
    step = request.form.get("step", "").strip()[:120]
    note = request.form.get("note", "").strip()[:500]
    lab_only = 0 if request.form.get("show_clinic") else 1
    folder = upload_dir(case_id)
    os.makedirs(folder, exist_ok=True)
    stamp = now_local().strftime("%d.%m %H.%M")
    n = 0
    for up in request.files.getlist("photo"):
        ext = os.path.splitext(secure_filename(up.filename or ""))[1].lower() if up else ""
        if not up or not up.filename or not ((up.mimetype or "").startswith("image/") or ext in IMAGE_EXT):
            continue
        if ext not in IMAGE_EXT:
            ext = ".jpg"
        stored = uuid.uuid4().hex + ext
        path = os.path.join(folder, stored)
        up.save(path)
        storage.push_file(case_id, stored, path)
        name = f"Poză {step or 'lucrare'} {stamp}{ext}".replace("/", "-")
        ex("""INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size, step_label, note, lab_only)
              VALUES (?,?,?,?,?,?,?,?,?)""", (case_id, g.user["id"], "foto", name, stored, os.path.getsize(path), step, note, lab_only))
        n += 1
    if n:
        ex("UPDATE cases SET updated_at=datetime('now') WHERE id=?", (case_id,))
    # Telefonul trimite pozele pe rând (fiecare sub limita serverului); ultima cerere are „total”
    total = request.form.get("total", type=int) or (n if not ajax else 0)
    if total:
        log_event(case_id, f"{'Poză adăugată' if total == 1 else str(total) + ' poze adăugate'}{' · ' + step if step else ''}")
        flash(f"📷 {'Poza a fost salvată' if total == 1 else str(total) + ' poze au fost salvate'} în caz{' la „' + step + '”' if step else ''}.", "ok")
    elif not n and not ajax:
        flash("Nu am primit nicio poză.", "error")
    if ajax:
        return jsonify(ok=bool(n), n=n)
    return redirect(back)


def case_photo_counts(case_id):
    """Câte poze are fiecare etapă (după numele etapei)."""
    out = {}
    for r in q("SELECT step_label, COUNT(*) AS n FROM files WHERE case_id=? AND step_label!='' GROUP BY step_label", (case_id,)):
        out[r["step_label"]] = r["n"]
    return out


GZ_EXT = (".stl", ".ply", ".obj", ".dcm", ".constructioninfo", ".xml", ".json", ".txt", ".csv")


VIEW_EXT = (".stl", ".ply", ".obj", ".mtl", ".png", ".jpg", ".jpeg", ".webp")


def direct_view(case_key, stored_name, filename):
    """Vizualizatorul ia modelele 3D direct de la CDN-ul Blob (link semnat), fără să treacă prin server.
    Întoarce un redirect sau None (atunci se servește ca înainte)."""
    if not (storage.ENABLED and os.path.splitext(filename or "")[1].lower() in VIEW_EXT and blob_direct_flags().get("get")):
        return None
    try:
        import blobsign
        url = blobsign.presign_get(storage.PREFIX + storage.file_key(case_key, stored_name), stable=True)
    except Exception as e:  # noqa: BLE001
        app.logger.warning("presign get: %r", e)
        return None
    resp = redirect(url, code=302)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


def send_stored(path, filename, as_attachment, mimetype=None):
    """Trimite un fișier încărcat. Modelele 3D (STL etc.) pleacă comprimate gzip — cam jumătate din mărime, deci se încarcă
    de ~2 ori mai repede; browserul le decomprimă singur. Copia comprimată rămâne pe disc pentru cererile următoare."""
    ext = os.path.splitext(filename or path)[1].lower()
    size = os.path.getsize(path)
    if ext in GZ_EXT and size > 128 * 1024 and "gzip" in (request.headers.get("Accept-Encoding") or "").lower():
        gz = path + ".gz"
        try:
            if not os.path.exists(gz) or os.path.getmtime(gz) < os.path.getmtime(path):
                import gzip
                tmp = f"{gz}.{uuid.uuid4().hex}"
                with open(path, "rb") as src, gzip.open(tmp, "wb", compresslevel=5) as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                os.replace(tmp, gz)
            resp = send_file(gz, as_attachment=as_attachment, download_name=filename, conditional=False,
                             mimetype=mimetype or mimetypes.guess_type(filename or "")[0] or "application/octet-stream")
            resp.headers["Content-Encoding"] = "gzip"
            resp.headers["Vary"] = "Accept-Encoding"
            resp.headers["X-Original-Size"] = str(size)
            return resp
        except OSError as e:
            app.logger.warning("gzip %s: %s", filename, e)
    return send_file(path, as_attachment=as_attachment, download_name=filename, conditional=True, mimetype=mimetype)


@app.route("/fisiere/<int:file_id>")
@login_required
def file_download(file_id):
    f = q("SELECT * FROM files WHERE id=?", (file_id,), one=True)
    if f is None:
        abort(404)
    get_case_or_404(f["case_id"])
    if f["lab_only"] and not is_lab():
        abort(404)
    inline = request.args.get("inline") == "1"
    if inline and f["kind"] != "voce":
        r = direct_view(f["case_id"], f["stored_name"], f["filename"])
        if r is not None:
            return r
    path = os.path.join(upload_dir(f["case_id"]), f["stored_name"])
    if not storage.ensure_local_file(f["case_id"], f["stored_name"], path):
        abort(404)
    mime = None
    if f["kind"] == "voce":  # browserul trebuie să știe că e audio (nu video/webm)
        mime = {v: k for k, v in VOICE_EXT.items()}.get(os.path.splitext(f["stored_name"])[1].lower())
    resp = send_stored(path, f["filename"], not inline, mime)
    # un fișier încărcat nu se mai schimbă (alt conținut = alt id): browserul îl ține minte o săptămână,
    # deci vizualizatorul nu mai descarcă din nou aceleași STL-uri la fiecare deschidere a cazului
    resp.headers["Cache-Control"] = "private, max-age=604800, immutable"
    return resp


@app.route("/fisiere/<int:file_id>/sterge", methods=["POST"])
@login_required
def file_delete(file_id):
    f = q("SELECT * FROM files WHERE id=?", (file_id,), one=True)
    if f is None:
        abort(404)
    get_case_or_404(f["case_id"])
    if f["uploader_id"] != g.user["id"] and g.user["role"] != "admin":
        abort(403)
    try:
        os.remove(os.path.join(upload_dir(f["case_id"]), f["stored_name"]))
    except FileNotFoundError:
        pass
    storage.delete_file(f["case_id"], f["stored_name"])
    ex("DELETE FROM files WHERE id=?", (file_id,))
    log_event(f["case_id"], f"Fișier șters: {f['filename']}")
    img = os.path.splitext(f["filename"])[1].lower() in IMAGE_EXT
    flash("Poză ștearsă." if img else "Fișier șters.", "ok")
    return redirect(url_for("case_detail", case_id=f["case_id"]) + ("#poze" if img else "#fisiere"))


@app.route("/cazuri/<int:case_id>/arhiva")
@login_required
def case_zip(case_id):
    c = get_case_or_404(case_id)
    files = q("SELECT * FROM files WHERE case_id=? ORDER BY kind, id", (case_id,))
    if not is_lab():
        files = [f for f in files if not f["lab_only"]]
    buf = io.BytesIO()
    used = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            path = os.path.join(upload_dir(case_id), f["stored_name"])
            if not storage.ensure_local_file(case_id, f["stored_name"], path):
                continue
            arc = f"{f['kind']}/{f['filename']}"
            i = 1
            while arc in used:
                root, ext = os.path.splitext(f["filename"])
                arc = f"{f['kind']}/{root} ({i}){ext}"
                i += 1
            used.add(arc)
            z.write(path, arc)
        z.writestr("fisa_caz.txt", case_sheet_text(c))
    buf.seek(0)
    log_event(case_id, "Arhivă descărcată")
    return send_file(buf, as_attachment=True, download_name=f"{c['code']}.zip", mimetype="application/zip")


def case_sheet_text(c):
    return "\n".join([
        f"Caz: {c['code']}",
        f"Doctor: {c['doctor_name']} ({c['clinic'] or '-'})",
        f"Pacient (cod): {c['patient_code']}",
        f"Lucrare: {c['work_name'] or '-'} x {c['quantity']}",
        f"Variantă: {VARIANTS.get(c['variant'], c['variant'])}",
        f"Dinți: {c['teeth'] or '-'}",
        f"Culoare: {c['shade'] or '-'}",
        f"Coroane unite: {', '.join(splint_groups(c['connectors'])) or '-'}",
        f"Termen: {c['due_date'] or '-'}" + (f" · fixare la {c['due_time']}" if c["due_time"] else "") + (" · URGENT" + (f" ({c['urgent_note']})" if c["urgent_note"] else "") if c["urgent"] else ""),
        f"Status: {STATUS_LABEL.get(c['status'], c['status'])}",
        "",
        "Observații:",
        c["notes"] or "-",
    ])


@app.route("/cazuri/<int:case_id>/comentariu", methods=["POST"])
@login_required
def case_comment(case_id):
    get_case_or_404(case_id)
    body = request.form.get("body", "").strip()
    voice_id = save_voice(case_id, request.files.get("voice"))
    if request.files.get("voice") and request.files["voice"].filename and not voice_id:
        flash("Mesajul vocal nu a putut fi salvat (format necunoscut sau prea mare).", "error")
    if body or voice_id:
        post_message(case_id, body, voice_id)
        if voice_id:
            log_event(case_id, "Mesaj vocal trimis")
    return redirect(url_for("case_detail", case_id=case_id) + "#discutie")


@app.route("/cazuri/<int:case_id>/termen", methods=["POST"])
@login_required
def case_due(case_id):
    """Doctorul cazului sau laboratorul schimbă termenul și ora fixării la pacient."""
    c = get_case_or_404(case_id)
    if c["status"] in ("livrat", "anulat"):
        abort(403)
    d = (request.form.get("due_date") or "").strip()[:10]
    try:
        d = date.fromisoformat(d).isoformat() if d else ""
    except ValueError:
        flash("Data nu e validă.", "error")
        return redirect(url_for("case_detail", case_id=case_id))
    if c["urgent"] and not d:
        flash("Un caz urgent trebuie să aibă termen.", "error")
        return redirect(url_for("case_detail", case_id=case_id))
    t = clean_time(request.form.get("due_time")) if d else ""
    if (d or None) == c["due_date"] and t == c["due_time"]:
        return redirect(url_for("case_detail", case_id=case_id))
    ex("UPDATE cases SET due_date=?, due_time=?, updated_at=datetime('now') WHERE id=?", (d or None, t, case_id))
    c = get_case_or_404(case_id)
    log_event(case_id, due_text(c).replace("Termen:", "Termen schimbat:"))
    if not is_lab():
        notify_lab(c, f"Termen schimbat · {c['code']}", [case_line(c), due_text(c)])
    flash("Termenul a fost actualizat.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/urgent", methods=["POST"])
@login_required
def case_urgent(case_id):
    """Doctorul (sau laboratorul) marchează / scoate urgența. Se aplică imediat."""
    c = get_case_or_404(case_id)
    on = 1 if request.form.get("urgent") == "1" else 0
    note = request.form.get("urgent_note", "").strip()[:200] if on else ""
    if on == c["urgent"] and note == c["urgent_note"]:
        return redirect(url_for("case_detail", case_id=case_id))
    ex("UPDATE cases SET urgent=?, urgent_note=?, updated_at=datetime('now') WHERE id=?", (on, note, case_id))
    log_event(case_id, ("Marcat URGENT" + (f": {note}" if note else "")) if on else "Urgența a fost scoasă")
    c = get_case_or_404(case_id)
    if not is_lab():
        notify_lab(c, (f"🔴 URGENT · {c['code']}" if on else f"Nu mai e urgent · {c['code']}"),
                   [case_line(c), due_text(c)]
                   + ([f"Motiv: {note}"] if note else []))
    flash("Cazul e marcat urgent." if on else "Urgența a fost scoasă.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/actualizare", methods=["POST"])
@login_required
def case_update(case_id):
    """Clinica adaugă pe parcurs informații în același caz: probe, poze, scanări noi."""
    c = get_case_or_404(case_id)
    what = request.form.get("what", "")
    what = what if what in CASE_UPDATES else "Altele"
    body = request.form.get("body", "").strip()[:4000]
    n = save_uploads(case_id, request_files("files"), "auto")
    if not body and not n:
        flash("Scrie un mesaj sau atașează fișiere.", "error")
        return redirect(url_for("case_detail", case_id=case_id) + "#adauga")
    text = what + (f" — {body}" if body else "") + (f"  [+{n} fișier{'e' if n != 1 else ''}]" if n else "")
    ex("INSERT INTO comments (case_id, user_id, body) VALUES (?,?,?)", (case_id, g.user["id"], text))
    ex("UPDATE cases SET updated_at=datetime('now') WHERE id=?", (case_id,))
    log_event(case_id, f"Actualizare: {what}" + (f" ({n} fișiere)" if n else ""))
    if is_lab():
        notify_doctor(c, "comentariu", text[:600])
    # administratorii + tehnicienii care lucrează deja pe caz (fără cel care a adăugat)
    who = "Clinica" if not is_lab() else g.user["name"]
    link = public_url(url_for("case_detail", case_id=case_id))
    for u in case_participants(c):
        if u["id"] != g.user["id"]:
            send_to_user(u, case_id, f"🆕 {what} · {c['code']}", [case_line(c), f"Adăugat de: {c['doctor_name'] if not is_lab() else who}", ""]
                         + ([body[:600]] if body else []) + ([f"{n} fișier(e) noi atașate"] if n else []), link, "Deschide lucrarea")
    _MODS.clear()
    flash("Am adăugat la caz. Laboratorul a fost anunțat." if not is_lab() else "Am adăugat la caz.", "ok")
    return redirect(url_for("case_detail", case_id=case_id) + "#discutie")


# Ce poate face doctorul: (status curent) -> statusuri permise
DOCTOR_TRANSITIONS = {
    "aprobare": {"productie", "corecturi"},
    "nou": {"anulat"},
}


@app.route("/cazuri/<int:case_id>/status", methods=["POST"])
@login_required
def case_status(case_id):
    c = get_case_or_404(case_id)
    new = request.form.get("status", "")
    if new not in STATUS_LABEL:
        abort(400)
    if not is_lab() and new not in DOCTOR_TRANSITIONS.get(c["status"], set()):
        abort(403)
    if not is_lab() and new == "anulat" and c["redo_open"]:
        abort(403)  # o refacere nu se anulează din partea clientului
    if move_case(c, new, stage_for_status(c, new), request.form.get("note", "").strip()) is not False:
        flash(f"Status schimbat: {STATUS_LABEL[new]}", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/etapa", methods=["POST"])
@perm_required("production")
def case_stage(case_id):
    c = get_case_or_404(case_id)
    stage = request.form.get("stage", "")
    if stage not in STAGE_STATUS:
        abort(400)
    if c["stage"] != stage:
        if move_case(c, STAGE_STATUS[stage], stage) is not False:
            flash(f"{c['code']} → {STAGE_LABEL[stage]}", "ok")
    back = request.form.get("back", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/atribuie", methods=["POST"])
@perm_required("production")
def case_assign(case_id):
    c = get_case_or_404(case_id)
    tech_id = request.form.get("tech_id")
    tech_id = int(tech_id) if tech_id else None
    if tech_id and not q("SELECT 1 FROM users WHERE id=? AND role IN ('tech','reception','admin')", (tech_id,), one=True):
        abort(400)
    ex("UPDATE cases SET tech_id=?, updated_at=datetime('now') WHERE id=?", (tech_id, case_id))
    if c["status"] == "nou" and tech_id:
        move_case(c, "primit", "primit")
    name = q("SELECT name FROM users WHERE id=?", (tech_id,), one=True)["name"] if tech_id else "nimeni"
    log_event(case_id, f"Atribuit: {name}")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/pret", methods=["POST"])
@perm_required("case_prices")
def case_price(case_id):
    c = get_case_or_404(case_id)
    f = request.form
    currency = f.get("currency") if f.get("currency") in CURRENCIES else "MDL"
    items = case_items(case_id)
    if items:
        total = 0.0
        for it in items:
            try:
                p = round(float(str(f.get(f"price_{it['id']}", it["price"])).replace(",", ".")), 2)
                qty = max(1, int(f.get(f"qty_{it['id']}", it["quantity"])))
            except (ValueError, AttributeError):
                abort(400)
            ex("UPDATE case_items SET price=?, quantity=?, currency=? WHERE id=?", (p, qty, currency, it["id"]))
            if not it["extra"] or it["billed"]:  # lucrarea suplimentară încă nepredată nu intră în total
                total += p
        price = round(total, 2)
        ex("UPDATE cases SET price_total=?, currency=?, quantity=?, updated_at=datetime('now') WHERE id=?",
           (price, currency, sum(max(1, int(f.get(f"qty_{it['id']}", it["quantity"]))) for it in items), case_id))
    else:
        wt_id = int(f.get("work_type_id") or 0) or None
        qty = max(1, int(f.get("quantity") or 1))
        try:
            price = float(f.get("price_total", "0").replace(",", "."))
        except ValueError:
            abort(400)
        variant = "stl" if f.get("variant") == "stl" else "cad"
        ex("""UPDATE cases SET work_type_id=?, quantity=?, price_total=?, variant=?, currency=?,
              updated_at=datetime('now') WHERE id=?""", (wt_id, qty, price, variant, currency, case_id))
    done = f.get("done_at", "")
    if done:  # data finalizării decide în raportul cărei luni intră cazul
        try:
            datetime.strptime(done, "%Y-%m-%d")
            ex("UPDATE cases SET done_at=? WHERE id=?", (done + " 12:00:00", case_id))
        except ValueError:
            pass
    log_event(case_id, f"Preț actualizat: {fmt_money(price, currency)}")
    flash("Prețul a fost actualizat.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cazuri/<int:case_id>/material", methods=["POST"])
@perm_required("stock", "production")
def case_material(case_id):
    get_case_or_404(case_id)
    item = q("SELECT * FROM stock_items WHERE id=?", (request.form.get("item_id"),), one=True)
    try:
        qty = float(request.form.get("qty", "0").replace(",", "."))
    except ValueError:
        qty = 0
    if not item or qty <= 0:
        flash("Alege materialul și cantitatea.", "error")
    else:
        ex("INSERT INTO stock_moves (item_id, delta, reason, case_id, user_id) VALUES (?,?,?,?,?)",
           (item["id"], -qty, "Consum pe caz", case_id, g.user["id"]))
        ex("UPDATE stock_items SET qty = qty - ? WHERE id=?", (qty, item["id"]))
        log_event(case_id, f"Material consumat: {item['name']} {qty:g} {item['unit']}")
        flash("Consumul a fost înregistrat.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


# --------------------------------------------------------------------------
# Producție: panou, etichete QR, scanare
# --------------------------------------------------------------------------
BOARD_SQL = """SELECT c.*, d.name AS doctor_name, d.clinic AS clinic, t.name AS tech_name,
                      COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name
               FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN users t ON t.id=c.tech_id
               LEFT JOIN work_types w ON w.id=c.work_type_id"""


# ---------------------------------------------------------------- control calitate final (1LAB)
def qc_full():
    return bool(g.get("user")) and (is_owner(g.user) or "qc" in user_perms(g.user))


def case_late(c):
    """Termenul de fixare a trecut (data de ieri sau mai veche, ori azi după ora fixării)."""
    d = (c["due_date"] or "")[:10]
    if not d:
        return False
    now = now_local()
    today = now.strftime("%Y-%m-%d")
    return d < today or (d == today and bool(c["due_time"]) and c["due_time"] <= now.strftime("%H:%M"))


def qc_can(c=None):
    """Dorin / proprietarul: orice lucrare. Cu dreptul „qc_late” (ex. administratorul de la Control zilnic):
    doar lucrările cu termenul depășit, ca să se poată închide din urmă cele deja livrate."""
    if qc_full():
        return True
    if not (g.get("user") and "qc_late" in user_perms(g.user)):
        return False
    return True if c is None else case_late(c)


def qc_rows():
    rows = q(BOARD_SQL + """ WHERE c.division='lab' AND c.status='gata' AND c.qc_status!='ok'
                            ORDER BY c.due_date='', c.due_date, c.id""")
    return rows if qc_full() else [r for r in rows if case_late(r)]


_QC_LEFT = {}


def qc_left():
    if not qc_can():
        return 0
    k = "full" if qc_full() else "late"
    v = _QC_LEFT.get(k)
    if not v or time.time() - v[0] > 120:
        try:
            v = (time.time(), len(qc_rows()))
            _QC_LEFT[k] = v
        except Exception:  # noqa: BLE001
            get_db().rollback()
            return 0
    return v[1]


# ---------- Modificări la cazuri: scanări, probe, mesaje noi de la clinică după ultima vizită ----------
_MODS = {}


def mods_since():
    r = q("SELECT v FROM app_meta WHERE k='mods_since'", one=True)
    return r["v"] if r else "2026-12-28 00:00:00"


def mods_scope():
    """Cine vede: administratorii (toate cazurile active) și tehnicienii (doar cazurile la care au lucrat)."""
    if not g.get("user") or not is_lab():
        return None
    if g.user["role"] == "admin":
        return "all"
    return "mine" if can("production") else None


def _mod_like():
    labels = " OR ".join("cm.body LIKE ?" for _ in CASE_UPDATES + ["Altele"])
    return f"(au.role='doctor' OR {labels})", [x + "%" for x in CASE_UPDATES + ["Altele"]]


def mods_rows(case_id=None):
    sc = mods_scope()
    if not sc:
        return []
    me = g.user["id"]
    like, args = _mod_like()
    mine = "" if sc == "all" else """ AND (c.tech_id=? OR EXISTS (SELECT 1 FROM step_taken t WHERE t.case_id=c.id AND t.taken_by=?)
                                        OR EXISTS (SELECT 1 FROM step_done d WHERE d.case_id=c.id AND d.done_by=?))"""
    sql = f"""SELECT c.id, c.code, c.patient_code, c.due_date, c.division, cm.body, cm.created_at, au.name AS author, au.role AS author_role
              FROM comments cm JOIN cases c ON c.id=cm.case_id JOIN users au ON au.id=cm.user_id
              LEFT JOIN case_seen s ON s.case_id=c.id AND s.user_id=?
              WHERE c.status NOT IN ('livrat','anulat') AND cm.user_id!=? AND {like}
                AND cm.created_at > COALESCE(s.seen_at, ?) {mine} {"AND c.id=?" if case_id else ""}
              ORDER BY cm.created_at DESC"""
    p = [me, me] + args + [mods_since()] + ([] if sc == "all" else [me, me, me]) + ([case_id] if case_id else [])
    out = {}
    for r in q(sql, tuple(p)):
        if r["id"] not in out:
            out[r["id"]] = dict(r, n=0)
        out[r["id"]]["n"] += 1
    return list(out.values())


def mods_left():
    if not mods_scope():
        return 0
    uid = g.user["id"]
    v = _MODS.get(uid)
    if not v or time.time() - v[0] > 120:
        try:
            v = (time.time(), len(mods_rows()))
            _MODS[uid] = v
        except Exception:  # noqa: BLE001
            get_db().rollback()
            return 0
    return v[1]


def mods_mark_seen(case_id):
    ex("DELETE FROM case_seen WHERE user_id=? AND case_id=?", (g.user["id"], case_id))
    ex("INSERT INTO case_seen (user_id, case_id, seen_at) VALUES (?,?,?)",
       (g.user["id"], case_id, datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")))
    _MODS.pop(g.user["id"], None)


def case_participants(c):
    """Administratorii + tehnicienii care au preluat/predat o etapă în caz (și în perechea lui CAM)."""
    ids = [c["id"]]
    try:
        ids += [int(x) for x in (c["cam_parallel_ids"] or "").split(",") if x.strip().isdigit()]
    except (KeyError, IndexError):
        pass
    ph = ",".join("?" * len(ids))
    return q(f"""SELECT * FROM users WHERE active=1 AND role!='doctor' AND (role='admin' OR id=?
                 OR id IN (SELECT taken_by FROM step_taken WHERE case_id IN ({ph}))
                 OR id IN (SELECT done_by FROM step_done WHERE case_id IN ({ph})))""",
             tuple([c["tech_id"] or 0] + ids + ids))


@app.route("/modificari")
@login_required
def mods_list():
    if not mods_scope():
        abort(403)
    if request.args.get("toate") == "1":
        for r in mods_rows():
            mods_mark_seen(r["id"])
        return redirect(url_for("mods_list"))
    return render_template("mods_list.html", rows=mods_rows(), scope=mods_scope())


@app.route("/cazuri/<int:case_id>/control-calitate", methods=["POST"])
@login_required
def case_qc(case_id):
    c = get_case_or_404(case_id)
    if not qc_can(c):
        abort(403)
    act, note = request.form.get("act"), request.form.get("note", "").strip()[:500]
    if act == "ok":
        ex("UPDATE cases SET qc_status='ok', qc_by=?, qc_at=datetime('now'), qc_note=? WHERE id=?", (g.user["id"], note, case_id))
        log_event(case_id, "Control calitate: verificat ✓" + (f" — {note}" if note else ""))
        flash(f"{c['code']}: verificat — se poate elibera.", "ok")
    elif act == "respins":
        if not note:
            flash("Scrie motivul, ca tehnicianul să știe ce are de corectat.", "error")
            return redirect(url_for("case_detail", case_id=case_id) + "#qc")
        ex("UPDATE cases SET qc_status='respins', qc_by=?, qc_at=datetime('now'), qc_note=? WHERE id=?", (g.user["id"], note, case_id))
        log_event(case_id, f"Control calitate: RESPINS — {note}")
        if c["status"] == "gata":
            move_case(c, "productie", "control")
        flash(f"{c['code']}: respins, întors în producție.", "ok")
    elif act == "anuleaza":
        ex("UPDATE cases SET qc_status='', qc_by=NULL, qc_at=NULL, qc_note='' WHERE id=?", (case_id,))
        log_event(case_id, "Control calitate: verificarea a fost anulată")
    _QC_LEFT["t"] = 0.0
    back = request.form.get("back", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("case_detail", case_id=case_id) + "#qc")


@app.route("/control-calitate")
@login_required
def qc_list():
    if not qc_can():
        abort(403)
    return render_template("qc_list.html", rows=qc_rows())


# ---------------------------------------------------------------- control zilnic (administrator)
DAILY_ROUTINE = [
    ("mail", "Am verificat comenzile primite pe email și le-am înregistrat"),
    ("noi", "Toate lucrările noi au tehnician / sunt preluate"),
    ("termene", "Am sunat clienții pentru termenele de azi și mâine"),
    ("probe", "Am confirmat probele și livrările cu clinicile"),
    ("refaceri", "Am verificat refacerile și corecturile deschise"),
]
DAILY_SECTIONS = [
    ("depasit", "Termen depășit", "Sună clientul, stabilește un termen nou și corectează-l în caz."),
    ("azi", "Termen azi", "Verifică dacă e gata; confirmă cu clinica ora de livrare."),
    ("maine", "❗ Termen mâine — de confirmat azi", "Termenul e foarte aproape: verifică etapa, confirmă cu clinica ora livrării sau, dacă nu reușim, anunță-i chiar azi."),
    ("client", "Așteaptă clientul", "Aprobare sau corecturi de la doctor — sună și grăbește răspunsul."),
    ("gata", "Gata, nelivrate", "Stabilește livrarea cu clinica."),
    ("noi", "Noi, neatinse", "Atribuie tehnician sau verifică de ce n-a preluat nimeni."),
    ("refacere", "Refaceri deschise", "Verifică cine o face și până când."),
    ("stagnat", "Fără mișcare de 2+ zile", "Nimeni n-a preluat / predat nicio etapă — află de ce."),
    ("fara", "Fără termen", "Stabilește termenul cu clinica și trece-l în caz."),
    ("restul", "În lucru, în termen", "Verifică etapa și că nimic nu e blocat, apoi bifează."),
]


def daily_can():
    return g.get("user") and g.user["role"] == "admin"


def daily_items():
    """Toate lucrările 1LAB active, de verificat zilnic — fiecare într-o singură secțiune (cea mai urgentă)."""
    today = today_local()
    t, t1 = today.isoformat(), (today + timedelta(days=1)).isoformat()
    now = now_local().replace(tzinfo=None)
    rows = q(BOARD_SQL.replace("t.name AS tech_name,", "t.name AS tech_name, d.phone AS doctor_phone,")
             + " WHERE c.division='lab' AND c.status NOT IN ('livrat','anulat') ORDER BY c.due_date, c.id")
    last = {r["case_id"]: r["t"] for r in q("""SELECT case_id, MAX(created_at) AS t FROM events
                                               WHERE case_id IN (SELECT id FROM cases WHERE division='lab'
                                                                 AND status NOT IN ('livrat','anulat')) GROUP BY case_id""")}
    out = {k: [] for k, _, _ in DAILY_SECTIONS}
    for c in rows:
        due = (c["due_date"] or "")[:10]
        la = str(last.get(c["id"]) or c["created_at"] or "")[:19]
        try:
            idle = (now - datetime.fromisoformat(la.replace("T", " "))).total_seconds() / 3600
        except ValueError:
            idle = 0
        if due and due < t:
            k = "depasit"
        elif due == t:
            k = "azi"
        elif due == t1:
            k = "maine"
        elif c["status"] in ("aprobare", "corecturi"):
            k = "client"
        elif c["status"] == "gata":
            k = "gata"
        elif c["status"] == "nou" and idle > 3:
            k = "noi"
        elif c["redo_open"]:
            k = "refacere"
        elif idle > 48:
            k = "stagnat"
        elif not due:
            k = "fara"
        else:
            k = "restul"   # toate lucrările active se verifică zilnic, nu doar cele cu probleme
        out[k].append(dict(c=c, last=la, idle_days=int(idle // 24)))
    return out


_DAILY_LEFT = {"t": 0.0, "v": 0, "day": ""}


def daily_left():
    """Câte lucrări din Controlul zilnic n-au fost încă verificate azi (pentru cifra din meniu; calculat la 5 min)."""
    if not daily_can():
        return 0
    d = today_local().isoformat()
    if _DAILY_LEFT["day"] != d or time.time() - _DAILY_LEFT["t"] > 300:
        try:
            _DAILY_LEFT.update(v=daily_counts()[3], t=time.time(), day=d)
        except Exception:  # noqa: BLE001
            get_db().rollback()
    return _DAILY_LEFT["v"]


def daily_counts():
    items = daily_items()
    day = today_local().isoformat()
    done = {r["case_id"] for r in q("SELECT case_id FROM daily_checks WHERE day=? AND case_id IS NOT NULL", (day,))}
    total = sum(len(v) for v in items.values())
    left = sum(1 for v in items.values() for r in v if r["c"]["id"] not in done)
    return items, done, total, left


@app.route("/control-zilnic", methods=["GET", "POST"])
@login_required
def daily_check():
    """Lista zilnică a administratorului: termene, clienți de sunat, lucrări blocate — bifate pe rând."""
    if not daily_can():
        abort(403)
    day = today_local().isoformat()
    if request.method == "POST":
        item, cid = request.form.get("item", ""), request.form.get("case_id", type=int)
        note = request.form.get("note", "").strip()[:300]
        cur = q("SELECT id FROM daily_checks WHERE day=? AND item=? AND COALESCE(case_id,0)=?", (day, item, cid or 0), one=True)
        if cur and request.form.get("undo"):
            ex("DELETE FROM daily_checks WHERE id=?", (cur["id"],))
        elif not cur:
            ex("INSERT INTO daily_checks (day, item, case_id, user_id, note) VALUES (?,?,?,?,?)",
               (day, item, cid, g.user["id"], note))
            if cid and note:
                log_event(cid, f"Control zilnic: {note}")
        _DAILY_LEFT["t"] = 0.0
        return redirect(url_for("daily_check") + (f"#c{cid}" if cid else "#rutina"))
    items, done, total, left = daily_counts()
    checks = {(r["item"], r["case_id"]): r for r in q("""SELECT k.*, u.name AS who FROM daily_checks k
                                                         LEFT JOIN users u ON u.id=k.user_id WHERE k.day=?""", (day,))}
    return render_template("daily_check.html", items=items, sections=DAILY_SECTIONS, routine=DAILY_ROUTINE,
                           checks=checks, done=done, total=total, left=left, day=today_local())


@app.route("/productie")
@perm_required("production")
def production():
    mine = request.args.get("mine", "")
    sql = BOARD_SQL + " WHERE c.status NOT IN ('livrat','anulat') AND c.division=?"
    args = [cur_div()]
    if mine:
        sql += " AND c.tech_id=?"
        args.append(g.user["id"])
    rows = q(sql + " ORDER BY c.urgent DESC, c.due_date IS NULL, c.due_date, c.id", args)
    cols = {k: [] for k in STAGE_KEYS if k != "livrat"}
    for r in rows:
        cols.get(r["stage"] if r["stage"] in cols else "nou").append(r)
    soon = (today_local().toordinal() + 1)
    return render_template("production.html", cols=cols, mine=mine, next_stage=next_stage,
                           soon=date.fromordinal(soon).isoformat(), from_lab=lab_cases_at_cam() if cur_div() == "cam" else [])



# ---------------------------------------------------------------- Legătura 1LAB ↔ 1LAB CAM
CAM_MATERIALS = ["Sinter CrCo", "Zirconiu", "Litiu disilicat", "Titan", "PMMA", "Printare", "Altele"]
CAM_QTY = {"elem": "pe elemente (dinți)", "buc": "1 bucată pe caz", "platf": "pe platforme (implanturi)",
           "sup": "1 dacă e arcada superioară", "inf": "1 dacă e arcada inferioară"}


def cam_mat(material, *names):
    """Fila din Șarje: materialul setat la serviciu, dacă e unul cunoscut; altfel ghicit din denumiri
    (ex. „Frezare disilicat de litiu” → Litiu disilicat, chiar dacă la serviciu scrie altceva)."""
    m = (material or "").strip()
    if m in CAM_MATERIALS and m != "Altele":
        return m
    for n in (m,) + names:
        gm = guess_material(n)
        if gm != "Altele":
            return gm
    return "Altele"


def guess_material(name):
    n = (name or "").lower()
    if any(k in n for k in ("litiu", "lithium", "disilic", "emax", "e.max", "amber", "rosetta")):
        return "Litiu disilicat"
    if "zircon" in n:
        return "Zirconiu"
    if "titan" in n or "abutment" in n:
        return "Titan"
    if "pmma" in n or "gutier" in n:
        return "PMMA"
    if "printat" in n or "model" in n or "print" in n:
        return "Printare"
    if any(k in n for k in ("sinter", "cr-co", "crco", "metal", "scheletat", "bară", "bara")):
        return "Sinter CrCo"
    return "Altele"


def _cam_find(cams, *must, nots=()):
    for w in cams:
        n = w["name"].lower()
        if all(m in n for m in must) and not any(x in n for x in nots):
            return w["id"]
    return None


def guess_cam_map(lab_name, cams):
    """Propunerea automată: ce produce CAM pentru o lucrare 1LAB (după cuvintele din denumire)."""
    n = (lab_name or "").lower()
    zr_ml = _cam_find(cams, "multilayer", "full") or _cam_find(cams, "multilayer")
    zr_st = _cam_find(cams, "carcas st", nots=("stabilizator",)) or _cam_find(cams, "zirconiu", "cap")
    capa = _cam_find(cams, "sinterizat", "prelucrat", nots=("neprelucr",))
    pmma = _cam_find(cams, "pmma", nots=("gutier",))
    bar_crco = _cam_find(cams, "bară simplă") or _cam_find(cams, "bara simpla")
    ti_bar = _cam_find(cams, "titan", "bar")
    sch_sup = _cam_find(cams, "scheletat", "superioar", "neprelucr")
    sch_inf = _cam_find(cams, "scheletat", "inferioar", "neprelucr")
    gut = _cam_find(cams, "gutier")
    model = _cam_find(cams, "model printat") or _cam_find(cams, "model")
    abut = _cam_find(cams, "abutment")
    out = []
    if "bont" in n and "zircon" in n:
        out = [(zr_st, "elem")]
    elif ("bont" in n or "abutment" in n) and "titan" in n:
        out = [(abut, "elem")]
    elif "all-on" in n and "pmma" in n:
        out = [(pmma, "elem"), (bar_crco, "buc")]
    elif "all-on" in n and ("titan" in n or "zircon" in n):
        out = [(ti_bar, "platf"), (zr_ml, "elem")]
    elif "zircon" in n and "stratific" in n:
        out = [(zr_st, "elem")]
    elif "zircon" in n:
        out = [(zr_ml, "elem")]
    elif "metalo" in n or "metal-ceram" in n:
        out = [(capa, "elem")]
    elif "pmma" in n:
        out = [(pmma, "elem")]
    elif "scheletat" in n:
        out = [(sch_sup, "sup"), (sch_inf, "inf")]
    elif "gutier" in n and "albire" not in n:
        out = [(gut, "buc")]
    elif any(k in n for k in ("wax", "mock", "ghid")):
        out = [(model, "buc")]
    return [(w, m) for w, m in out if w]


def seed_cam_link(db):
    """O singură dată: material pe serviciile CAM, „Abutment individual premill titan”, scoaterea lucrărilor presate
    (e.max) de la 1LAB și corespondențele propuse 1LAB → CAM (se pot corecta în pagina „Corespondențe”)."""
    if db.execute("SELECT 1 FROM app_meta WHERE k='cam_link_seed'").fetchone():
        return False
    for w in db.execute("SELECT id, name FROM work_types WHERE division='cam' AND material=''").fetchall():
        db.execute("UPDATE work_types SET material=? WHERE id=?", (guess_material(w["name"]), w["id"]))
    if not db.execute("SELECT 1 FROM work_types WHERE division='cam' AND deleted=0 AND lower(name) LIKE '%abutment%'").fetchone():
        pos = (db.execute("SELECT MAX(pos) AS m FROM work_types WHERE division='cam'").fetchone()["m"] or 0) + 1
        wid = db.execute("""INSERT INTO work_types (name, unit, price, currency, category, division, material, pos)
                            VALUES ('Abutment individual premill titan', 'element', 0, 'EUR', 'Colaborare laboratoare', 'cam', 'Titan', ?)""",
                         (pos,)).lastrowid
        db.execute("INSERT INTO work_steps (work_type_id, name, pos, unit, currency) VALUES (?, 'Frezare abutment titan', 0, 'caz', 'EUR')", (wid,))
    # lucrările presate (e.max) nu se fac: dispar din lista 1LAB (cele folosite rămân în istoricul cazurilor)
    for w in db.execute("""SELECT id FROM work_types WHERE division='lab' AND deleted=0
                           AND (lower(name) LIKE '%e.max%' OR lower(name) LIKE '%emax%')""").fetchall():
        if db.execute("SELECT 1 FROM cases WHERE work_type_id=? UNION SELECT 1 FROM case_items WHERE work_type_id=?",
                      (w["id"], w["id"])).fetchone():
            db.execute("UPDATE work_types SET deleted=1, active=0 WHERE id=?", (w["id"],))
        else:
            db.execute("DELETE FROM work_steps WHERE work_type_id=?", (w["id"],))
            db.execute("DELETE FROM work_types WHERE id=?", (w["id"],))
    cams = db.execute("SELECT id, name FROM work_types WHERE division='cam' AND deleted=0 ORDER BY active DESC, pos, id").fetchall()
    for w in db.execute("SELECT id, name FROM work_types WHERE division='lab' AND deleted=0").fetchall():
        if db.execute("SELECT 1 FROM cam_map WHERE lab_wt_id=?", (w["id"],)).fetchone():
            continue
        for i, (cid, mode) in enumerate(guess_cam_map(w["name"], cams)):
            db.execute("INSERT INTO cam_map (lab_wt_id, cam_wt_id, qty, pos) VALUES (?,?,?,?)", (w["id"], cid, mode, i))
    db.execute("INSERT INTO app_meta (k, v) VALUES ('cam_link_seed', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))
    return True


def cam_step_ids():
    """Etapele 1LAB pe care le face 1LAB CAM (departamentul „Producție CAM” sau numele „Producție CAM…”)."""
    if "cam_steps" not in g:
        g.cam_steps = cfg_cached("cam_steps", lambda: {r["id"] for r in q("""SELECT s.id FROM work_steps s JOIN work_types w ON w.id=s.work_type_id
                         LEFT JOIN departments d ON d.id=s.dept_id
                         WHERE w.division='lab' AND (lower(COALESCE(d.name,'')) LIKE '%cam%'
                               OR lower(s.name) LIKE 'producție cam%' OR lower(s.name) LIKE 'productie cam%')""")})
    return g.cam_steps


def design_step_ids():
    """Etapele de design CAD (departamentul „Design CAD” sau numele „Design CAD…”): se pot face în orice ordine."""
    if "design_steps" not in g:
        g.design_steps = cfg_cached("design_steps", lambda: {r["id"] for r in q("""SELECT s.id FROM work_steps s JOIN work_types w ON w.id=s.work_type_id
                            LEFT JOIN departments d ON d.id=s.dept_id
                            WHERE w.division='lab' AND (lower(COALESCE(d.name,'')) LIKE 'design%'
                                  OR lower(s.name) LIKE 'design cad%' OR lower(s.name) LIKE 'modelare cad%')""")} - cam_step_ids())
    return g.design_steps


def lab_case_for_cam(c):
    """Cazul 1LAB e acum la o etapă făcută de 1LAB CAM, sau CAM a lucrat deja la el."""
    cams = cam_step_ids()
    if not cams:
        return False
    if any((cs["step"] and cs["step"]["id"] in cams) or cs.get("cam_open") for cs in case_current_steps(c)):
        return True
    ids = ",".join(str(int(i)) for i in cams)
    if q(f"""SELECT 1 FROM step_done WHERE case_id=? AND step_id IN ({ids})
             UNION SELECT 1 FROM step_taken WHERE case_id=? AND step_id IN ({ids})""", (c["id"], c["id"]), one=True):
        return True
    # cazul are în flux o etapă CAM (va ajunge sau a trecut pe acolo): echipa CAM îl poate deschide oricând
    return bool(q(f"""SELECT 1 FROM work_steps s WHERE s.id IN ({ids}) AND (s.work_type_id=?
                      OR s.work_type_id IN (SELECT work_type_id FROM case_items WHERE case_id=?))""",
                  (c["work_type_id"] or 0, c["id"]), one=True))


def is_design_step(st):
    n = (st["name"] or "").lower()
    if n.startswith("design cad") or n.startswith("modelare cad"):
        return True
    d = dept_names().get(st["dept_id"]) if st["dept_id"] else None
    return bool(d and d.lower().startswith("design"))


def case_has_design_files(case_id):
    if _rc_ok():
        return _case_pf(case_id)["design"]
    return bool(q("SELECT 1 FROM files WHERE case_id=? AND kind='design' LIMIT 1", (case_id,), one=True))


@app.context_processor
def inject_design_files():
    def design_files(case_id):
        return q("""SELECT f.id, f.filename, f.size, f.created_at, u.name AS uploader FROM files f
                    LEFT JOIN users u ON u.id=f.uploader_id WHERE f.case_id=? AND f.kind='design' ORDER BY f.id DESC""", (case_id,))
    return dict(design_files=design_files, fmt_qty=fmt_qty, CAM_MATERIALS=CAM_MATERIALS)


def fmt_qty(x):
    return str(int(x)) if float(x).is_integer() else f"{x:.1f}"


def cam_qty(mode, c, item):
    """Cantitatea pe care o produce CAM pentru o lucrare 1LAB, după modul din corespondență."""
    teeth = teeth_set(normalize_teeth((item["teeth"] if item else "") or c["teeth"]))
    qty = (item["quantity"] if item else c["quantity"]) or 1
    if mode == "elem":
        return float(len(teeth) or qty)
    if mode == "platf":
        try:
            n = int((json.loads(c["implant"]) if c["implant"] else {}).get("count") or 0)
        except (ValueError, TypeError):
            n = 0
        return float(n or qty)
    if mode == "sup":
        return 1.0 if any(t[0] in "12" for t in teeth) else 0.0
    if mode == "inf":
        return 1.0 if any(t[0] in "34" for t in teeth) else 0.0
    return 1.0


def cam_maps():
    if "cam_maps" not in g:
        def load():
            m = {}
            for r in q("""SELECT m.*, w.name AS cam_name, w.material, w.price, w.currency, w.unit FROM cam_map m
                          JOIN work_types w ON w.id=m.cam_wt_id ORDER BY m.lab_wt_id, m.pos, m.id"""):
                m.setdefault(r["lab_wt_id"], []).append(dict(r))
            return m
        g.cam_maps = cfg_cached("cam_maps", load)
    return g.cam_maps


def name_case(text):
    """„andrei anton” → „Andrei Anton”: prima literă din fiecare cuvânt (și după cratimă) devine majusculă;
    restul literelor rămân cum au fost scrise (McLean, DS rămân neschimbate)."""
    return re.sub(r"(^|[\s\-])(\w)", lambda m: m.group(1) + m.group(2).upper(), (text or "").strip())


MODEL_STEP_RE = re.compile(r"^\s*creare model|ghips", re.I)


def skip_model_steps(case_id, reason="scanare intraorală încărcată la înregistrare"):
    """Cazul vine cu scanare intraorală: etapa „Creare model (ghips)” e sărită automat (rămâne în listă și se poate
    face totuși cu „Preiau” / „Predau”)."""
    n = 0
    for it in q("SELECT id, work_type_id FROM case_items WHERE case_id=?", (case_id,)):
        for st in item_steps(it["work_type_id"]):
            if MODEL_STEP_RE.search(st["name"] or ""):
                ex("""INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id, skipped, skip_reason)
                      VALUES (?,?,?,?,?,NULL,1,?)""", (case_id, it["id"], st["id"], st["name"], g.user["id"], reason))
                n += 1
    if n:
        log_event(case_id, "Sărită automat: Creare model (ghips) — cazul are scanare intraorală")
    return n


def has_scan_models(case_id):
    return any(os.path.splitext(f["filename"])[1].lower() in MODEL_EXT
               for f in q("SELECT filename FROM files WHERE case_id=? AND kind='scan'", (case_id,)))


def item_steps(wt_id):
    if _rc_ok():
        return list(_steps_all()[0].get(wt_id, []))
    return q("SELECT id, name, dept_id FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (wt_id,))


def case_current_steps(c):
    """Pentru fiecare lucrare din caz: etapa la care se află acum (prima nebifată), ținând cont de lucrările „care se fac primele”."""
    if _rc_ok():
        pf = _case_pf(c["id"])
        lines = []
        for i in pf["items"]:
            w = wt_row(i["work_type_id"])
            lines.append(dict(id=i["id"], pos=i["pos"], work_type_id=i["work_type_id"], quantity=i["quantity"], teeth=i["teeth"],
                              gate=(w["gate"] or 0) if w else 0, name=w["name"] if w else None, material=w["material"] if w else None))
        if not lines:
            w = wt_row(c["work_type_id"])
            lines = [dict(id=0, pos=0, work_type_id=c["work_type_id"], quantity=c["quantity"], teeth=c["teeth"],
                          gate=(w["gate"] or 0) if w else 0, name=w["name"] if w else "", material=w["material"] if w else "")]
        done = {(r["item_id"], r["step_id"]) for r in pf["done"]}
        taken = {(r["item_id"], r["step_id"]): r["tech"] for r in pf["taken"]}
    else:
        lines = q("""SELECT i.id, i.pos, i.work_type_id, i.quantity, i.teeth, COALESCE(w.gate,0) AS gate, w.name, w.material
                     FROM case_items i LEFT JOIN work_types w ON w.id=i.work_type_id WHERE i.case_id=? ORDER BY i.pos, i.id""", (c["id"],))
        if not lines:
            w = q("SELECT name, material, COALESCE(gate,0) AS gate FROM work_types WHERE id=?", (c["work_type_id"],), one=True)
            lines = [dict(id=0, pos=0, work_type_id=c["work_type_id"], quantity=c["quantity"], teeth=c["teeth"],
                          gate=w["gate"] if w else 0, name=w["name"] if w else "", material=w["material"] if w else "")]
        done = {(r["item_id"], r["step_id"]) for r in q("SELECT item_id, step_id FROM step_done WHERE case_id=?", (c["id"],))}
        taken = {(r["item_id"], r["step_id"]): r["name"] for r in q(
            "SELECT t.item_id, t.step_id, u.name FROM step_taken t LEFT JOIN users u ON u.id=t.taken_by WHERE t.case_id=?", (c["id"],))}
    out, waiting = [], False
    for ln in lines:
        steps = item_steps(ln["work_type_id"])
        cur = next((s for s in steps if (ln["id"], s["id"]) not in done), None)
        par = cam_parallel_ids(steps, lambda x, i=ln["id"]: (i, x["id"]) in done, cur["id"]) if cur and c["division"] == "lab" else []
        out.append(dict(item=ln, step=cur, blocked=waiting and not ln["gate"], cam_open=par,
                        taker=taken.get((ln["id"], cur["id"])) if cur else None, taken=bool(cur and (ln["id"], cur["id"]) in taken)))
        if ln["gate"] and cur:
            waiting = True
    return out


def step_suffix(name):
    """„Design CAD - Transfer check” → „transfer check” (partea comună dintre etapa de design și cea CAM)."""
    import unicodedata
    n = re.split(r"\s[-–—]\s", name or "", maxsplit=1)
    t = n[1] if len(n) > 1 else ""
    return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().strip().lower()


AUTO_CAM_SKIP = "automat: etapa de design a fost sărită"


def sync_cam_skip(case_id, item_id, design_step, skipped):
    """Etapa de design sărită → etapa „Producție CAM - <același nume>” e sărită și ea (dacă nu e deja preluată).
    Dacă designul se face totuși, săritura automată de la CAM se anulează."""
    suf = step_suffix(design_step["name"])
    if not suf:
        return
    cams = cam_step_ids()
    wt = design_step["work_type_id"] if "work_type_id" in design_step.keys() else \
        q("SELECT work_type_id FROM work_steps WHERE id=?", (design_step["id"],), one=True)["work_type_id"]
    for st in item_steps(wt):
        if st["id"] not in cams or step_suffix(st["name"]) != suf:
            continue
        if skipped:
            if q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, st["id"]), one=True):
                continue
            if q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, st["id"]), one=True):
                continue
            ex("""INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id, skipped, skip_reason)
                  VALUES (?,?,?,?,?,NULL,1,?)""", (case_id, item_id, st["id"], st["name"], g.user["id"], AUTO_CAM_SKIP))
            if True:
                log_event(case_id, f"Sărită automat: {st['name']} (designul „{design_step['name']}” a fost sărit)")
        else:
            d = q("SELECT id FROM step_done WHERE case_id=? AND item_id=? AND step_id=? AND skipped=1 AND skip_reason=?",
                  (case_id, item_id, st["id"], AUTO_CAM_SKIP), one=True)
            if d:
                ex("DELETE FROM step_done WHERE id=?", (d["id"],))
                log_event(case_id, f"{st['name']} nu mai e sărită (designul se face)")


DIGITAL_MODEL_SKIP = "automat: model digital (Design CAD)"
SCAN_SKIP = "automat: scanare intraorală"


def scan_skip_ghips(case_id, new_ids):
    """Primele scanări intraorale încărcate într-un caz 1LAB → Ghipsarea (Creare model) se sare automat la toate
    lucrările, dacă n-a preluat-o nimeni. Când e nevoie și de model din ghips, se apasă „Preiau” pe etapa sărită.
    Doar la primele scanări: dacă cineva a anulat săritura, o scanare adăugată mai târziu n-o mai sare iar."""
    c = q("SELECT id, division, work_type_id FROM cases WHERE id=?", (case_id,), one=True)
    if not c or c["division"] != "lab":
        return
    if q("SELECT 1 FROM files WHERE case_id=? AND kind='scan' AND id<? LIMIT 1", (case_id, min(new_ids)), one=True):
        return
    gh = ghips_step_ids()
    items = q("SELECT id, work_type_id FROM case_items WHERE case_id=?", (case_id,)) or \
        ([dict(id=0, work_type_id=c["work_type_id"])] if c["work_type_id"] else [])
    uid = g.user["id"] if g.get("user") else None
    for it in items:
        for st in item_steps(it["work_type_id"]):
            if st["id"] not in gh:
                continue
            if q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, it["id"], st["id"]), one=True) \
                    or q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, it["id"], st["id"]), one=True):
                continue
            ex("""INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id, skipped, skip_reason)
                  VALUES (?,?,?,?,?,NULL,1,?)""", (case_id, it["id"], st["id"], st["name"], uid, SCAN_SKIP))
            log_event(case_id, f"Sărită automat: {st['name']} (s-a încărcat scanare intraorală)")


def is_digital_model_step(st):
    return "model digital" in (st["name"] or "").lower() and st["id"] in design_step_ids()


def sync_ghips_skip(case_id, item_id, design_step, on, by=None):
    """Designerul a predat „Design CAD - Model digital” → Ghipsarea (Creare model) a lucrării se sare automat,
    dacă n-a preluat-o nimeni. Când e nevoie și de model din ghips, se apasă „Preiau” pe etapa sărită.
    Dacă predarea modelului digital se anulează, săritura automată dispare."""
    if not is_digital_model_step(design_step):
        return
    wt = design_step["work_type_id"] if "work_type_id" in design_step.keys() else \
        q("SELECT work_type_id FROM work_steps WHERE id=?", (design_step["id"],), one=True)["work_type_id"]
    gh = ghips_step_ids()
    uid = by if by is not None else (g.user["id"] if g.get("user") else None)
    for st in item_steps(wt):
        if st["id"] not in gh:
            continue
        if on:
            if q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, st["id"]), one=True) \
                    or q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, st["id"]), one=True):
                continue
            ex("""INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id, skipped, skip_reason)
                  VALUES (?,?,?,?,?,NULL,1,?)""", (case_id, item_id, st["id"], st["name"], uid, DIGITAL_MODEL_SKIP))
            log_event(case_id, f"Sărită automat: {st['name']} (s-a făcut model digital)")
        else:
            d = q("SELECT id FROM step_done WHERE case_id=? AND item_id=? AND step_id=? AND skipped=1 AND skip_reason=?",
                  (case_id, item_id, st["id"], DIGITAL_MODEL_SKIP), one=True)
            if d:
                ex("DELETE FROM step_done WHERE id=?", (d["id"],))
                log_event(case_id, f"{st['name']} nu mai e sărită (modelul digital a fost debifat)")


def scan_skip_backfill():
    """O singură dată: cazurile 1LAB din ultimele 2 zile cu scanări intraorale își sar ghipsarea neîncepută."""
    if q("SELECT 1 FROM app_meta WHERE k='seed_scan_ghips'", one=True):
        return
    since = (now_local() - timedelta(days=2)).strftime("%Y-%m-%d")
    for r in q("""SELECT c.id, MIN(f.id) AS fid FROM cases c JOIN files f ON f.case_id=c.id AND f.kind='scan'
                  WHERE c.division='lab' AND c.status NOT IN ('livrat','anulat','gata') AND c.created_at>=?
                  GROUP BY c.id""", (since,)):
        try:
            scan_skip_ghips(r["id"], [r["fid"]])
        except Exception as e:  # noqa: BLE001
            app.logger.warning("scan backfill %s: %r", r["id"], e)
    ex("DELETE FROM app_meta WHERE k='seed_scan_ghips'")
    ex("INSERT INTO app_meta (k, v) VALUES ('seed_scan_ghips', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))


def fix_nou_in_lucru():
    """O singură dată: cazurile rămase „Nou” deși cineva a preluat / predat deja o etapă trec la „În producție”."""
    if q("SELECT 1 FROM app_meta WHERE k='seed_nou_fix'", one=True):
        return
    for c in q(BOARD_SQL + """ WHERE c.status='nou' AND COALESCE(c.redo_open,0)=0 AND (EXISTS (SELECT 1 FROM step_taken t WHERE t.case_id=c.id)
                                OR EXISTS (SELECT 1 FROM step_done d WHERE d.case_id=c.id AND COALESCE(d.skipped,0)=0))"""):
        ex("UPDATE cases SET status='productie', stage=?, updated_at=datetime('now') WHERE id=? AND status='nou'",
           (stage_for_status(c, "productie"), c["id"]))
    ex("DELETE FROM app_meta WHERE k='seed_nou_fix'")
    ex("INSERT INTO app_meta (k, v) VALUES ('seed_nou_fix', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))


def digital_model_backfill():
    """O singură dată: cazurile 1LAB în lucru cu modelul digital deja predat își sar ghipsarea neîncepută."""
    if q("SELECT 1 FROM app_meta WHERE k='seed_digital_ghips'", one=True):
        return
    for d in q("""SELECT d.case_id, d.item_id, d.step_id, d.done_by, s.name, s.work_type_id FROM step_done d
                  JOIN work_steps s ON s.id=d.step_id JOIN cases c ON c.id=d.case_id
                  WHERE c.division='lab' AND c.status NOT IN ('livrat','anulat','gata') AND COALESCE(d.skipped,0)=0
                    AND lower(s.name) LIKE '%model digital%'"""):
        try:
            sync_ghips_skip(d["case_id"], d["item_id"], dict(id=d["step_id"], name=d["name"], work_type_id=d["work_type_id"]),
                            True, by=d["done_by"])
        except Exception as e:  # noqa: BLE001
            app.logger.warning("digital backfill %s: %r", d["case_id"], e)
    ex("INSERT INTO app_meta (k, v) VALUES ('seed_digital_ghips', ?)", (datetime.utcnow().isoformat(timespec="seconds"),))


def arch_count(c, item):
    teeth = teeth_set(normalize_teeth((item["teeth"] if item else "") or c["teeth"]))
    n = int(any(t[0] in "12" for t in teeth)) + int(any(t[0] in "34" for t in teeth))
    return float(n or 1)


# etape CAM care produc altceva decât lucrarea din corespondență: ce apare în Șarje și în ce filă
CAM_STEP_PARTS = {"transfer check": ("Transfer check", "Sinter CrCo"), "model digital": ("Model digital", "Printare")}


def lab_cases_at_cam():
    """Cazurile 1LAB ajunse acum la etapa făcută de 1LAB CAM (același caz, fără dublură). Calculat o dată pe cerere."""
    if "lab_at_cam" not in g:
        g.lab_at_cam = _lab_cases_at_cam()
    return g.lab_at_cam


def _lab_cases_at_cam():
    cams = cam_step_ids()
    out = []
    if not cams:
        return out
    cases_ = q(BOARD_SQL + " WHERE c.status NOT IN ('livrat','anulat') AND c.division='lab' ORDER BY c.urgent DESC, c.due_date IS NULL, c.due_date, c.id")
    prefetch_case_steps([c["id"] for c in cases_])
    for c in cases_:
        done = None
        for cs in case_current_steps(c):
            if cs["blocked"] or not ((cs["step"] and cs["step"]["id"] in cams) or cs.get("cam_open")):
                continue
            # toate etapele CAM nefăcute ale lucrării intră odată (fiecare în fila materialului ei)
            if done is None and _rc_ok():
                pf = _case_pf(c["id"])
                done = {(r["item_id"], r["step_id"]) for r in pf["done"]}
                taken = {(r["item_id"], r["step_id"]): r["tech"] for r in pf["taken"]}
            elif done is None:
                done = {(r["item_id"], r["step_id"]) for r in q("SELECT item_id, step_id FROM step_done WHERE case_id=?", (c["id"],))}
                taken = {(r["item_id"], r["step_id"]): r["name"] for r in q(
                    "SELECT t.item_id, t.step_id, u.name FROM step_taken t LEFT JOIN users u ON u.id=t.taken_by WHERE t.case_id=?", (c["id"],))}
            it = cs["item"]
            only = None if (cs["step"] and cs["step"]["id"] in cams) else set(cs.get("cam_open") or [])
            for st in item_steps(it["work_type_id"]):
                if st["id"] not in cams or (it["id"], st["id"]) in done or (only is not None and st["id"] not in only):
                    continue
                special = CAM_STEP_PARTS.get(step_suffix(st["name"]))
                if special:      # ex. Transfer check: câte unul pe arcadă, la Sinter CrCo
                    parts = [dict(name=special[0], material=special[1], qty=arch_count(c, it), unit="buc")]
                else:
                    maps = cam_maps().get(it["work_type_id"], [])
                    parts = [dict(name=m["cam_name"], material=cam_mat(m["material"], m["cam_name"]),
                                  qty=cam_qty(m["qty"], c, it), unit=m["unit"]) for m in maps]
                    n_cam = sum(1 for x in item_steps(it["work_type_id"]) if x["id"] in cams)
                    want = guess_material(step_suffix(st["name"]) or st["name"])
                    if n_cam > 1 and want != "Altele":
                        # lucrarea are mai multe etape CAM (ex. bară CrCo + suprastructură PMMA + machetă printată):
                        # fiecare etapă merge doar în fila materialului ei, nu în toate
                        mine = [p for p in parts if p["material"] == want]
                        if not mine:
                            label = re.split(r"\s[-–—]\s", st["name"] or "", maxsplit=1)
                            mine = [dict(name=(label[1] if len(label) > 1 else st["name"]).strip(), material=want,
                                         qty=arch_count(c, it), unit="buc")]
                        parts = mine
                out.append(dict(c=c, item=it, step=st, taken=(it["id"], st["id"]) in taken, taker=taken.get((it["id"], st["id"])),
                                parts=[p for p in parts if p["qty"]]))
    return out


def cam_client_label(c):
    """În Șarje: tehnicianul (clientul) și laboratorul lui — la același laborator pot fi mai mulți tehnicieni."""
    who, lab = (c["doctor_name"] or "").strip(), (c["clinic"] or "").strip()
    if who and lab and who.lower() != lab.lower():
        return f"{who} · {lab}"
    return who or lab or "—"


def batch_rows():
    """Lucrările din „Șarje”: tot ce e acum la o etapă CAM — cazurile clienților CAM și cazurile 1LAB ajunse la Producție CAM."""
    rows = []
    cases_ = q(BOARD_SQL + " WHERE c.status NOT IN ('livrat','anulat') AND c.division='cam' ORDER BY c.urgent DESC, c.due_date IS NULL, c.due_date, c.id")
    prefetch_case_steps([c["id"] for c in cases_])
    for c in cases_:
        for cs in case_current_steps(c):
            it, st = cs["item"], cs["step"]
            if not st or cs["blocked"] or it["gate"]:
                continue
            n_steps = len(item_steps(it["work_type_id"]))
            rows.append(dict(key=f"{c['id']}:{it['id']}:{st['id']}", c=c, lab=False, client=cam_client_label(c),
                             taken=cs["taken"], taker=cs["taker"],
                             work=(it["name"] or "Lucrare") + (f" · {st['name']}" if n_steps > 1 else ""),
                             qty=f"{it['quantity'] or 1}", materials=[cam_mat(it["material"], it["name"], st["name"])]))
    for r in lab_cases_at_cam():
        mats = []
        for p in r["parts"]:
            if p["material"] not in mats:
                mats.append(p["material"])
        rows.append(dict(key=f"{r['c']['id']}:{r['item']['id']}:{r['step']['id']}", c=r["c"], lab=True, client="1LAB",
                         taken=r["taken"], taker=r["taker"],
                         sub=r["c"]["clinic"] or r["c"]["doctor_name"] or "", work=r["item"]["name"] or "Lucrare",
                         qty=" + ".join(f"{fmt_qty(p['qty'])} {p['unit'] or ''}".strip() for p in r["parts"]) or "—",
                         parts=" + ".join(p["name"] for p in r["parts"]), materials=mats or ["Altele"]))
    defects = {f"{d['case_id']}:{d['item_id']}:{d['step_id']}": d for d in q("SELECT * FROM cam_defects WHERE resolved=0 ORDER BY id")}
    # Ora la care lucrarea a ajuns la etapa CAM: ultima etapă predată la ea, altfel înregistrarea cazului
    ids = sorted({r["c"]["id"] for r in rows})
    last = {}
    if ids:
        for d in q(f"SELECT case_id, item_id, MAX(done_at) AS t FROM step_done WHERE case_id IN ({','.join('?' * len(ids))}) GROUP BY case_id, item_id", ids):
            last[(d["case_id"], d["item_id"])] = d["t"]
    today_s = today_local().isoformat()
    for r in rows:
        r["defect"] = defects.get(r["key"])
        cid, item = (int(x) for x in r["key"].split(":")[:2])
        r["arrived"] = _local_str(last.get((cid, item)) or r["c"]["created_at"])
        r["arrived_label"] = arrived_label(r["arrived"], today_s)
    # Reprint: fișiere trimise din nou la printare din lista de fișiere a cazului (fără refacerea etapei)
    for p in q("""SELECT p.*, u.name AS req_name FROM print_redo p LEFT JOIN users u ON u.id=p.requested_by
                  WHERE p.status='open' ORDER BY p.id"""):
        c = q(BOARD_SQL + " WHERE c.id=?", (p["case_id"],), one=True)
        if not c:
            continue
        lab = c["division"] == "lab"
        arr = _local_str(p["created_at"])
        rows.append(dict(key=f"r:{p['id']}", c=c, lab=lab, client="1LAB" if lab else cam_client_label(c),
                         sub=(c["clinic"] or c["doctor_name"] or "") if lab else "", taken=False, taker=None,
                         work=f"↻ Reprint · {p['filename']}", qty="1", materials=["Printare"], defect=None,
                         reprint=dict(p), arrived=arr, arrived_label=arrived_label(arr, today_s)))
    return rows


def key_case(k):
    """Id-ul cazului dintr-o cheie de șarjă („caz:element:etapă[:g]” sau „r:<reprint>”)."""
    if k.startswith("r:"):
        r = q("SELECT case_id FROM print_redo WHERE id=?", (int(k[2:]) if k[2:].isdigit() else 0,), one=True)
        return r["case_id"] if r else None
    return int(k.split(":")[0]) if k.split(":")[0].isdigit() else None


def cam_production(start, end):
    """Producția 1LAB CAM într-o perioadă [start, end): pe fiecare serviciu CAM — cât pentru clienții CAM (și cât s-a facturat),
    cât pentru 1LAB (cu valoarea internă la prețurile CAM) și câte piese au fost trimise la refacere."""
    svc = {w["id"]: dict(w, cam_qty=0.0, billed={}, lab_qty=0.0, internal=0.0, defects=0)
           for w in q("SELECT id, name, unit, price, currency, material, pos, category FROM work_types WHERE division='cam'")}
    for w in svc.values():
        w["material"] = cam_mat(w["material"], w["name"])
    last = {}
    for s_ in q("SELECT id, work_type_id FROM work_steps WHERE active=1 ORDER BY work_type_id, pos, id"):
        last[s_["work_type_id"]] = s_["id"]
    for d in q("""SELECT d.case_id, d.item_id, d.step_id, c.work_type_id AS c_wt, c.quantity AS c_qty, c.price_total, c.currency AS c_cur,
                         i.work_type_id AS i_wt, i.quantity AS i_qty, i.price AS i_price, i.currency AS i_cur
                  FROM step_done d JOIN cases c ON c.id=d.case_id LEFT JOIN case_items i ON i.id=d.item_id
                  WHERE c.division='cam' AND COALESCE(d.skipped,0)=0 AND d.done_at>=? AND d.done_at<?""", (start, end)):
        wt = d["i_wt"] or d["c_wt"]
        if wt not in svc or last.get(wt) != d["step_id"]:
            continue
        w = svc[wt]
        w["cam_qty"] += float((d["i_qty"] if d["i_wt"] else d["c_qty"]) or 1)
        cur = (d["i_cur"] if d["i_wt"] else d["c_cur"]) or w["currency"]
        w["billed"][cur] = w["billed"].get(cur, 0) + float((d["i_price"] if d["i_wt"] else d["price_total"]) or 0)
    cams = cam_step_ids()
    maps = cam_maps()
    if cams:
        for d in q("""SELECT d.case_id, d.item_id, d.step_id FROM step_done d JOIN cases c ON c.id=d.case_id
                      WHERE c.division='lab' AND COALESCE(d.skipped,0)=0 AND d.done_at>=? AND d.done_at<?""", (start, end)):
            if d["step_id"] not in cams:
                continue
            c = q("SELECT * FROM cases WHERE id=?", (d["case_id"],), one=True)
            it = q("SELECT * FROM case_items WHERE id=?", (d["item_id"],), one=True) if d["item_id"] else None
            for m in maps.get(it["work_type_id"] if it else c["work_type_id"], []):
                qn = cam_qty(m["qty"], c, it)
                if qn and m["cam_wt_id"] in svc:
                    svc[m["cam_wt_id"]]["lab_qty"] += qn
                    svc[m["cam_wt_id"]]["internal"] += qn * float(svc[m["cam_wt_id"]]["price"] or 0)
    for d in q("""SELECT f.case_id, f.item_id, c.division, c.work_type_id AS c_wt, i.work_type_id AS i_wt FROM cam_defects f
                  JOIN cases c ON c.id=f.case_id LEFT JOIN case_items i ON i.id=f.item_id WHERE f.created_at>=? AND f.created_at<?""", (start, end)):
        wt = d["i_wt"] or d["c_wt"]
        targets = [wt] if d["division"] == "cam" else [m["cam_wt_id"] for m in maps.get(wt, [])]
        for t in targets:
            if t in svc:
                svc[t]["defects"] += 1
    return svc


# ---------- Utilaje cu ture fixe (Sinter etc.) ----------
SHIFT_GRACE = 120
WEEKDAYS_RO = ["Luni", "Marți", "Miercuri", "Joi", "Vineri", "Sâmbătă", "Duminică"]


def machine_for(mat):
    return q("SELECT * FROM machines WHERE active=1 AND material=? AND COALESCE(pool,'')='' ORDER BY id LIMIT 1", (mat,), one=True)


def machine_slots(m, start, days=9):
    """Orele turelor (ora Moldovei) începând din ziua `start`, pe `days` zile."""
    sched = json.loads(m["schedule"] or "{}")
    out = []
    for k in range(days):
        d = start + timedelta(days=k)
        for hm in sched.get(str(d.weekday()), []):
            try:
                h, mi = (int(x) for x in hm.split(":"))
            except ValueError:
                continue
            out.append(datetime(d.year, d.month, d.day, h, mi))
    return sorted(out)


def shift_slot_str(dt):
    return dt.strftime("%Y-%m-%d %H:%M")


def shift_label(slot_at, now=None):
    now = now or now_local()
    d = datetime.strptime(slot_at, "%Y-%m-%d %H:%M")
    if d.date() == now.date():
        day = ""
    elif d.date() == now.date() - timedelta(days=1):
        day = "ieri "
    elif d.date() == now.date() + timedelta(days=1):
        day = "mâine "
    else:
        day = WEEKDAYS_RO[d.weekday()].lower() + " "
    return f"{day}{d:%H:%M}"


def current_shift(m, now=None):
    """Tura de pus: cea mai recentă oră trecută și încă nepusă (tura întârzie, nu se sare), altfel următoarea oră.
    Turele urgente (extra) nu consumă orele din program: după ele tura programată se face oricum."""
    now = now or now_local()
    slots = machine_slots(m, now.date() - timedelta(days=3), 11)
    regular = [r["slot_at"] for r in q("SELECT slot_at FROM machine_shifts WHERE machine_id=? AND COALESCE(extra,0)=0", (m["id"],))]
    if regular:
        last_loaded = max(regular)
    else:   # prima folosire: nu arătăm ca întârziate turele de dinainte
        last_loaded = shift_slot_str(now - timedelta(minutes=SHIFT_GRACE))
    past = [s for s in slots if s <= now and shift_slot_str(s) > last_loaded]
    if past:
        s = past[-1]
        cur = dict(slot=shift_slot_str(s), due=True, mins=int((now - s).total_seconds() // 60))
    else:
        nxt = next((s for s in slots if s > now and shift_slot_str(s) > last_loaded), None)
        if not nxt:
            return None
        cur = dict(slot=shift_slot_str(nxt), due=False, mins=-int(-(nxt - now).total_seconds() // 60))
    hold = json.loads(meta_get(f"hold_{m['id']}", "") or "{}")
    if hold.get("slot") == cur["slot"]:
        cur["hold"] = hold
    return cur


def group_by_client(rows):
    """Lucrările aceluiași client una lângă alta; clientul cu lucrarea cea mai veche primul (urgentele înainte)."""
    groups = {}
    for r in rows:
        groups.setdefault(r["client"], []).append(r)
    out = [dict(client=k, rows=v, lab=v[0]["lab"]) for k, v in groups.items()]
    out.sort(key=lambda gr: (not any(r["c"]["urgent"] for r in gr["rows"]), min(r.get("arrived") or "" for r in gr["rows"])))
    return out


def run_label(loaded_at):
    try:
        mins = int((datetime.utcnow() - datetime.fromisoformat(loaded_at)).total_seconds() // 60)
    except (TypeError, ValueError):
        return ""
    return f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{max(mins, 0)} min"


SHIFT_LIVE = ('in', 'cool', 'oven', 'out')   # în sinter · scoase din sinter · în cuptor · de eliberat


def utc_plus(minutes):
    return (datetime.utcnow() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def timer_info(end):
    """Cronometru: ora locală de final, minute rămase (negativ = a terminat de atâtea minute)."""
    if not end:
        return None
    try:
        e = datetime.fromisoformat(end)
    except ValueError:
        return None
    left = -int(-(e - datetime.utcnow()).total_seconds() // 60)
    return dict(end=end, at=to_local(e).strftime("%H:%M"), left=left, done=left <= 0,
                ms=int(e.replace(tzinfo=timezone.utc).timestamp() * 1000))


def machine_board(m, rows):
    """Împarte lucrările utilajului: tura următoare · în sinter · scoase din sinter · în cuptor · de eliberat."""
    shifts = q("""SELECT s.*, u.name AS loaded_name, u2.name AS out_name, u3.name AS oven_name, u4.name AS oven_out_name
                  FROM machine_shifts s LEFT JOIN users u ON u.id=s.loaded_by LEFT JOIN users u2 ON u2.id=s.out_by
                  LEFT JOIN users u3 ON u3.id=s.oven_by LEFT JOIN users u4 ON u4.id=s.oven_out_by
                  WHERE s.machine_id=? AND s.status IN ('in','cool','oven','out') ORDER BY s.slot_at""", (m["id"],))
    live = {r["key"]: r for r in rows}
    placed = set()
    by = {k: [] for k in SHIFT_LIVE}
    for sh in shifts:
        keys = [k for k in json.loads(sh["keys"] or "[]") if k in live]
        if sh["status"] != "in" and not keys:
            ex("UPDATE machine_shifts SET status='done' WHERE id=?", (sh["id"],))   # toate eliberate
            continue
        placed.update(keys)
        trs = sorted((live[k] for k in keys), key=lambda r: r.get("arrived") or "")
        by[sh["status"]].append(dict(sh=sh, rows=trs, groups=group_by_client(trs), label=shift_label(sh["slot_at"]),
                                     put=to_local(datetime.fromisoformat(sh["loaded_at"])).strftime("%H:%M") if sh["loaded_at"] else "",
                                     run=run_label(sh["loaded_at"]), sinter=timer_info(sh["sinter_end"]), oven=timer_info(sh["oven_end"]),
                                     marks=shift_marks(sh)))
    left_from = {}
    for sh in q("SELECT slot_at, left_keys FROM machine_shifts WHERE machine_id=? ORDER BY slot_at", (m["id"],)):
        for k in json.loads(sh["left_keys"] or "[]"):
            left_from[k] = shift_label(sh["slot_at"])
    pending = [dict(r, postponed=left_from.get(r["key"])) for r in rows if r["key"] not in placed]
    pending.sort(key=lambda r: (not r["c"]["urgent"], r.get("arrived") or ""))
    return dict(machine=m, cur=current_shift(m), pending=pending, groups=group_by_client(pending), ins=by["in"], cools=by["cool"],
                ovens=by["oven"], outs=by["out"], busy=by["in"][0] if by["in"] else None)


def shift_marks(sh):
    """Sub fiecare pas din bara turei: ora (Moldova) și cine a apăsat."""
    def hm(t):
        try:
            return to_local(datetime.fromisoformat(t)).strftime("%H:%M") if t else ""
        except ValueError:
            return ""
    def who(n):
        return (n or "").split(" ")[0]
    sinter = timer_info(sh["sinter_end"])
    oven = timer_info(sh["oven_end"])
    return {
        1: (hm(sh["loaded_at"]), who(sh["loaded_name"])),
        2: (("până la " + sinter["at"]) if sinter and sh["status"] == "in" else (f"{hm(sh['loaded_at'])}–{hm(sh['out_at'])}" if sh["out_at"] else ""), ""),
        3: (hm(sh["out_at"]), who(sh["out_name"])),
        4: ((hm(sh["oven_start"]) + ("–" + hm(sh["oven_out_at"]) if sh["oven_out_at"] else (" · până la " + oven["at"] if oven else ""))) if sh["oven_start"] else "",
            who(sh["oven_name"]) + (" / scos: " + who(sh["oven_out_name"]) if sh["oven_out_name"] and sh["oven_out_name"] != sh["oven_name"] else "")),
        5: ("", ""),
    }


def machine_alarms():
    """Pentru ecranul TV CAM: sinter/cuptor terminat (alarmă roșie) și cronometrele care rulează."""
    alarms, timers = [], []
    for sh in q("""SELECT s.*, m.name AS mname, COALESCE(m.pool,'') AS mpool FROM machine_shifts s JOIN machines m ON m.id=s.machine_id
                   WHERE s.status IN ('in','oven') ORDER BY s.slot_at"""):
        t = timer_info(sh["sinter_end"] if sh["status"] == "in" else sh["oven_end"])
        if not t:
            continue
        tura = ("tura urgentă " if sh["extra"] else "tura ") + sh["slot_at"][11:]
        n = len(json.loads(sh["keys"] or "[]"))
        what = sh["mname"] if sh["status"] == "in" else "Cuptorul"
        printer = bool(sh["mpool"])
        if printer:
            tura = "print pornit la " + sh["slot_at"][11:]
        item = dict(id=f"{sh['id']}-{sh['status']}", what=what, tura=tura, n=n, at=t["at"], left=t["left"], ms=t["ms"],
                    todo=("Printul s-a terminat: scoateți platforma, verificați ce s-a printat și eliberați." if printer else
                          "Scoateți lucrările din sinter și puneți-le în cuptor." if sh["status"] == "in" else "Scoateți lucrările din cuptor."))
        (alarms if t["done"] else timers).append(item)
    return alarms, timers


def drop_from_shifts(key):
    """Piesa trimisă la refacere iese din tura ei și intră din nou la „tura următoare”."""
    for sh in q("SELECT id, keys FROM machine_shifts WHERE status IN ('in','cool','oven','out')"):
        keys = json.loads(sh["keys"] or "[]")
        if key in keys:
            keys.remove(key)
            dropped = json.loads((q("SELECT dropped_keys FROM machine_shifts WHERE id=?", (sh["id"],), one=True) or {"dropped_keys": "[]"})["dropped_keys"] or "[]")
            dropped.append(key)
            ex("UPDATE machine_shifts SET keys=?, dropped_keys=? WHERE id=?", (json.dumps(keys), json.dumps(dropped), sh["id"]))


@app.route("/cam/sarje/arhiva")
@perm_required("production")
def cam_batches_archive():
    """Turele închise (toate piesele eliberate): bara cu pașii (oră · cine), lucrările pe clienți, eliberarea și refacerile."""
    if cur_div() != "cam":
        session["div"] = "cam"
    days = request.args.get("zile", 14, type=int) or 14
    mid = request.args.get("m", type=int)
    code = request.args.get("q", "").strip().upper()
    since = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    sql = """SELECT s.*, m.name AS mname, u.name AS loaded_name, u2.name AS out_name, u3.name AS oven_name, u4.name AS oven_out_name
             FROM machine_shifts s JOIN machines m ON m.id=s.machine_id LEFT JOIN users u ON u.id=s.loaded_by
             LEFT JOIN users u2 ON u2.id=s.out_by LEFT JOIN users u3 ON u3.id=s.oven_by LEFT JOIN users u4 ON u4.id=s.oven_out_by
             WHERE s.status='done' AND s.slot_at >= ?"""
    args = [since]
    if mid:
        sql += " AND s.machine_id=?"
        args.append(mid)
    shifts = q(sql + " ORDER BY s.slot_at DESC, s.id DESC LIMIT 200", args)
    keys = set()
    for sh in shifts:
        keys.update(json.loads(sh["keys"] or "[]") + json.loads(sh["dropped_keys"] or "[]"))
    cids = sorted({int(k.split(":")[0]) for k in keys if k.split(":")[0].isdigit()})
    cases = {}
    if cids:
        ph = ",".join(str(i) for i in cids)
        for c in q(f"""SELECT c.*, d.name AS doctor_name, d.clinic AS clinic FROM cases c JOIN users d ON d.id=c.doctor_id
                       WHERE c.id IN ({ph})"""):
            cases[c["id"]] = c
        rel = {f"{d['case_id']}:{d['item_id']}:{d['step_id']}": d for d in q(
            f"""SELECT sd.*, u.name AS who FROM step_done sd LEFT JOIN users u ON u.id=sd.done_by WHERE sd.case_id IN ({ph})""")}
        defs = {}
        for d in q(f"""SELECT f.*, u.name AS who FROM cam_defects f LEFT JOIN users u ON u.id=f.by_id
                       WHERE f.case_id IN ({ph}) ORDER BY f.id"""):
            defs.setdefault(f"{d['case_id']}:{d['item_id']}:{d['step_id']}", []).append(d)
        stn = {r["id"]: r["name"] for r in q(f"""SELECT id, name FROM work_steps WHERE id IN
                   ({",".join(str(int(k.split(":")[2])) for k in keys if k.count(":") == 2 and k.split(":")[2].isdigit()) or "0"})""")}
    else:
        rel, defs, stn = {}, {}, {}
    out = []
    for sh in shifts:
        rows = []
        for k, dropped in [(k, False) for k in json.loads(sh["keys"] or "[]")] + [(k, True) for k in json.loads(sh["dropped_keys"] or "[]")]:
            parts = k.split(":")
            if len(parts) != 3 or not parts[0].isdigit():
                continue
            c = cases.get(int(parts[0]))
            if not c:
                continue
            if code and code not in (c["code"] or "").upper() and code.lower() not in (c["patient_code"] or "").lower():
                continue
            d = rel.get(k)
            rows.append(dict(c=c, key=k, step=stn.get(int(parts[2]), ""), dropped=dropped,
                             client=cam_client_label(c) if c["division"] == "cam" else f"1LAB · {c['clinic'] or c['doctor_name']}",
                             released=fmt_dt(str(d["done_at"])) if d and d["done_at"] else "", released_by=d["who"] if d else "",
                             defects=defs.get(k, [])))
        if code and not rows:
            continue
        groups = {}
        for r in rows:
            groups.setdefault(r["client"], []).append(r)
        last = max((r["released"] for r in rows if r["released"]), default="")
        out.append(dict(sh=sh, rows=rows, groups=[dict(client=k, rows=v) for k, v in groups.items()],
                        marks=shift_marks(sh), when=datetime.strptime(sh["slot_at"][:16], "%Y-%m-%d %H:%M").strftime("%d.%m.%Y") if sh["slot_at"] else "",
                        slot=sh["slot_at"][11:] if sh["slot_at"] else "", last=last,
                        n_fix=sum(1 for r in rows if r["dropped"] or r["defects"])))
    machines = q("SELECT id, name FROM machines ORDER BY id")
    return render_template("cam_batches_archive.html", shifts=out, machines=machines, mid=mid, days=days, code=code)


# ---------- Ocuparea platformei (disc Ø150 mm, 5% rezervă la margine, 2 mm între piese) ----------
import platform_pack
PLATFORM = dict(diameter=150.0, margin=0.05, gap=2.0)
PLAT_COLORS = [(230, 57, 70), (29, 130, 230), (46, 170, 80), (245, 160, 0), (140, 70, 200), (0, 175, 185), (235, 90, 170),
               (120, 85, 50), (150, 200, 20), (30, 50, 140), (255, 110, 40), (90, 90, 90), (0, 120, 90), (200, 30, 120), (110, 170, 255), (185, 150, 0)]
_plat_cache = {}


PLAT_SKIP = re.compile(r"model|antag|gingiv|gum|scan|upperjaw|lowerjaw|maxilla|mandibul", re.I)


# ---------- Fișierele de producție împărțite pe destinații CAM (Sinter CrCo, Zirconiu, Titan, PMMA, Printare…) ----------
import file_dest
FILE_GROUPS = file_dest.DESTS + [file_dest.UNSORTED, file_dest.REF]
FILE_GROUP_LABEL = {"Sinter CrCo": "SINTER CrCo", "Zirconiu": "ZIRCONIU", "Litiu disilicat": "LITIU DISILICAT · e.max, Amber, Rosetta", "Titan": "TITAN", "PMMA": "PMMA",
                    "Printare": "PRINTARE", "Altele": "ALTELE", file_dest.UNSORTED: "Nesortat · trage-l unde trebuie",
                    file_dest.REF: "Nu se produc (proiect, referință)"}


def file_rules():
    row = q("SELECT v FROM app_meta WHERE k='file_rules'", one=True)
    try:
        return [tuple(x) for x in json.loads(row["v"])] if row else list(file_dest.DEFAULT_RULES)
    except (ValueError, TypeError):
        return list(file_dest.DEFAULT_RULES)


def is_prod_file(c, f):
    """Fișierele care se produc la CAM: la 1LAB cele de design, la clienții CAM toate modelele 3D și arhivele."""
    n = (f["filename"] or "").lower()
    if n.endswith(".constructioninfo"):
        return f["kind"] == "design" or c["division"] == "cam"
    if not n.endswith(file_dest.PROD_EXT):
        return False
    return f["kind"] == "design" if c["division"] == "lab" else f["kind"] in ("design", "scan", "stl", "other", "cbct", "document")


def case_cam_parts(c):
    """Materialele CAM ale cazului (fără printare), dinții fiecăruia și dacă are printare."""
    parts, teeth = set(), {}
    has_print = False
    items = case_items(c["id"]) or ([dict(work_type_id=c["work_type_id"], teeth=c["teeth"])] if c["work_type_id"] else [])
    for it in items:
        t = teeth_set(normalize_teeth(it["teeth"] or c["teeth"] or ""))
        mats = []
        if c["division"] == "cam":
            w = q("SELECT name, material FROM work_types WHERE id=?", (it["work_type_id"],), one=True)
            if w:
                mats.append(cam_mat(w["material"], w["name"]))
        else:
            mats += [cam_mat(m["material"], m["cam_name"]) for m in cam_maps().get(it["work_type_id"], [])]
            des = design_step_ids()
            cams = cam_step_ids()
            for st in item_steps(it["work_type_id"]):
                sp = CAM_STEP_PARTS.get(step_suffix(st["name"]))
                if sp:
                    mats.append(sp[1])
                elif st["id"] in cams or st["id"] in des:
                    # „Design CAD - Carcas oxid de zirconiu”, „Producție CAM - Amber/Rosetta” → materialul etapei
                    gm = guess_material(step_suffix(st["name"]) or st["name"])
                    if gm != "Altele":
                        mats.append(gm)
        for m in mats:
            if m == "Printare":
                has_print = True
                continue
            parts.add(m)
            teeth.setdefault(m, set()).update(str(x) for x in t)
    return parts, teeth, has_print


CI_VER = 3   # se mărește când se schimbă felul în care citim constructionInfo


def case_construction_info(c, files):
    """Materialele pe dinți din toate fișierele .constructionInfo ale cazului (citite o dată, apoi ținute în ci_json)."""
    out = {"teeth": {}, "files": {}}
    for f in files:
        if not (f["filename"] or "").lower().endswith(".constructioninfo"):
            continue
        info = None
        if f["ci_json"]:
            try:
                info = json.loads(f["ci_json"])
            except ValueError:
                info = None
            if info is not None and info.get("v") != CI_VER:
                info = None      # citit cu o versiune mai veche a cititorului: se citește din nou
        if info is None:
            path = os.path.join(upload_dir(c["id"]), f["stored_name"])
            try:
                if storage.ensure_local_file(c["id"], f["stored_name"], path) and os.path.getsize(path) < 20 * 1048576:
                    with open(path, "rb") as fh:
                        info = file_dest.parse_construction_info(fh.read())
            except Exception as e:
                app.logger.warning("constructionInfo %s: %r", f["id"], e)
            info = info or {"teeth": {}, "files": {}}
            info["v"] = CI_VER
            ex("UPDATE files SET ci_json=? WHERE id=?", (json.dumps(info, ensure_ascii=False), f["id"]))
        for k in ("teeth", "files"):
            for a, b in info.get(k, {}).items():
                out[k].setdefault(a, b)
    return out


def _ts(v):
    return str(v or "").replace("T", " ")[:19]


def design_step_windows(c):
    """Intervalele în care un tehnician a avut preluată o etapă de design (preluat → predat) și materialul ei la CAM.
    Fișierele încărcate în acel interval de același om țin de acea etapă."""
    cams = cam_step_ids()
    done = {(r["item_id"], r["step_id"]): r for r in q("SELECT item_id, step_id, done_at, skipped FROM step_done WHERE case_id=?", (c["id"],))}
    out = []
    for t in q("""SELECT t.item_id, t.step_id, t.taken_by, t.taken_at, s.name FROM step_taken t
                  JOIN work_steps s ON s.id=t.step_id WHERE t.case_id=?""", (c["id"],)):
        if t["step_id"] in cams:
            continue
        d = done.get((t["item_id"], t["step_id"]))
        if d and d["skipped"]:
            continue
        suf = step_suffix(t["name"])
        sp = CAM_STEP_PARTS.get(suf)
        mat = sp[1] if sp else guess_material(suf or t["name"])
        if not mat or mat == "Altele":
            continue
        end = _ts(d["done_at"]) if d else "9999"
        out.append(dict(uid=t["taken_by"], start=_ts(t["taken_at"]), end=end, dest=mat,
                        label=re.split(r"\s[-–—]\s", t["name"], maxsplit=1)[-1]))
    return out


def case_rounds(c):
    """Momentele după care designul se reface: „Adaugă informații” (probă, scanare nouă, ajustări…) și refacerile trimise înapoi."""
    labels = CASE_UPDATES
    like = " OR ".join("body LIKE ?" for _ in labels)
    out = [(r["created_at"], next((lb for lb in labels if (r["body"] or "").startswith(lb)), "actualizare"))
           for r in q(f"SELECT body, created_at FROM comments WHERE case_id=? AND ({like})", (c["id"], *[x + "%" for x in labels]))]
    out += [(r["created_at"], "refacere " + (r["step_name"] or "")) for r in q("SELECT step_name, created_at FROM step_redo WHERE case_id=?", (c["id"],))]
    return sorted(out)


def file_rounds(c, files=None):
    """Fișierele de design pe „runde”: după o probă / ajustare se încarcă fișiere noi. Un fișier e VECHI dacă în aceeași
    destinație (Printare, Sinter…) există unul încărcat după o probă ulterioară; cele din ultima rundă sunt NOI.
    Întoarce {file_id: dict(state='old'|'new', label, at)} doar pentru fișierele afectate."""
    key = ("_rounds", c["id"])
    cache = g.setdefault("_rounds", {}) if has_request_context() else {}
    if key in cache:
        return cache[key]
    res = {}
    rounds = case_rounds(c)
    if rounds:
        files = files if files is not None else q("SELECT * FROM files WHERE case_id=? ORDER BY id", (c["id"],))
        des = [f for f in files if f["kind"] == "design"]
        if des:
            dm = sort_case_files(c, files)

            def rnd(f):
                return sum(1 for t, _ in rounds if (f["created_at"] or "") > (t or ""))
            by = {}
            for f in des:
                by.setdefault(dm.get(f["id"], (file_dest.UNSORTED,))[0], []).append(f)
            for dest, fs in by.items():
                if dest == file_dest.REF:
                    continue
                top = max(rnd(f) for f in fs)
                if top == 0 or all(rnd(f) == top for f in fs):
                    continue        # nimic nou după probă în această destinație, sau totul e din aceeași rundă
                t, lb = rounds[top - 1]
                new = [f for f in fs if rnd(f) == top]
                old = [f for f in fs if rnd(f) < top]
                nk = {file_key(f["filename"]) for f in new}
                # dacă numele se potrivesc (aceiași dinți / același tip), se înlocuiesc doar acelea; altfel toată destinația
                matched = [f for f in old if file_key(f["filename"]) in nk]
                gone = matched if matched else old
                for f in new:
                    res[f["id"]] = dict(state="new", label=lb, at=t, n=top + 1)
                for f in gone:
                    res[f["id"]] = dict(state="old", label=lb, at=t, n=rnd(f) + 1)
    cache[key] = res
    return res


def file_key(name):
    """Numele fișierului fără data / numărul exportului exocad și fără versiune: „36-45-46-modelbase”."""
    stem = os.path.splitext((name or "").lower())[0]
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}[_-]\d+[_-]\d+[_-]?", "", stem)
    stem = re.sub(r"(^|[_\- ])(v\d+|nou|new|final|after|dupa|proba\d*|\d{5,})(?=$|[_\- ])", " ", stem)
    return re.sub(r"[^a-z0-9]+", "-", stem).strip("-")


def drop_old_files(c, files):
    """Fără fișierele de design înlocuite după probă (ca să nu se pună la print / sinter și cele vechi)."""
    fr = file_rounds(c)
    return [f for f in files if fr.get(f["id"], {}).get("state") != "old"]


def sort_case_files(c, files=None):
    """Pune fiecare fișier de producție la destinația lui (fără cele mutate cu mâna). Întoarce {file_id: (dest, motiv)}."""
    files = files if files is not None else q("SELECT * FROM files WHERE case_id=? ORDER BY id", (c["id"],))
    prod = [f for f in files if is_prod_file(c, f)]
    if not prod:
        return {}
    ci = case_construction_info(c, prod)
    parts, pteeth, has_print = case_cam_parts(c)
    rules, out = file_rules(), {}
    wins = design_step_windows(c) if c["division"] == "lab" else []
    for f in prod:
        if f["dest_manual"] and f["dest"]:
            out[f["id"]] = (f["dest"], "mutat manual")
            continue
        if (f["filename"] or "").lower().endswith(".constructioninfo"):
            d, why = file_dest.REF, "proiect exocad"
        else:
            d, why = file_dest.classify(f["filename"], f["kind"], rules=rules, ci=ci, parts=parts, part_teeth=pteeth,
                                        has_print=has_print)
            if why not in ("constructionInfo", "model") and wins:
                # încărcat de designer cât avea preluată o etapă anume → merge la materialul acelei etape
                ts = _ts(f["created_at"])
                hit = [w for w in wins if w["uid"] == f["uploader_id"] and w["start"] <= ts <= w["end"]]
                if hit:
                    w = max(hit, key=lambda w: w["start"])
                    d, why = w["dest"], f"încărcat la „{w['label']}”"
        out[f["id"]] = (d, why)
        if f["dest"] != d or (f["dest_why"] or "") != why:
            ex("UPDATE files SET dest=?, dest_why=? WHERE id=?", (d, why, f["id"]))
    return out


@app.route("/fisiere/<int:file_id>/grup", methods=["POST"])
@roles_required(*STAFF_ROLES)
def file_group(file_id):
    """Mută un fișier de producție la altă destinație (tras cu mouse-ul sau ales din listă). „auto” = din nou automat."""
    f = q("SELECT * FROM files WHERE id=?", (file_id,), one=True) or abort(404)
    c = get_case_or_404(f["case_id"])
    d = request.form.get("dest", "")
    if d == "auto":
        ex("UPDATE files SET dest_manual=0 WHERE id=?", (file_id,))
        sort_case_files(c)
    elif d in FILE_GROUPS:
        ex("UPDATE files SET dest=?, dest_manual=1, dest_why='mutat manual' WHERE id=?", (d, file_id))
        log_event(c["id"], f"Fișier mutat la {FILE_GROUP_LABEL.get(d, d)}: {f['filename']}")
    else:
        abort(400)
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True)
    return redirect(url_for("case_detail", case_id=c["id"]) + "#fisiere")


@app.route("/cazuri/<int:case_id>/fisiere/selectate", methods=["POST"])
@login_required
def files_bulk(case_id):
    """Acțiuni pe mai multe fișiere bifate deodată: mută la un grup, descarcă într-o arhivă sau șterge."""
    c = get_case_or_404(case_id)
    ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()][:500]
    files = [f for f in q(f"SELECT * FROM files WHERE case_id=? AND id IN ({','.join('?' * len(ids)) or 'NULL'})", (case_id, *ids))]
    if not is_lab():
        files = [f for f in files if not f["lab_only"]]
    action = request.form.get("action")
    back = redirect(url_for("case_detail", case_id=case_id) + "#fisiere")
    if not files:
        flash("Bifează fișierele.", "error")
        return back
    if action == "zip":
        buf, used = io.BytesIO(), set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for f in files:
                path = os.path.join(upload_dir(case_id), f["stored_name"])
                if not storage.ensure_local_file(case_id, f["stored_name"], path):
                    continue
                name, i = f["filename"], 1
                while name.lower() in used:
                    stem, ext = os.path.splitext(f["filename"])
                    name, i = f"{stem} ({i}){ext}", i + 1
                used.add(name.lower())
                z.write(path, name)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"{c['code']}_fisiere.zip", mimetype="application/zip")
    if action == "move":
        if not is_lab():
            abort(403)
        d = request.form.get("dest", "")
        if d == "auto":
            ex(f"UPDATE files SET dest_manual=0 WHERE case_id=? AND id IN ({','.join('?' * len(files))})", (case_id, *[f["id"] for f in files]))
            sort_case_files(c)
            flash(f"{len(files)} fișiere împărțite din nou automat.", "ok")
        elif d in FILE_GROUPS:
            ex(f"UPDATE files SET dest=?, dest_manual=1, dest_why='mutat manual' WHERE case_id=? AND id IN ({','.join('?' * len(files))})",
               (d, case_id, *[f["id"] for f in files]))
            log_event(case_id, f"{len(files)} fișiere mutate la {FILE_GROUP_LABEL.get(d, d)}")
            flash(f"{len(files)} {'fișier mutat' if len(files) == 1 else 'fișiere mutate'} la {FILE_GROUP_LABEL.get(d, d)}.", "ok")
        else:
            flash("Alege grupul în care le muți.", "error")
        return back
    if action == "delete":
        ok = [f for f in files if f["uploader_id"] == g.user["id"] or g.user["role"] == "admin"]
        for f in ok:
            try:
                os.remove(os.path.join(upload_dir(case_id), f["stored_name"]))
            except FileNotFoundError:
                pass
            try:
                storage.delete_file(case_id, f["stored_name"])
            except Exception as e:  # noqa: BLE001
                app.logger.warning("ștergere blob %s: %r", f["stored_name"], e)
            ex("DELETE FROM files WHERE id=?", (f["id"],))
        if ok:
            log_event(case_id, f"Fișiere șterse ({len(ok)}): " + ", ".join(f["filename"] for f in ok[:10]) + ("…" if len(ok) > 10 else ""))
            flash(f"{len(ok)} {'fișier șters' if len(ok) == 1 else 'fișiere șterse'}.", "ok")
        if len(ok) < len(files):
            flash(f"{len(files) - len(ok)} nu le poți șterge (le-a încărcat altcineva).", "error")
        return back
    abort(400)


@app.route("/admin/fisiere-reguli", methods=["GET", "POST"])
@perm_required("price_list")
def file_rules_admin():
    """Cuvintele din numele fișierelor după care se împart automat pe destinații."""
    if request.method == "POST":
        rules = []
        for line in request.form.get("rules", "").splitlines():
            if "=" in line:
                w, d = (x.strip() for x in line.split("=", 1))
                d = next((x for x in file_dest.DESTS if x.lower() == d.lower() or FILE_GROUP_LABEL.get(x, "").lower() == d.lower()), None)
                if w and d:
                    rules.append((w.lower()[:30], d))
        ex("DELETE FROM app_meta WHERE k='file_rules'")
        ex("INSERT INTO app_meta (k, v) VALUES ('file_rules', ?)", (json.dumps(rules, ensure_ascii=False),))
        ex("UPDATE files SET dest=NULL WHERE dest_manual=0")
        flash(f"Am salvat {len(rules)} reguli. Fișierele nemutate manual se reîmpart.", "ok")
        return redirect(url_for("file_rules_admin"))
    return render_template("admin/file_rules.html", rules=file_rules(), dests=file_dest.DESTS)


def case_stl_files(c, dest=None):
    """Cu dest (ex. „Sinter CrCo”): doar fișierele acelei destinații (plus cele nesortate)."""
    fs = _case_stl_files(c)
    if not dest:
        return fs
    dm = sort_case_files(c)
    if not dm:
        return fs
    return [f for f in fs if dm.get(f["id"], (file_dest.UNSORTED,))[0] in (dest, file_dest.UNSORTED)]


def _case_stl_files(c):
    """Fișierele care se produc: STL-urile de design (dacă există), altfel STL-urile și arhivele .zip primite;
    fără modele/antagoniști."""
    fs = [f for f in q("SELECT * FROM files WHERE case_id=? ORDER BY id", (c["id"],))
          if (f["filename"] or "").lower().endswith((".stl", ".zip"))]
    fs = drop_old_files(c, fs)
    des = [f for f in fs if f["kind"] == "design" and f["filename"].lower().endswith(".stl")]
    pool = des or fs
    return [f for f in pool if not PLAT_SKIP.search(f["filename"])] or pool


def _zip_footprints(path, skip_names):
    """Amprentele STL-urilor din arhivă (fără modele și fără cele încărcate și separat)."""
    out, tmpd = [], os.path.join(upload_dir("tmpplat"), uuid.uuid4().hex)
    os.makedirs(tmpd, exist_ok=True)
    try:
        with zipfile.ZipFile(path) as z:
            mem = [i for i in z.infolist() if i.filename.lower().endswith(".stl") and not i.is_dir()
                   and "__macosx" not in i.filename.lower() and i.file_size < 150 * 1048576]
            good = [i for i in mem if not PLAT_SKIP.search(os.path.basename(i.filename))] or mem
            for k, i in enumerate(good[:60]):
                if os.path.basename(i.filename).lower() in skip_names:
                    continue
                tp = os.path.join(tmpd, f"{k}.stl")
                with z.open(i) as src, open(tp, "wb") as dst:
                    dst.write(src.read())
                try:
                    out.append(platform_pack.footprint(tp))
                except Exception:
                    pass
                os.remove(tp)
    finally:
        try:
            os.rmdir(tmpd)
        except OSError:
            pass
    return out


def file_footprint(f, cid, skip_names=()):
    """Lista amprentelor pentru un fișier (un STL = una; o arhivă .zip = câte una pentru fiecare STL din ea)."""
    if f["footprint"]:
        try:
            v = json.loads(f["footprint"])
            return v if isinstance(v, list) else [v]
        except ValueError:
            pass
    path = os.path.join(upload_dir(cid), f["stored_name"])
    if not storage.ensure_local_file(cid, f["stored_name"], path):
        return []
    try:
        if f["filename"].lower().endswith(".zip"):
            fps = _zip_footprints(path, set(skip_names))
        else:
            fps = [platform_pack.footprint(path)]
    except Exception as e:
        app.logger.warning("footprint %s: %s", f["id"], e)
        fps = []
    ex("UPDATE files SET footprint=? WHERE id=?", (json.dumps(fps), f["id"]))
    return fps


def est_reason(c, files_c):
    """De ce lucrarea n-are amprentă din STL (afișat lângă „estimat”)."""
    allf = [f["filename"] or "" for f in q("SELECT filename FROM files WHERE case_id=?", (c["id"],))]
    if not allf:
        return "cazul nu are fișiere"
    exts = {os.path.splitext(n)[1].lower() for n in allf}
    if exts & {".rar", ".7z"} and not files_c:
        return "doar arhivă " + "/".join(sorted(e for e in exts if e in (".rar", ".7z"))) + " — nu o pot deschide"
    if any(n.lower().endswith(".zip") for n in allf) and not any(n.lower().endswith(".stl") for n in allf):
        return "arhiva .zip nu conține STL"
    if not files_c:
        return "fără STL (" + ", ".join(sorted(e or "fără extensie" for e in exts))[:60] + ")"
    return "STL-ul nu s-a putut citi"


def est_area(work, qty):
    """Suprafața estimată când lucrarea nu are STL: bară ~1100 mm², altfel ~120 mm² pe element."""
    w = (work or "").lower()
    per = 1100 if ("bar" in w or "bară" in w) else 120
    return per * max(1, int(qty or 1))


@app.route("/cam/platforma")
@perm_required("production")
def platform_view():
    """Ocuparea platformei pentru lucrările bifate în tura următoare: % ocupat + așezarea automată."""
    keys = [k for k in request.args.get("k", "").split(",") if k]
    rows = {r["key"]: r for r in batch_rows()}
    sel = [rows[k] for k in keys if k in rows]
    sig = ",".join(sorted(keys)) + "|" + str(q("SELECT MAX(id) AS m FROM files", one=True)["m"] or 0)
    if sig in _plat_cache:
        return jsonify(_plat_cache[sig])
    pieces, colors, ci, t0, pending = [], {}, {}, time.time(), 0
    groups, missing, seen = {}, [], set()     # un rând pe client; lucrările fără STL nu se pun pe platformă
    for r in sel:
        c = r["c"]
        client = r["client"] if not r["lab"] else "1LAB · " + (r.get("sub") or "")
        if c["id"] in seen:            # aceeași lucrare cu mai multe etape: STL-urile se pun o singură dată
            continue
        seen.add(c["id"])
        if client not in ci:
            ci[client] = PLAT_COLORS[len(ci) % len(PLAT_COLORS)]   # o culoare pe client, cât mai diferite
        files_c = case_stl_files(c, "Sinter CrCo")
        loose = {f["filename"].lower() for f in files_c if f["filename"].lower().endswith(".stl")}
        n0 = len(pieces)
        for f in files_c:
            if time.time() - t0 > 40:
                pending += 1
                break
            for n, fp in enumerate(file_footprint(f, c["id"], loose)):
                if fp and not fp.get("err"):
                    pid = f"{c['id']}:{f['id']}:{n}"
                    pieces.append(dict(id=pid, mask=platform_pack.decode(fp)))
                    colors[pid] = ci[client]
        if len(pieces) == n0:
            missing.append(dict(client=client, code=c["code"], why=est_reason(c, files_c)))
            continue
        gr = groups.setdefault(client, dict(client=client, cases=[], ids=[], color="#%02x%02x%02x" % ci[client]))
        gr["cases"].append(c["code"])
        gr["ids"] += [p["id"] for p in pieces[n0:]]
    res = platform_pack.pack(pieces, **PLATFORM)
    usable = res["usable"] or 1
    area = {p["id"]: p["pad"] for p in res["placed"]}
    left = set(res["left"])
    items = []
    for gr in groups.values():
        items.append(dict(client=gr["client"], color=gr["color"], n=len(gr["cases"]), cases=gr["cases"], pieces=len(gr["ids"]),
                          pct=round(100 * sum(area.get(i, 0) for i in gr["ids"]) / usable, 1),
                          left=sum(1 for i in gr["ids"] if i in left)))
    items.sort(key=lambda x: -x["pct"])
    out = dict(pct=res["pct"], img=platform_pack.png(res, colors), items=items, missing=missing, left=len(left), pending=pending,
               diameter=PLATFORM["diameter"], margin=int(PLATFORM["margin"] * 100))
    if not pending:
        _plat_cache[sig] = out
        if len(_plat_cache) > 50:
            _plat_cache.pop(next(iter(_plat_cache)))
    return jsonify(out)


# ---------- Șarje: poza piesei (miniatură din STL) + culoarea ----------
import stl_thumb
VITA = {"A1": "F1E3C8", "A2": "EADBB8", "A3": "E2CDA3", "A3.5": "DBC39A", "A4": "CFB287", "B1": "F3E8CF", "B2": "EDDDBB",
        "B3": "E1CB9E", "B4": "D8BF8E", "C1": "E3D6BD", "C2": "D9CAAD", "C3": "CFBE9F", "C4": "BFA986", "D2": "E6D7BE",
        "D3": "DCCBAE", "D4": "D8C7A7", "BL1": "F8F4EA", "BL2": "F6F0E2", "BL3": "F3EBD9", "BL4": "F0E6CF",
        "OM1": "F8F4EA", "OM2": "F3EBD9", "OM3": "F0E6CF"}


@app.template_filter("shade_chip")
def shade_chip(raw):
    """„A2” → (eticheta, culoarea aproximativă) pentru Șarje; None dacă nu e o culoare cunoscută."""
    t = (raw or "").strip().upper().replace(",", ".")
    if not t or t in ("—", "-"):
        return None
    m = re.search(r"\b(BL[1-4]|OM[1-3]|[A-D][1-4](?:\.5)?|[0-5]M[1-3](?:\.5)?|[0-5][LR][1-3](?:\.5)?)\b", t)
    lab = m.group(1) if m else t[:8]
    if lab in VITA:
        hexc = VITA[lab]
    elif m and lab[0].isdigit():                 # VITA 3D-Master: prima cifră = luminozitatea (0 cel mai alb)
        hexc = ["F8F4EA", "F1E6CE", "E8D8B8", "DCC7A2", "CFB58C", "C0A276"][int(lab[0])]
    else:
        hexc = "E8DCC2"
    return dict(label=lab, color="#" + hexc)


def case_thumb_sources(c):
    """Fișierele din care se face poza: STL-urile lucrării (inclusiv cele din .zip)."""
    return case_stl_files(c)


@app.route("/cam/caz/<int:case_id>/poza.png")
@perm_required("production")
def case_thumb(case_id):
    c = q("SELECT * FROM cases WHERE id=?", (case_id,), one=True) or abort(404)
    if c["division"] != "cam" and not lab_case_for_cam(c) and not is_lab():
        abort(404)
    fs = case_thumb_sources(c)
    if not fs:
        return Response(stl_thumb._png(np.full((160, 160, 3), (226, 228, 233), np.uint8)), mimetype="image/png",
                        headers={"Cache-Control": "private, max-age=300", "X-No-Stl": "1"})
    name = f"thumb_{max(f['id'] for f in fs)}_{len(fs)}.png"
    folder = upload_dir(case_id)
    path = os.path.join(folder, name)
    if not (os.path.exists(path) or storage.ensure_local_file(case_id, name, path)):
        os.makedirs(folder, exist_ok=True)
        paths, tmp = [], []
        for f in fs[:30]:
            p = os.path.join(folder, f["stored_name"])
            if not storage.ensure_local_file(case_id, f["stored_name"], p):
                continue
            if f["filename"].lower().endswith(".zip"):
                try:
                    with zipfile.ZipFile(p) as z:
                        mem = [i for i in z.infolist() if i.filename.lower().endswith(".stl") and i.file_size < 150 * 1048576]
                        good = [i for i in mem if not PLAT_SKIP.search(os.path.basename(i.filename))] or mem
                        for k, i in enumerate(good[:20]):
                            tp = os.path.join(folder, f"_th{uuid.uuid4().hex}.stl")
                            with z.open(i) as src, open(tp, "wb") as dst:
                                dst.write(src.read())
                            paths.append(tp); tmp.append(tp)
                except zipfile.BadZipFile:
                    pass
            else:
                paths.append(p)
        png = stl_thumb.render(paths)
        for tp in tmp:
            try:
                os.remove(tp)
            except OSError:
                pass
        with open(path, "wb") as fh:
            fh.write(png)
        storage.push_file(case_id, name, path)
    return send_file(path, mimetype="image/png", max_age=86400)


@app.route("/cam/caz/<int:case_id>/modele.json")
@perm_required("production")
def case_models_json(case_id):
    """Fișierele 3D ale lucrării, pentru vizualizatorul deschis din Șarje."""
    c = q("SELECT * FROM cases WHERE id=?", (case_id,), one=True) or abort(404)
    fs = [f for f in q("SELECT * FROM files WHERE case_id=? ORDER BY id", (case_id,))
          if os.path.splitext(f["filename"] or "")[1].lower() in (".stl", ".ply", ".obj")]
    des = [f for f in fs if f["kind"] == "design"] or fs
    return jsonify(code=c["code"], shade=c["shade"] or "", url=url_for("case_detail", case_id=case_id),
                   models=[dict(id=f["id"], name=f["filename"], kind=f["kind"], size=f["size"] or 0,
                                url=url_for("file_download", file_id=f["id"], inline=1)) for f in des])


@app.route("/cam/tura/fisiere")
@perm_required("production")
def shift_files_zip():
    """Toate fișierele de producție ale lucrărilor dintr-o tură, într-o singură arhivă, fără dosare.
    Fiecare fișier e redenumit Laborator_NrCaz_numeoriginal.ext (fără diacritice și spații);
    pentru lucrările de la 1LAB: 1LAB_Clinica_NrCaz_numeoriginal.ext."""
    import unicodedata

    def clean(t, n=60):
        t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
        return re.sub(r"[^A-Za-z0-9.]+", "-", t).strip("-.")[:n] or "x"

    ks = [k for k in request.args.get("k", "").split(",") if k]
    ids = {int(k.split(":")[0]) for k in ks if k.split(":")[0].isdigit()}
    only = {}      # reprint: doar fișierul cerut (dacă lucrarea nu e și întreagă în tură)
    for k in ks:
        if k.startswith("r:") and k[2:].isdigit():
            p = q("SELECT case_id, file_id FROM print_redo WHERE id=?", (int(k[2:]),), one=True)
            if p and p["case_id"] not in ids:
                only.setdefault(p["case_id"], set()).add(p["file_id"])
    ids = sorted(ids | set(only))
    pool = request.args.get("pool", "")
    dest = request.args.get("dest", "")
    dest = dest if dest in file_dest.DESTS else ""
    who = {}
    for r in batch_rows():
        who.setdefault(r["c"]["id"], ("1LAB_" + clean(r["sub"] or "1LAB", 40)) if r["lab"] else clean(r["c"]["clinic"] or r["c"]["doctor_name"] or "CAM", 40))
    buf, used, missing = io.BytesIO(), set(), []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for cid in ids:
            c = q("SELECT id, code, division FROM cases WHERE id=?", (cid,), one=True)
            if not c:
                continue
            kinds = ("design",) if c["division"] == "lab" else ("design", "scan", "other", "stl")
            fl = q(f"SELECT * FROM files WHERE case_id=? AND kind IN ({','.join('?' * len(kinds))}) ORDER BY id", (cid, *kinds))
            fl = drop_old_files(q("SELECT * FROM cases WHERE id=?", (cid,), one=True), fl)
            dm = sort_case_files(q("SELECT * FROM cases WHERE id=?", (cid,), one=True)) if dest else {}
            if dm:    # doar ce merge la utilajul turei (și ce n-a putut fi împărțit)
                fl = [f for f in fl if f["id"] not in dm or dm[f["id"]][0] in (dest, file_dest.UNSORTED)]
            if cid in only:
                fl = [f for f in q("SELECT * FROM files WHERE case_id=? ORDER BY id", (cid,)) if f["id"] in only[cid]]
            elif pool == "gingie":
                fl = [f for f in fl if GUM_RE.search(f["filename"] or "")]
            elif pool == "model":
                fl = [f for f in fl if not GUM_RE.search(f["filename"] or "")]
            for f in fl:
                path = os.path.join(upload_dir(cid), f["stored_name"])
                if not storage.ensure_local_file(cid, f["stored_name"], path):
                    missing.append(f"{c['code']}: {f['filename']}")
                    app.logger.warning("tura zip: fișier lipsă %s %s", c["code"], f["filename"])
                    continue
                stem, ext = os.path.splitext(f["filename"] or "fisier")
                shc = file_shade(q("SELECT id, shade FROM cases WHERE id=?", (cid,), one=True), f["filename"]) \
                    if dest in SHADE_DESTS else None
                base = f"{who.get(cid, 'CAM')}_{clean(c['code'], 30)}" + (f"_{clean(shc, 12)}" if shc else "") + f"_{clean(stem, 50)}"
                name, k = base + ext.lower(), 2
                while name.lower() in used:
                    name, k = f"{base}_{k}{ext.lower()}", k + 1
                used.add(name.lower())
                z.write(path, name)
        if missing:   # nu lipsește nimic pe tăcute: lista apare chiar în arhivă
            z.writestr("LIPSA_fisiere_nedescarcate.txt", "Aceste fisiere nu s-au putut descarca. Descarca-le din caz:\n"
                       + "\n".join(missing) + "\n")
    buf.seek(0)
    name = request.args.get("n", "tura").replace("/", "-")[:40]
    return send_file(buf, as_attachment=True, download_name=f"{name}.zip", mimetype="application/zip")


@app.route("/admin/utilaje", methods=["GET", "POST"])
@perm_required("price_list")
def machines_admin():
    """Utilajele cu ture fixe: orele turelor pe fiecare zi a săptămânii."""
    if request.method == "POST":
        def parse(txt):
            out = []
            for t in re.split(r"[,;\s]+", txt or ""):
                mt = re.fullmatch(r"(\d{1,2})[:.]?(\d{2})?", t.strip())
                if mt and int(mt.group(1)) < 24 and int(mt.group(2) or 0) < 60:
                    out.append(f"{int(mt.group(1)):02d}:{int(mt.group(2) or 0):02d}")
            return sorted(set(out))
        mid = request.form.get("id", type=int)
        name = request.form.get("name", "").strip()[:60]
        mat = request.form.get("material", "")
        if request.form.get("action") == "delete" and mid:
            ex("UPDATE machines SET active=0 WHERE id=?", (mid,))
            flash("Utilajul a fost scos.", "ok")
        elif name and mat in CAM_MATERIALS:
            sched = json.dumps({str(d): parse(request.form.get(f"d{d}")) for d in range(7)})
            if mid:
                ex("UPDATE machines SET name=?, material=?, schedule=? WHERE id=?", (name, mat, sched, mid))
            else:
                ex("INSERT INTO machines (name, material, schedule) VALUES (?,?,?)", (name, mat, sched))
            flash("Turele au fost salvate.", "ok")
        return redirect(url_for("machines_admin"))
    ms = [dict(m, sched=json.loads(m["schedule"] or "{}")) for m in q("SELECT * FROM machines WHERE active=1 ORDER BY id")]
    return render_template("admin/machines.html", machines=ms, days=WEEKDAYS_RO, materials=CAM_MATERIALS[:-1])


@app.route("/fisiere/<int:file_id>/reprint", methods=["POST"])
@perm_required("production")
def file_reprint(file_id):
    """Un singur fișier (ex. un model cu defect descoperit după eliberare) trimis din nou la printare.
    Etapa nu se reface și nu se plătește din nou; apare în Șarje → Printare marcat „↻ Reprint”."""
    f = q("SELECT * FROM files WHERE id=?", (file_id,), one=True) or abort(404)
    c = get_case_or_404(f["case_id"])
    if not is_lab():
        abort(403)
    back = url_for("case_detail", case_id=c["id"]) + "#fisiere"
    if request.form.get("act") == "anuleaza":
        ex("UPDATE print_redo SET status='anulat' WHERE file_id=? AND status='open'", (file_id,))
        log_event(c["id"], f"Reprint anulat: {f['filename']}")
        flash(f"Reprintul pentru {f['filename']} a fost anulat.", "ok")
        return redirect(back)
    if q("SELECT 1 FROM print_redo WHERE file_id=? AND status='open'", (file_id,), one=True):
        flash("Fișierul e deja în coada de reprint.", "error")
        return redirect(back)
    reason = request.form.get("reason", "").strip()[:300]
    if not reason:
        flash("Scrie de ce se reprintează (ex. model deformat).", "error")
        return redirect(back)
    ex("INSERT INTO print_redo (case_id, file_id, filename, reason, requested_by) VALUES (?,?,?,?,?)",
       (c["id"], file_id, f["filename"], reason, g.user["id"]))
    log_event(c["id"], f"↻ Reprint cerut: {f['filename']} — {reason}")
    flash(f"↻ {f['filename']} a fost trimis la reprint. Îl găsești în Șarje → Printare.", "ok")
    return redirect(back)


# ---------- Printare 3D: printere cu șarje la cerere (#1, #2 rășină V3 pentru modele/machete · #3 gingie) ----------
GUM_RE = re.compile(r"gingiv|gingie|gum", re.I)
PRINT_POOLS = {"model": "Rășină V3 · modele și machete", "gingie": "Gingie"}


def printers():
    return q("SELECT * FROM machines WHERE active=1 AND material='Printare' AND COALESCE(pool,'')!='' ORDER BY name, id")


def print_parts(rows):
    """Lucrările de printat împărțite pe printere: modelele/machetele (cheia lucrării) și gingia (cheia + „:g”,
    din fișierele cu „gingiva” în nume). Un caz cu model și gingie apare în ambele liste."""
    ids = sorted({r["c"]["id"] for r in rows})
    files = {}
    if ids:
        for f in q(f"SELECT id, case_id, filename, kind FROM files WHERE case_id IN ({','.join('?' * len(ids))})", ids):
            if os.path.splitext(f["filename"] or "")[1].lower() in (".stl", ".ply", ".obj", ".3mf", ".zip"):
                files.setdefault(f["case_id"], []).append(f)
    rel = {r["key"] for r in q("SELECT key FROM print_rel")}
    out = []
    for r in rows:
        if r.get("reprint"):
            out.append(dict(r, pool="gingie" if GUM_RE.search(r["reprint"]["filename"]) else "model", base=r["key"], files_n=1))
            continue
        fs = drop_old_files(r["c"], files.get(r["c"]["id"], []))
        if r["lab"]:
            fs = [f for f in fs if f["kind"] == "design"] or fs
        gum = [f for f in fs if GUM_RE.search(f["filename"] or "")]
        model = [f for f in fs if not GUM_RE.search(f["filename"] or "")]
        if model or not gum:
            if r["key"] not in rel:
                out.append(dict(r, pool="model", base=r["key"], files_n=len(model)))
        if gum and r["key"] + ":g" not in rel:
            out.append(dict(r, key=r["key"] + ":g", pool="gingie", base=r["key"], files_n=len(gum), work=r["work"] + " · gingie"))
    return out


def printer_board(rows):
    parts = print_parts(rows)
    live = {p["key"]: p for p in parts}
    placed, boards = set(), []
    for m in printers():
        sh = q("""SELECT s.*, u.name AS loaded_name FROM machine_shifts s LEFT JOIN users u ON u.id=s.loaded_by
                  WHERE s.machine_id=? AND s.status='in' ORDER BY s.id DESC LIMIT 1""", (m["id"],), one=True)
        cur = None
        if sh:
            keys = [k for k in json.loads(sh["keys"] or "[]") if k in live]
            if not keys:
                ex("UPDATE machine_shifts SET status='done' WHERE id=?", (sh["id"],))
            else:
                placed.update(keys)
                trs = sorted((live[k] for k in keys), key=lambda r: r.get("arrived") or "")
                cur = dict(sh=sh, rows=trs, groups=group_by_client(trs), timer=timer_info(sh["sinter_end"]),
                           put=to_local(datetime.fromisoformat(sh["loaded_at"])).strftime("%H:%M") if sh["loaded_at"] else "")
        boards.append(dict(machine=m, cur=cur))
    missed = {}
    for sh in q("""SELECT s.slot_at, s.left_keys, m.name AS mname, u.name AS who FROM machine_shifts s JOIN machines m ON m.id=s.machine_id
                   LEFT JOIN users u ON u.id=s.loaded_by WHERE m.material='Printare' AND COALESCE(m.pool,'')!='' ORDER BY s.id"""):
        for k in json.loads(sh["left_keys"] or "[]"):
            missed[k] = f"{sh['mname']} · {sh['slot_at'][11:]}" + (f" ({(sh['who'] or '').split(' ')[0]})" if sh["who"] else "")
    pools = []
    for pool, label in PRINT_POOLS.items():
        pend = [dict(p, missed=missed.get(p["key"])) for p in parts if p["pool"] == pool and p["key"] not in placed]
        pend.sort(key=lambda r: (not r["missed"], not r["c"]["urgent"], r.get("arrived") or ""))
        pools.append(dict(pool=pool, label=label, pending=pend, groups=group_by_client(pend),
                          printers=[b for b in boards if b["machine"]["pool"] == pool]))
    return dict(pools=pools, boards=boards, count=len([p for p in parts if p["key"] not in placed]))


PRINT_PLATFORM = dict(rect=(228.0, 128.0), margin=0.04, gap=2.0)   # Riton RXDent-L230: 228 × 128 mm


def print_pieces(part, ci):
    """Amprentele fișierelor de printat ale unei părți (model/machetă sau gingie)."""
    c = part["c"]
    fs = [f for f in q("SELECT * FROM files WHERE case_id=? ORDER BY id", (c["id"],))
          if (f["filename"] or "").lower().endswith((".stl", ".zip"))]
    fs = drop_old_files(c, fs)
    des = [f for f in fs if f["kind"] == "design"]
    fs = des or fs
    gum = part["key"].endswith(":g")
    if part.get("reprint"):
        fs = [f for f in q("SELECT * FROM files WHERE id=?", (part["reprint"]["file_id"],))]
    else:
        fs = [f for f in fs if bool(GUM_RE.search(f["filename"] or "")) == gum]
    loose = {f["filename"].lower() for f in fs if f["filename"].lower().endswith(".stl")}
    out = []
    for f in fs:
        for n, fp in enumerate(file_footprint(f, c["id"], loose)):
            if fp and not fp.get("err"):
                out.append(dict(id=f"{part['key']}|{f['id']}:{n}", mask=platform_pack.decode(fp), key=part["key"]))
    return out, fs


def pack_print(parts):
    pieces, colors, ci, missing = [], {}, {}, []
    for p in parts:
        cl = p["client"] if not p["lab"] else "1LAB · " + (p.get("sub") or "")
        if cl not in ci:
            ci[cl] = PLAT_COLORS[len(ci) % len(PLAT_COLORS)]
        pcs, fs = print_pieces(p, ci)
        if not pcs:
            missing.append(dict(code=p["c"]["code"], why=est_reason(p["c"], fs)))
        for x in pcs:
            colors[x["id"]] = ci[cl]
        pieces += pcs
    res = platform_pack.pack(pieces, **PRINT_PLATFORM)
    left_keys = sorted({x.split("|")[0] for x in res["left"]})
    return res, colors, missing, left_keys


@app.route("/cam/printare/platforma")
@perm_required("production")
def print_platform():
    """Ocuparea platformelor printerelor (228 × 128 mm). a=<id printer>:<cheie>,<cheie>;… — sau auto=1: împarte singur
    lucrările bifate pe printerele libere din coadă, în ordine (ce nu încape pe primul trece pe al doilea…)."""
    pool = request.args.get("pool", "model")
    rows = [r for r in batch_rows() if "Printare" in r["materials"]]
    pb = printer_board(rows)
    pl = next((x for x in pb["pools"] if x["pool"] == pool), None) or abort(404)
    by_key = {p["key"]: p for p in pl["pending"]}
    free = [b["machine"]["id"] for b in pl["printers"] if not b["cur"]]
    assign = {}
    if request.args.get("auto"):
        rest = [k for k in request.args.get("k", "").split(",") if k in by_key]
        for mid in free:
            if not rest:
                break
            # cele mai multe lucrări din capul cozii (urgente, apoi cele mai vechi) care încap întregi pe platformă
            lo, hi = 0, len(rest)
            while lo < hi:
                mid_n = (lo + hi + 1) // 2
                if pack_print([by_key[k] for k in rest[:mid_n]])[3]:
                    hi = mid_n - 1
                else:
                    lo = mid_n
            if lo == 0:      # prima lucrare nu încape nici singură: o lăsăm, încercăm restul
                rest = rest[1:]
                continue
            for k in rest[:lo]:
                assign[k] = mid
            rest = rest[lo:]
    else:
        for grp in request.args.get("a", "").split(";"):
            if ":" not in grp:
                continue
            mid, _, ks = grp.partition(":")
            if mid.isdigit():
                for k in ks.split(","):
                    if k in by_key:
                        assign[k] = int(mid)
    out = {}
    for b in pl["printers"]:
        mid = b["machine"]["id"]
        ks = [k for k, v in assign.items() if v == mid]
        res, colors, missing, left = pack_print([by_key[k] for k in ks])
        out[str(mid)] = dict(pct=res["pct"], img=platform_pack.png(res, colors), left=len(res["left"]), left_codes=[by_key[k]["c"]["code"] for k in left],
                             missing=missing, n=len(ks))
    return jsonify(printers=out, assign={k: v for k, v in assign.items()})


def release_keys(keys, printing=False):
    """Predă etapa CAM a lucrărilor bifate (din șarje). La printare, o lucrare cu model și gingie se predă
    abia când au ieșit amândouă; până atunci partea eliberată se ține minte."""
    me, ok, fail = dict(g.user), 0, []
    for key in keys:
        if key.startswith("r:"):
            p = q("SELECT * FROM print_redo WHERE id=? AND status='open'", (int(key[2:]) if key[2:].isdigit() else 0,), one=True)
            if p:
                ex("UPDATE print_redo SET status='done', done_by=?, done_at=datetime('now') WHERE id=?", (me["id"], p["id"]))
                log_event(p["case_id"], f"Reprint gata: {p['filename']}")
                ok += 1
            continue
        parts = key.split(":")
        gum = len(parts) == 4 and parts[3] == "g"
        parts = parts[:3]
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            continue
        base = ":".join(parts)
        if printing or gum:
            # printare pe părți (model + gingie): marcăm partea; predăm când nu mai rămâne nicio parte la printat
            ex("DELETE FROM print_rel WHERE key=?", (key,))
            ex("INSERT INTO print_rel (key) VALUES (?)", (key,))
            c0 = q(BOARD_SQL + " WHERE c.id=?", (int(parts[0]),), one=True)
            if c0 and print_parts([dict(key=base, c=c0, lab=c0["division"] == "lab", work="", client="")]):
                ok += 1
                continue
        cid, item, step = (int(p) for p in parts)
        with app.test_request_context(method="POST", data={"item": item, "step": step, "action": "done", "next": "/"}):
            g.user = me
            try:
                _case_step(cid)
            except Exception as e:  # noqa: BLE001
                app.logger.warning("șarjă: predarea %s a eșuat: %r", cid, e)
        if q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (cid, item, step), one=True):
            ok += 1
            ex("UPDATE cam_defects SET resolved=1 WHERE case_id=? AND item_id=? AND step_id=? AND resolved=0", (cid, item, step))
            ex("DELETE FROM print_rel WHERE key LIKE ?", (base + "%",))
        else:
            c = q("SELECT code FROM cases WHERE id=?", (cid,), one=True)
            fail.append(c["code"] if c else str(cid))
    return ok, fail


@app.route("/cam/sarje", methods=["GET", "POST"])
@perm_required("production")
def cam_batches():
    if request.method == "POST":
        action = request.form.get("action")
        mat = request.form.get("m", "")
        if action in ("load", "out", "urgent", "hold", "unhold", "oven", "skipoven", "ovenout", "extend"):
            m = machine_for(mat)
            custom = (request.form.get("dh", 0, type=int) or 0) * 60 + (request.form.get("dm", 0, type=int) or 0)
            dur = custom or request.form.get("dur", type=int) or 0   # ora personalizată are prioritate față de butoanele 3/6/9 h
            if action in ("load", "urgent") and m and not (0 < dur <= 24 * 60):
                flash("Alege durata sinterizării (ex. 6 h) ca să pornească cronometrul.", "error")
                return redirect(url_for("cam_batches", m=mat))
            sid = request.form.get("shift", type=int)
            if m and action in ("oven", "skipoven", "ovenout", "extend"):
                sh = q("SELECT * FROM machine_shifts WHERE id=? AND machine_id=?", (sid, m["id"]), one=True)
                if sh and action == "oven" and sh["status"] == "cool":
                    mins = request.form.get("oven_min", 120, type=int) or 120
                    ex("UPDATE machine_shifts SET status='oven', oven_start=datetime('now'), oven_end=?, oven_by=? WHERE id=?", (utc_plus(min(mins, 24 * 60)), g.user["id"], sid))
                    flash(f"Cuptorul pornit: gata la {(now_local() + timedelta(minutes=mins)):%H:%M}.", "ok")
                elif sh and action == "skipoven" and sh["status"] == "cool":
                    ex("UPDATE machine_shifts SET status='out' WHERE id=?", (sid,))
                elif sh and action == "ovenout" and sh["status"] == "oven":
                    ex("UPDATE machine_shifts SET status='out', oven_out_at=datetime('now'), oven_out_by=? WHERE id=?", (g.user["id"], sid))
                    flash("Lucrările sunt scoase din cuptor: verifică-le și eliberează-le.", "ok")
                elif sh and action == "extend" and sh["status"] in ("in", "oven"):
                    col = "sinter_end" if sh["status"] == "in" else "oven_end"
                    base = sh[col] or datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
                    base = max(datetime.fromisoformat(base), datetime.utcnow())
                    ex(f"UPDATE machine_shifts SET {col}=? WHERE id=?", ((base + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"), sid))
                return redirect(url_for("cam_batches", m=mat))
            if m and action in ("hold", "unhold"):
                cur = current_shift(m)
                until = request.form.get("until", "").strip()
                if action == "unhold" or not cur:
                    meta_set(f"hold_{m['id']}", "")
                elif re.fullmatch(r"\d{1,2}:\d{2}", until):
                    meta_set(f"hold_{m['id']}", json.dumps(dict(slot=cur["slot"], until=until.zfill(5),
                                                                note=request.form.get("note", "").strip()[:200], by=g.user["name"])))
                    flash(f"Tura {cur['slot'][11:]} amânată până la {until}.", "ok")
                return redirect(url_for("cam_batches", m=mat))
            if m and action == "urgent":
                rows_m = [r for r in batch_rows() if mat in r["materials"]]
                pend = [r["key"] for r in machine_board(m, rows_m)["pending"]]
                sel = [k for k in request.form.getlist("sel") if k in pend]
                note = request.form.get("note", "").strip()[:200]
                if not sel:
                    flash("Bifează lucrările urgente puse la sinter.", "error")
                else:
                    slot = now_local().strftime("%Y-%m-%d %H:%M")
                    ex("""INSERT INTO machine_shifts (machine_id, slot_at, status, keys, left_keys, loaded_by, extra, note, sinter_end)
                          VALUES (?,?,'in',?,'[]',?,1,?,?)""", (m["id"], slot, json.dumps(sel), g.user["id"], note, utc_plus(dur)))
                    for k in sel:
                        log_event(int(k.split(":")[0]), f"Pus urgent la {m['name']} · {slot[11:]}" + (f" — {note}" if note else ""))
                    flash(f"Tură urgentă {slot[11:]} pusă la sinter: {len(sel)} {'lucrare' if len(sel) == 1 else 'lucrări'}. Tura programată se face după ce o scoateți.", "ok")
                return redirect(url_for("cam_batches", m=mat))
            if m and action == "load":
                cur = current_shift(m)
                rows_m = [r for r in batch_rows() if mat in r["materials"]]
                board = machine_board(m, rows_m)
                pend = [r["key"] for r in board["pending"]]
                sel = [k for k in request.form.getlist("sel") if k in pend]
                if not sel:
                    flash("Bifează lucrările puse în cuptor.", "error")
                elif cur and not q("SELECT 1 FROM machine_shifts WHERE machine_id=? AND slot_at=?", (m["id"], cur["slot"]), one=True):
                    ex("""INSERT INTO machine_shifts (machine_id, slot_at, status, keys, left_keys, loaded_by, sinter_end)
                          VALUES (?,?,'in',?,?,?,?)""", (m["id"], cur["slot"], json.dumps(sel), json.dumps([k for k in pend if k not in sel]), g.user["id"], utc_plus(dur)))
                    meta_set(f"hold_{m['id']}", "")
                    for k in sel:
                        log_event(int(k.split(":")[0]), f"Pus la {m['name']} · tura {cur['slot'][11:]} (pus la {now_local():%H:%M})")
                        cc = q(BOARD_SQL + " WHERE c.id=?", (int(k.split(":")[0]),), one=True)
                        if cc:
                            mark_in_production(cc)
                    flash(f"Tura {cur['slot'][11:]} pusă la sinter: {len(sel)} {'lucrare' if len(sel) == 1 else 'lucrări'}.", "ok")
            elif m and action == "out":
                sid = request.form.get("shift", type=int)
                sh = q("SELECT * FROM machine_shifts WHERE id=? AND machine_id=? AND status='in'", (sid, m["id"]), one=True)
                if sh:
                    ex("UPDATE machine_shifts SET status='cool', out_by=?, out_at=datetime('now') WHERE id=?", (g.user["id"], sid))
                    flash(f"Tura {sh['slot_at'][11:]} e scoasă din sinter. Pornește cuptorul când le pui.", "ok")
            return redirect(url_for("cam_batches", m=mat))
        if action == "defect":
            key = request.form.get("key", "")
            parts = key.split(":")[:3]
            key = ":".join(parts)
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                reason = request.form.get("reason", "").strip()[:300] or "defect la verificare"
                ex("INSERT INTO cam_defects (case_id, item_id, step_id, reason, by_id) VALUES (?,?,?,?,?)",
                   (int(parts[0]), int(parts[1]), int(parts[2]), reason, g.user["id"]))
                st = q("SELECT name FROM work_steps WHERE id=?", (int(parts[2]),), one=True)
                log_event(int(parts[0]), f"Refacere la verificare (șarjă): {st['name'] if st else ''} — „{reason}”")
                ex("INSERT INTO comments (case_id, user_id, body) VALUES (?,?,?)",
                   (int(parts[0]), g.user["id"], f"↻ Refacere la 1LAB CAM ({st['name'] if st else 'șarjă'}): {reason} · intră din nou la tura următoare"))
                drop_from_shifts(key)
                cc = q("SELECT code FROM cases WHERE id=?", (int(parts[0]),), one=True)
                flash(f"{cc['code'] if cc else 'Piesa'} trimisă la refacere: a ieșit din tura ei și apare la „Tura următoare”, marcată ↻ refacere.", "ok")
        elif action in ("pstart", "prelease", "pextend"):
            pm = q("SELECT * FROM machines WHERE id=? AND active=1 AND COALESCE(pool,'')!=''", (request.form.get("printer", type=int),), one=True)
            if not pm:
                return redirect(url_for("cam_batches", m="Printare"))
            busy = q("SELECT * FROM machine_shifts WHERE machine_id=? AND status='in' ORDER BY id DESC LIMIT 1", (pm["id"],), one=True)
            pb = printer_board([r for r in batch_rows() if "Printare" in r["materials"]])
            if action == "pstart":
                pend = {p["key"] for pl in pb["pools"] if pl["pool"] == pm["pool"] for p in pl["pending"]}
                sel = [k for k in pend if request.form.get("p_" + k) == str(pm["id"])]
                custom = (request.form.get(f"dh_{pm['pool']}", 0, type=int) or 0) * 60 + (request.form.get(f"dm_{pm['pool']}", 0, type=int) or 0)
                dur = custom or request.form.get(f"dur_{pm['pool']}", type=int) or 0
                if busy:
                    flash(f"{pm['name']} printează deja: eliberează întâi printul de pe el.", "error")
                elif not sel:
                    flash("Bifează lucrările puse la print.", "error")
                elif not 0 < dur <= 24 * 60:
                    flash("Alege cât durează printul (ex. 2 h) ca să pornească cronometrul.", "error")
                else:
                    slot = now_local().strftime("%Y-%m-%d %H:%M")
                    ex("""INSERT INTO machine_shifts (machine_id, slot_at, status, keys, left_keys, loaded_by, extra, sinter_end)
                          VALUES (?,?,'in',?,'[]',?,1,?)""", (pm["id"], slot, json.dumps(sel), g.user["id"], utc_plus(dur)))
                    for k in sel:
                        kc = key_case(k)
                        if not kc:
                            continue
                        log_event(kc, f"Pus la print pe {pm['name']} · {slot[11:]}" + (" (gingie)" if k.endswith(":g") else " (reprint)" if k.startswith("r:") else ""))
                        if not k.startswith("r:"):
                            cc = q(BOARD_SQL + " WHERE c.id=?", (kc,), one=True)
                            if cc:
                                mark_in_production(cc)
                    flash(f"▶ Print pornit pe {pm['name']}: {len(sel)} {'lucrare' if len(sel) == 1 else 'lucrări'}, gata la {(now_local() + timedelta(minutes=dur)):%H:%M}.", "ok")
            elif action == "pextend" and busy:
                base = max(datetime.fromisoformat(busy["sinter_end"] or datetime.utcnow().isoformat(" ")[:19]), datetime.utcnow())
                ex("UPDATE machine_shifts SET sinter_end=? WHERE id=?", ((base + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"), busy["id"]))
            elif action == "prelease" and busy:
                keys = json.loads(busy["keys"] or "[]")
                good = [k for k in request.form.getlist(f"ok_{busy['id']}") if k in keys]
                miss = [k for k in keys if k not in good]
                ok, fail = release_keys(good, printing=True)
                ex("UPDATE machine_shifts SET status='done', keys=?, left_keys=?, out_by=?, out_at=datetime('now') WHERE id=?",
                   (json.dumps(good), json.dumps(miss), g.user["id"], busy["id"]))
                for k in miss:
                    if key_case(k):
                        log_event(key_case(k), f"Neprintat pe {pm['name']} (print {busy['slot_at'][11:]}) · înapoi la coadă")
                msg = f"✓ Eliberate de pe {pm['name']}: {ok}."
                if miss:
                    msg += f" Neprintate: {len(miss)} — s-au întors primele în coadă, marcate roșu."
                flash(msg, "ok")
                if fail:
                    flash("Nu s-au putut preda: " + ", ".join(fail[:8]) + ". Deschide cazul ca să vezi de ce.", "error")
            return redirect(url_for("cam_batches", m="Printare"))
        elif action == "done":
            ok, fail = release_keys(request.form.getlist("sel"), printing=(mat == "Printare" and bool(printers())))
            if ok:
                flash(f"✓ Eliberate: {ok} {'lucrare' if ok == 1 else 'lucrări'}.", "ok")
            if fail:
                flash("Nu s-au putut preda: " + ", ".join(fail[:8]) + ". Deschide cazul ca să vezi de ce.", "error")
        return redirect(url_for("cam_batches", m=mat))
    rows = batch_rows()
    counts = {m: 0 for m in CAM_MATERIALS}
    fixes = {m: 0 for m in CAM_MATERIALS}
    for r in rows:
        for m in r["materials"]:
            m = m if m in counts else "Altele"
            if r["defect"]:
                fixes[m] += 1
            else:
                counts[m] += 1
    tabs = [m for m in CAM_MATERIALS if m != "Altele" or counts["Altele"] or fixes["Altele"]]
    mat = request.args.get("m") if request.args.get("m") in tabs else next((m for m in tabs if counts[m]), tabs[0])
    sel = [r for r in rows if mat in r["materials"] or (mat == "Altele" and not set(r["materials"]) & set(CAM_MATERIALS[:-1]))]
    groups = {}
    for r in sel:
        groups.setdefault(r["client"], []).append(r)
    today = today_local()
    prod = cam_production(today.isoformat(), date.fromordinal(today.toordinal() + 1).isoformat())
    done_today = sum(w["cam_qty"] + w["lab_qty"] for w in prod.values() if w["material"] == mat)
    fix_today = sum(w["defects"] for w in prod.values() if w["material"] == mat)
    m = machine_for(mat)
    board = machine_board(m, sel) if m else None
    pboard = printer_board(sel) if mat == "Printare" and printers() else None
    return render_template("cam_batches.html", tabs=tabs, counts=counts, fixes=fixes, mat=mat, groups=groups,
                           done_today=done_today, fix_today=fix_today, left=counts[mat], board=board, pboard=pboard)


@app.route("/rapoarte/productie-cam")
@perm_required("reports")
def cam_report():
    today = today_local()
    month = request.args.get("luna") or today.strftime("%Y-%m")
    try:
        y, m = (int(x) for x in month.split("-"))
        start = date(y, m, 1)
    except ValueError:
        start = today.replace(day=1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    mat = request.args.get("material", "")
    svc = cam_production(start.isoformat(), end.isoformat())
    rows = [w for w in svc.values() if w["cam_qty"] or w["lab_qty"] or w["defects"]]
    if mat:
        rows = [w for w in rows if w["material"] == mat]
    order = {m: i for i, m in enumerate(CAM_MATERIALS)}
    rows.sort(key=lambda w: (order.get(w["material"], 99), w["pos"], w["name"]))
    billed, internal = {}, {}
    for w in rows:
        for cur, v in w["billed"].items():
            billed[cur] = billed.get(cur, 0) + v
        internal[w["currency"]] = internal.get(w["currency"], 0) + w["internal"]
    months = []
    d = today.replace(day=1)
    for _ in range(12):
        months.append(d.strftime("%Y-%m"))
        d = (d - timedelta(days=1)).replace(day=1)
    return render_template("cam_report.html", rows=rows, month=start.strftime("%Y-%m"), months=months, mat=mat,
                           billed=billed, internal=internal, defects=sum(w["defects"] for w in rows))


@app.route("/admin/corespondente-cam", methods=["GET", "POST"])
@perm_required("price_list")
def cam_mapping():
    labs = cat_sorted(q("SELECT * FROM work_types WHERE division='lab' AND deleted=0 ORDER BY category, pos, id"), "lab")
    cams = cat_sorted(q("SELECT id, name, material, category, pos FROM work_types WHERE division='cam' AND deleted=0 ORDER BY category, pos, id"), "cam")
    if request.method == "POST":
        f = request.form
        cam_ids = {w["id"] for w in cams}
        for w in labs:
            ex("DELETE FROM cam_map WHERE lab_wt_id=?", (w["id"],))
            for k in (1, 2):
                v = f.get(f"map{k}_{w['id']}", "")
                mode = f.get(f"qty{k}_{w['id']}", "elem")
                if v.isdigit() and int(v) in cam_ids:
                    ex("INSERT INTO cam_map (lab_wt_id, cam_wt_id, qty, pos) VALUES (?,?,?,?)",
                       (w["id"], int(v), mode if mode in CAM_QTY else "elem", k))
        flash("Corespondențele au fost salvate.", "ok")
        return redirect(url_for("cam_mapping"))
    maps = {}
    for r in q("SELECT * FROM cam_map ORDER BY lab_wt_id, pos, id"):
        maps.setdefault(r["lab_wt_id"], []).append(r)
    groups = {}
    for w in labs:
        groups.setdefault(w["category"] or "Altele", []).append(w)
    return render_template("admin/cam_mapping.html", groups=groups, cams=cams, maps=maps, CAM_QTY=CAM_QTY)


# ---------------------------------------------------------------- Comenzi primite pe email (Gmail → 1LAB CAM)
import gmailimport
import filelinks
import gdrive


def drive_token():
    """Tokenul Google Drive al laboratorului (doar citire), dacă administratorul a conectat Drive-ul."""
    cid, sec, rt = meta_get("gdrive_client_id"), meta_get("gdrive_client_secret"), meta_get("gdrive_refresh")
    if not (cid and sec and rt):
        return None
    try:
        return gdrive.access_token(cid, sec, rt)
    except Exception as e:
        meta_set("gdrive_error", str(e)[:200])
        return None


filelinks.DRIVE_TOKEN = drive_token


def gdrive_redirect_uri():
    base = "https://1lab.md" if os.environ.get("VERCEL_ENV") == "production" else request.host_url.rstrip("/")
    return base + "/google-drive/callback"


@app.route("/google-drive/conectare")
@login_required
def gdrive_connect():
    if g.user["role"] != "admin":
        abort(403)
    cid = meta_get("gdrive_client_id")
    if not cid:
        flash("Pune întâi Client ID și Client secret.", "error")
        return redirect(url_for("cam_inbox"))
    session["gdrive_state"] = secrets.token_urlsafe(16)
    return redirect(gdrive.auth_url(cid, gdrive_redirect_uri(), session["gdrive_state"]))


@app.route("/google-drive/callback")
@login_required
def gdrive_callback():
    if g.user["role"] != "admin":
        abort(403)
    if request.args.get("error"):
        flash("Google: conectarea a fost anulată (" + request.args.get("error", "")[:60] + ").", "error")
        return redirect(url_for("cam_inbox"))
    if not request.args.get("state") or request.args.get("state") != session.pop("gdrive_state", None):
        flash("Conectarea a expirat. Încearcă din nou.", "error")
        return redirect(url_for("cam_inbox"))
    try:
        d = gdrive.exchange(request.args.get("code", ""), meta_get("gdrive_client_id"), meta_get("gdrive_client_secret"), gdrive_redirect_uri())
        if not d.get("refresh_token"):
            raise ValueError("Google nu a dat acces permanent; deconectează 1lab din contul Google și încearcă din nou")
        meta_set("gdrive_refresh", d["refresh_token"])
        meta_set("gdrive_error", "")
        email = ""
        try:
            email = gdrive.account_email(d["access_token"])
        except Exception:
            pass
        meta_set("gdrive_email", email)
        flash(f"Google Drive conectat{(' (' + email + ')') if email else ''}. 1lab deschide acum și fișierele private din acest Drive.", "ok")
    except ValueError as e:
        flash("Google Drive nu s-a conectat: " + str(e)[:200], "error")
    return redirect(url_for("cam_inbox"))

GMAIL_DEFAULT = "untiladentlab@gmail.com"


def meta_get(k, default=""):
    r = q("SELECT v FROM app_meta WHERE k=?", (k,), one=True)
    return r["v"] if r else default


def meta_set(k, v):
    if q("SELECT 1 FROM app_meta WHERE k=?", (k,), one=True):
        ex("UPDATE app_meta SET v=? WHERE k=?", (v, k))
    else:
        ex("INSERT INTO app_meta (k, v) VALUES (?, ?)", (k, v))


def gmail_creds():
    user = os.environ.get("GMAIL_USER") or meta_get("gmail_user", GMAIL_DEFAULT)
    pw = os.environ.get("GMAIL_APP_PASSWORD") or meta_get("gmail_pass")
    return user, (pw or "").replace(" ", "")


def gmail_sync(force=False, budget=7.0):
    """Aduce emailurile noi cu lucrări. Rulează cel mult o dată la 2 minute (sau imediat cu force),
    pornit de pagina „Comenzi primite” și de ecranul TV de la CAM."""
    user, pw = gmail_creds()
    if not pw:
        return None
    now = time.time()
    last = float(meta_get("gmail_last", "0") or 0)
    lock = float(meta_get("gmail_lock", "0") or 0)
    if (not force and now - last < 120) or now - lock < 60:
        return None
    # lacăt atomic: dacă două cereri pornesc deodată, doar una citește Gmail (altfel același email se importa de 2 ori)
    if meta_get("gmail_lock", None) is None:
        meta_set("gmail_lock", "0")
    db = get_db()
    cur = db.execute("UPDATE app_meta SET v=? WHERE k='gmail_lock' AND CAST(v AS REAL) < ?", (str(now), now - 60))
    db.commit()
    if cur.rowcount != 1:
        return None
    since = meta_get("gmail_since") or (today_local() - timedelta(days=2)).strftime("%Y/%m/%d")
    if not meta_get("gmail_since"):
        meta_set("gmail_since", since)

    def known(mid):
        return bool(q("SELECT 1 FROM inbox_mail WHERE msg_id=?", (mid,), one=True))

    def save(m):
        if m["msg_id"] and known(m["msg_id"]):
            return
        mid = ex("""INSERT INTO inbox_mail (msg_id, from_email, from_name, subject, body, links, received_at)
                    VALUES (?,?,?,?,?,?,?)""", (m["msg_id"], m["from_email"], m["from_name"][:200], m["subject"][:300],
                                                m["body"], "\n".join(m["links"]), m["received_at"]))
        folder = upload_dir("inbox")
        os.makedirs(folder, exist_ok=True)
        for fn, data in m["files"]:
            stored = uuid.uuid4().hex + os.path.splitext(fn)[1].lower()
            path = os.path.join(folder, stored)
            with open(path, "wb") as fh:
                fh.write(data)
            storage.push_file("inbox", stored, path)
            ex("INSERT INTO inbox_files (mail_id, filename, stored_name, size) VALUES (?,?,?,?)", (mid, fn[:200], stored, len(data)))

    try:
        gmailimport.FAILED.clear()
        got, left = gmailimport.fetch(user, pw, since, known, save, budget=budget, limit=25)
        if gmailimport.FAILED:
            app.logger.error("gmail: emailuri neimportate: %s", gmailimport.FAILED)
            meta_set("gmail_error", f"{now_local().strftime('%d.%m %H:%M')} · {len(gmailimport.FAILED)} email(uri) nu s-au putut importa: {gmailimport.FAILED[0][:160]}")
        else:
            meta_set("gmail_error", "")
        return dict(n=len(got), left=left)
    except Exception as e:   # parolă greșită, IMAP indisponibil etc.: se arată în pagină
        app.logger.error("gmail sync: %s", e)
        meta_set("gmail_error", f"{now_local().strftime('%d.%m %H:%M')} · {str(e)[:200]}")
        return dict(error=str(e))
    finally:
        meta_set("gmail_last", str(time.time()))
        meta_set("gmail_lock", "0")


def _cam_by(cams, *must, nots=()):
    return _cam_find(cams, *must, nots=nots)


def guess_order(subject, body, filenames):
    """Propunerea pentru recepție din textul emailului: servicii CAM, cantități, culoare, termen, referință."""
    text = f"{subject}\n{body}\n{' '.join(filenames)}".lower()
    cams = q("SELECT id, name, unit FROM work_types WHERE division='cam' AND deleted=0 AND active=1 ORDER BY pos, id")
    num = lambda pat: (lambda m: int(m.group(1)) if m else None)(re.search(pat, text))
    n_el = num(r"(\d{1,2})\s*(?:el\b|el\.|elem|elemente|unit|unități|buc|x\b|dinți|dinti)") or num(r"[x×]\s*(\d{1,2})\b")
    n_pl = num(r"(\d{1,2})\s*(?:platform|implant|ti-?base|multi-?unit)")
    items = []
    if re.search(r"zirc|\bzr\b", text):
        if re.search(r"multi\s*layer|\bml\b|full", text):
            wid = _cam_by(cams, "multilayer", "full") or _cam_by(cams, "multilayer")
        elif re.search(r"carcas|\bst\b|stratif", text):
            wid = _cam_by(cams, "carcas st", nots=("stabilizator",)) or _cam_by(cams, "zirconiu", "cap")
        else:
            wid = _cam_by(cams, "multilayer", "full") or _cam_by(cams, "multilayer")
        items.append((wid, n_el or 1))
    if "pmma" in text and "gutier" not in text:
        items.append((_cam_by(cams, "pmma", nots=("gutier",)), n_el or 1))
    if "titan" in text or re.search(r"\bti\b", text):
        if "abutment" in text or "bont" in text:
            items.append((_cam_by(cams, "abutment"), n_el or 1))
        else:
            items.append((_cam_by(cams, "titan", "bar"), n_pl or 1))
    if re.search(r"cr-?co|sinter|metal|schelet", text):
        if "schelet" in text:
            side = "inferioar" if re.search(r"inf|mandib", text) else "superioar"
            items.append((_cam_by(cams, "scheletat", side, "neprelucr"), 1))
        elif re.search(r"\bbar", text):
            items.append((_cam_by(cams, "bară simplă") or _cam_by(cams, "bar", "cr-co"), 1))
        elif "neprelucr" in text:
            items.append((_cam_by(cams, "sinterizat", "neprelucr"), n_el or 1))
        else:
            items.append((_cam_by(cams, "sinterizat", "prelucrat", nots=("neprelucr",)), n_el or 1))
    if re.search(r"model|print", text):
        items.append((_cam_by(cams, "model printat") or _cam_by(cams, "model"), 1))
    if "gutier" in text:
        items.append((_cam_by(cams, "gutier"), 1))
    items = [(w, q_) for w, q_ in items if w]
    sh = re.search(r"\b(bl[1-4]|[a-d][1-4](?:[.,]5)?)\b", text)
    due = None
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", f"{subject}\n{body}")
    if m:
        try:
            y = int(m.group(3)) if m.group(3) else today_local().year
            y = y + 2000 if y < 100 else y
            d = date(y, int(m.group(2)), int(m.group(1)))
            if not m.group(3) and d < today_local():
                d = date(y + 1, d.month, d.day)
            if 0 <= (d - today_local()).days <= 60:
                due = d.isoformat()
        except ValueError:
            pass
    ref = re.sub(r"^\s*((re|fw|fwd|tr)\s*:\s*)+", "", subject or "", flags=re.I).strip()[:80]
    return dict(items=items, shade=sh.group(1).upper().replace(",", ".") if sh else "", due=due, ref=ref)


def inbox_client(from_email, division="cam"):
    """Clientul unei părți (1LAB / 1LAB CAM) după adresa de email a expeditorului (contul lui sau emailul din CRM)."""
    if not from_email:
        return None
    u = q("SELECT id FROM users WHERE lower(email)=? AND role='doctor' AND division=? AND active=1",
          (from_email.lower(), division), one=True)
    if u:
        return u["id"]
    c = q("SELECT id FROM clinics WHERE division=? AND lower(emails) LIKE ?", (division, f"%{from_email.lower()}%"), one=True)
    if c:
        u = q("SELECT id FROM users WHERE clinic_id=? AND role='doctor' AND active=1 ORDER BY id LIMIT 1", (c["id"],), one=True)
        return u["id"] if u else None
    return None


def inbox_guess_div(from_email, clients):
    """Partea propusă pentru un email: unde e clientul; dacă e în ambele, unde a trimis ultima dată."""
    have = [d for d in ("lab", "cam") if clients.get(d)]
    if len(have) == 1:
        return have[0]
    if len(have) == 2:
        last = q("""SELECT c.division FROM inbox_mail m JOIN cases c ON c.id=m.case_id
                    WHERE lower(m.from_email)=? ORDER BY m.id DESC LIMIT 1""", ((from_email or "").lower(),), one=True)
        return last["division"] if last else "cam"
    return ""


@app.route("/cam/comenzi-primite", methods=["GET", "POST"])
@perm_required("case_create")
def cam_inbox():
    if request.method == "POST" and request.form.get("action") == "sync":
        r = gmail_sync(force=True)
        if r is None:
            flash("Gmail nu e conectat încă. Pune parola de aplicație mai jos." if not gmail_creds()[1] else "Se verifică deja; încearcă peste un minut.", "error")
        elif r.get("error"):
            flash("Nu m-am putut conecta la Gmail: " + r["error"][:160], "error")
        else:
            flash(f"Verificat. {r['n']} {'comandă nouă' if r['n'] == 1 else 'comenzi noi'}." + (f" Mai sunt {r['left']} de citit; apasă din nou." if r["left"] else ""), "ok")
        return redirect(url_for("cam_inbox"))
    if request.method == "POST" and request.form.get("action") == "gdrive":
        if g.user["role"] != "admin":
            abort(403)
        if request.form.get("disconnect"):
            for k in ("gdrive_refresh", "gdrive_email", "gdrive_error"):
                meta_set(k, "")
            flash("Google Drive a fost deconectat.", "ok")
            return redirect(url_for("cam_inbox"))
        cid = request.form.get("client_id", "").strip()
        sec = request.form.get("client_secret", "").strip()
        if cid and sec:
            meta_set("gdrive_client_id", cid)
            meta_set("gdrive_client_secret", sec)
            return redirect(url_for("gdrive_connect"))
        flash("Completează Client ID și Client secret.", "error")
        return redirect(url_for("cam_inbox"))
    if request.method == "POST" and request.form.get("action") == "gmail":
        if g.user["role"] != "admin":
            abort(403)
        pw = request.form.get("gmail_pass", "").replace(" ", "")
        meta_set("gmail_user", request.form.get("gmail_user", GMAIL_DEFAULT).strip() or GMAIL_DEFAULT)
        if request.form.get("disconnect"):
            meta_set("gmail_pass", "")
            flash("Gmail a fost deconectat.", "ok")
        elif pw:
            meta_set("gmail_pass", pw)
            meta_set("gmail_last", "0")
            r = gmail_sync(force=True)
            if r and r.get("error"):
                flash("Parola a fost salvată, dar conexiunea a eșuat: " + r["error"][:160], "error")
            else:
                flash("Gmail conectat. Emailurile cu lucrări din ultimele 2 zile și de acum încolo apar aici.", "ok")
        return redirect(url_for("cam_inbox"))
    tab = request.args.get("t", "nou")
    rows = q("""SELECT m.*, c.code AS case_code, u.name AS handled_name FROM inbox_mail m
                LEFT JOIN cases c ON c.id=m.case_id LEFT JOIN users u ON u.id=m.handled_by
                WHERE m.status=? ORDER BY m.received_at DESC, m.id DESC LIMIT 200""", ("nou" if tab == "nou" else tab,))
    files = {}
    for f in q(f"SELECT * FROM inbox_files WHERE mail_id IN ({','.join(str(r['id']) for r in rows) or '0'}) ORDER BY id"):
        files.setdefault(f["mail_id"], []).append(f)
    counts = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) AS n FROM inbox_mail GROUP BY status")}
    user, pw = gmail_creds()
    last = float(meta_get("gmail_last", "0") or 0)
    # Cardul Google Drive e ascuns (decizia proprietarului, 11.12.2026); se reactivează cu GDRIVE_UI=1
    gd = dict(on=bool(meta_get("gdrive_refresh")), email=meta_get("gdrive_email"), err=meta_get("gdrive_error"),
              keys=bool(meta_get("gdrive_client_id")), uri=gdrive_redirect_uri()) \
        if g.user["role"] == "admin" and os.environ.get("GDRIVE_UI") == "1" else None
    return render_template("cam_inbox.html", rows=rows, files=files, tab=tab, counts=counts, gmail_user=user, connected=bool(pw), gd=gd,
                           gmail_error=meta_get("gmail_error"), last=datetime.fromtimestamp(last).strftime("%d.%m %H:%M") if last else "")


@app.route("/cam/comenzi-primite/sincronizare", methods=["POST"])
@perm_required("case_create")
def cam_inbox_sync():
    """Pagina cheamă asta în buclă cât timp mai sunt emailuri de citit (fiecare cerere citește cât încape în câteva secunde)."""
    r = gmail_sync(force=True, budget=8.0) or {}
    return jsonify(n=r.get("n", 0), left=r.get("left", 0), error=r.get("error", ""), busy=not r,
                   total=q("SELECT COUNT(*) AS n FROM inbox_mail WHERE status='nou'", one=True)["n"])


def _inbox_create_case(m, files, f, div, doctor_id, patient, items, mail_id):
    teeth = normalize_teeth(f.get("teeth", "")) if div == "lab" else ""
    code = next_case_code(div)
    urgent = 1 if f.get("urgent") else 0
    notes = filelinks.strip_links(f.get("notes", ""))
    links_json = json.dumps(filelinks.items_from(m["body"], (m["links"] or "").split("\n")), ensure_ascii=False)
    case_id = ex("""INSERT INTO cases (code, doctor_id, patient_code, work_type_id, teeth, shade, quantity, due_date, notes,
                    price_total, variant, currency, stage, work_summary, urgent, due_time, division, created_by)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'nou',?,?,?,?,?)""",
                 (code, doctor_id, patient if div == "lab" else f.get("ref", "").strip()[:80], items[0]["wt"]["id"], teeth,
                  f.get("shade", "").strip()[:40], sum(it["qty"] for it in items), f.get("due_date") or None, notes,
                  round(sum(it["price"] for it in items), 2), items[0]["variant"], items[0]["wt"]["currency"],
                  items_summary(items), urgent, clean_time(f.get("due_time")) if f.get("due_date") else "", div, g.user["id"]))
    ex("UPDATE inbox_mail SET case_id=? WHERE id=?", (case_id, mail_id))   # un al doilea click duce direct la acest caz
    for pos, it in enumerate(items):
        ex("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency)
              VALUES (?,?,?,?,?,?,?,?)""", (case_id, pos, it["wt"]["id"], teeth if pos == 0 else "", it["qty"],
                                            it["variant"], it["price"], it["wt"]["currency"]))
    log_event(case_id, f"Caz înregistrat din email de {g.user['name']} ({m['from_email']}): {m['subject'][:80]}")
    n = inbox_files_to_case(files, case_id)
    # link-urile deja descărcate pentru vizualizare au intrat în caz ca fișiere: nu mai trebuie importate
    got = {x["link_url"]: x["filename"] for x in files if x["link_url"]}
    if got:
        lk = json.loads(links_json)
        for it in lk:
            if it["url"] in got:
                fr = q("SELECT id FROM files WHERE case_id=? AND filename=? ORDER BY id DESC LIMIT 1", (case_id, got[it["url"]]), one=True)
                if fr:
                    it.update(file_id=fr["id"], name=got[it["url"]])
        links_json = json.dumps(lk, ensure_ascii=False)
    ex("UPDATE cases SET links=? WHERE id=?", (links_json, case_id))
    if n:
        log_event(case_id, f"Încărcate {n} fișiere din email")
    if n and div == "lab" and has_scan_models(case_id):
        skip_model_steps(case_id)
    ex("UPDATE inbox_mail SET status='preluat', case_id=?, handled_by=? WHERE id=?", (case_id, g.user["id"], mail_id))
    flash(f"Cazul {code} a fost creat și dat în lucru în {DIVISIONS[div]['name']}.", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


@app.route("/cam/comenzi-primite/<int:mail_id>", methods=["GET", "POST"])
@perm_required("case_create")
def cam_inbox_item(mail_id):
    m = q("SELECT * FROM inbox_mail WHERE id=?", (mail_id,), one=True) or abort(404)
    files = q("SELECT * FROM inbox_files WHERE mail_id=? ORDER BY id", (mail_id,))
    if request.method == "POST":
        f = request.form
        act = f.get("action")
        if act in ("ignore", "restore"):
            ex("UPDATE inbox_mail SET status=?, handled_by=? WHERE id=?", ("respins" if act == "ignore" else "nou", g.user["id"], mail_id))
            flash("Emailul a fost mutat la „Nu sunt comenzi”." if act == "ignore" else "Emailul e din nou în lista de verificat.", "ok")
            return redirect(url_for("cam_inbox"))
        if act == "attach":
            cid = q("SELECT id FROM cases WHERE code=?", (f.get("code", "").strip().upper(),), one=True)
            if not cid:
                flash("Nu am găsit cazul cu acest cod.", "error")
                return redirect(url_for("cam_inbox_item", mail_id=mail_id))
            n = inbox_files_to_case(files, cid["id"])
            ex("UPDATE inbox_mail SET status='preluat', case_id=?, handled_by=? WHERE id=?", (cid["id"], g.user["id"], mail_id))
            log_event(cid["id"], f"Fișiere adăugate din email ({n}): {m['subject'][:80]}")
            flash(f"Fișierele au fost adăugate la cazul {f.get('code').upper()}.", "ok")
            return redirect(url_for("case_detail", case_id=cid["id"]))
        if act == "create":
            div = f.get("div") if f.get("div") in ("lab", "cam") else ""
            if not div:
                flash("Alege unde intră lucrarea: 1LAB sau 1LAB CAM.", "error")
                return redirect(url_for("cam_inbox_item", mail_id=mail_id))
            if div not in user_divs():
                abort(403)
            doctor_id = f.get(f"doctor_{div}", type=int)
            if not doctor_id or not q("SELECT 1 FROM users WHERE id=? AND role='doctor' AND division=?", (doctor_id, div), one=True):
                flash("Alege clientul." if div == "lab" else "Alege laboratorul și tehnicianul.", "error")
                return redirect(url_for("cam_inbox_item", mail_id=mail_id))
            patient = name_case(f.get("patient", ""))[:80]
            if div == "lab" and not patient:
                flash("Scrie numele pacientului.", "error")
                return redirect(url_for("cam_inbox_item", mail_id=mail_id))
            variant = "stl" if div == "cam" or f.get("variant") == "stl" else "cad"
            its = []
            for k in range(1, 7):
                wid, qty = f.get(f"{div}_wt{k}", type=int), f.get(f"{div}_qty{k}", type=float) or 0
                if wid and qty > 0 and q("SELECT 1 FROM work_types WHERE id=? AND division=?", (wid, div), one=True):
                    its.append({"work_type_id": wid, "variant": variant, "qty": int(qty) if float(qty).is_integer() else qty, "teeth": []})
            items, err = parse_items(json.dumps(its), doctor_id)
            if err or not items:
                flash(err or "Adaugă cel puțin o lucrare.", "error")
                return redirect(url_for("cam_inbox_item", mail_id=mail_id))
            # o comandă din email se dă în lucru o singură dată, chiar dacă butonul e apăsat de mai multe ori
            db = get_db()
            cur = db.execute("UPDATE inbox_mail SET status='lucru', handled_by=? WHERE id=? AND status NOT IN ('preluat','lucru')",
                             (g.user["id"], mail_id))
            db.commit()
            if cur.rowcount != 1:
                done = q("SELECT case_id FROM inbox_mail WHERE id=?", (mail_id,), one=True)
                if done and done["case_id"]:
                    flash("Comanda aceasta a fost deja dată în lucru — iată cazul.", "ok")
                    return redirect(url_for("case_detail", case_id=done["case_id"]))
                flash("Comanda se înregistrează deja (a fost apăsat de două ori). Verifică lista de cazuri peste câteva secunde.", "ok")
                return redirect(url_for("cam_inbox"))
            try:
                return _inbox_create_case(m, files, f, div, doctor_id, patient, items, mail_id)
            except Exception:
                ex("UPDATE inbox_mail SET status=? WHERE id=? AND status='lucru'", (m["status"], mail_id))
                raise
    guess = guess_order(m["subject"], m["body"], [x["filename"] for x in files])
    divs = [d for d in ("lab", "cam") if d in user_divs()]
    P = {}
    for dv in divs:
        doctors = q("""SELECT u.id, u.name, COALESCE(NULLIF(u.clinic,''), u.name) AS clinic FROM users u
                       WHERE u.role='doctor' AND u.division=? AND u.active=1 ORDER BY clinic, u.name""", (dv,))
        wts = cat_sorted(q("""SELECT id, name, unit, price, price_cad, currency, category, pos FROM work_types
                   WHERE division=? AND deleted=0 AND active=1 ORDER BY category, pos, id""", (dv,)), dv)
        ids = {w["id"] for w in wts}
        dprices = {}
        for d in doctors:
            cp = client_prices(d["id"])
            dprices[str(d["id"])] = {str(w): {"stl": cp[w]["price"], "cad": cp[w]["price_cad"] if cp[w]["price_cad"] is not None else cp[w]["price"]}
                                     for w in ids if w in cp}
        P[dv] = dict(doctors=doctors, wts=wts, dprices=dprices, client=inbox_client(m["from_email"], dv))
    guess_div = inbox_guess_div(m["from_email"], {d: P[d]["client"] for d in divs})
    other = None  # expeditorul e client al laboratorului la care utilizatorul nu are acces
    if len(divs) == 1:
        guess_div = divs[0]
        od = "lab" if divs[0] == "cam" else "cam"
        if not P[divs[0]]["client"] and inbox_client(m["from_email"], od):
            other = od
    return render_template("cam_inbox_item.html", m=m, files=files, guess=guess, P=P, divs=divs, guess_div=guess_div, other=other,
                           models=[x for x in files if os.path.splitext(x["filename"])[1].lower() in (".stl", ".ply", ".obj")],
                           tex_files=[x for x in files if os.path.splitext(x["filename"])[1].lower() in (".mtl", ".jpg", ".jpeg", ".png")])


@app.route("/cazuri/<int:case_id>/link-import", methods=["POST"])
@login_required
def case_link_import(case_id):
    """Descarcă în caz un fișier dintr-un link public (Google Drive, Dropbox) — câte unul pe cerere."""
    c = get_case_or_404(case_id)
    if not is_lab():
        abort(403)
    links = filelinks.load(c["links"])
    i = request.form.get("i", type=int)
    if i is None or not (0 <= i < len(links)):
        abort(400)
    it = links[i]
    if it.get("file_id"):
        return jsonify(ok=True, name=it.get("name", ""), already=True)
    folder = upload_dir(case_id)
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, uuid.uuid4().hex + ".part")
    fallback = it.get("label") or "fisier"
    if not os.path.splitext(fallback)[1]:
        fallback += ".stl"
    try:
        name, size = filelinks.download(it["url"], tmp, fallback)
    except ValueError as e:
        it["err"] = str(e)
        ex("UPDATE cases SET links=? WHERE id=?", (json.dumps(links, ensure_ascii=False), case_id))
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify(ok=False, err=str(e))
    name = os.path.basename(name).strip() or fallback
    stored = uuid.uuid4().hex + os.path.splitext(name)[1].lower()
    path = os.path.join(folder, stored)
    os.replace(tmp, path)
    storage.push_file(case_id, stored, path)
    fid = ex("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
             (case_id, g.user["id"], "scan", name, stored, size))
    it.update(file_id=fid, name=name)
    it.pop("err", None)
    ex("UPDATE cases SET links=? WHERE id=?", (json.dumps(links, ensure_ascii=False), case_id))
    log_event(case_id, f"Importat din {it.get('src', 'link')}: {name}")
    return jsonify(ok=True, name=name)


def inbox_files_to_case(files, case_id):
    folder = upload_dir(case_id)
    os.makedirs(folder, exist_ok=True)
    n = 0
    for x in files:
        src = os.path.join(upload_dir("inbox"), x["stored_name"])
        if not storage.ensure_local_file("inbox", x["stored_name"], src):
            continue
        stored = uuid.uuid4().hex + os.path.splitext(x["filename"])[1].lower()
        dst = os.path.join(folder, stored)
        with open(src, "rb") as a, open(dst, "wb") as b:
            b.write(a.read())
        storage.push_file(case_id, stored, dst)
        ex("INSERT INTO files (case_id, uploader_id, kind, filename, stored_name, size) VALUES (?,?,?,?,?,?)",
           (case_id, g.user["id"], "scan", x["filename"], stored, os.path.getsize(dst)))
        n += 1
    return n


# ---------------------------------------------------------------- Ștergerea cazurilor
# Administratorii secundari doar cer ștergerea; doar proprietarul șterge definitiv (cu „STERG”).
def purge_case(case_id):
    for f in q("SELECT stored_name FROM files WHERE case_id=?", (case_id,)):
        try:
            storage.delete_file(case_id, f["stored_name"])
        except Exception:
            pass
        try:
            os.remove(os.path.join(upload_dir(case_id), f["stored_name"]))
        except OSError:
            pass
    for sql in ("DELETE FROM tech_work WHERE case_id=?", "DELETE FROM step_done WHERE case_id=?",
                "DELETE FROM step_taken WHERE case_id=?", "DELETE FROM step_redo WHERE case_id=?",
                "DELETE FROM case_reopens WHERE case_id=?", "DELETE FROM cam_defects WHERE case_id=?",
                "DELETE FROM comments WHERE case_id=?", "DELETE FROM files WHERE case_id=?",
                "DELETE FROM events WHERE case_id=?", "DELETE FROM notif_log WHERE case_id=?",
                "UPDATE stock_moves SET case_id=NULL WHERE case_id=?", "UPDATE inbox_mail SET case_id=NULL WHERE case_id=?",
                "DELETE FROM case_items WHERE case_id=?", "DELETE FROM cases WHERE id=?"):
        try:
            ex(sql, (case_id,))
        except Exception:
            get_db().rollback()


@app.route("/cazuri/<int:case_id>/stergere", methods=["POST"])
@login_required
def case_deletion(case_id):
    c = get_case_or_404(case_id)
    act, me = request.form.get("action"), g.user
    back = request.form.get("next") or url_for("case_detail", case_id=case_id)
    if not back.startswith("/"):
        back = url_for("case_detail", case_id=case_id)
    if me["role"] != "admin":
        abort(403)
    if act == "request" and not is_owner():
        reason = request.form.get("reason", "").strip()[:300]
        if not reason:
            flash("Scrie motivul pentru care ceri ștergerea.", "error")
            return redirect(back)
        ex("UPDATE cases SET del_req_by=?, del_req_reason=?, del_req_at=datetime('now') WHERE id=?",
           (me["id"], reason, case_id))
        log_event(case_id, f"Ștergere solicitată: {reason}")
        flash("Cererea de ștergere a fost trimisă proprietarului.", "ok")
        return redirect(back)
    if act == "cancel" and c["del_req_by"] and (is_owner() or c["del_req_by"] == me["id"]):
        ex("UPDATE cases SET del_req_by=NULL, del_req_reason='', del_req_at=NULL WHERE id=?", (case_id,))
        log_event(case_id, "Cererea de ștergere a fost respinsă" if is_owner() else "Cererea de ștergere a fost anulată")
        flash("Cererea de ștergere a fost " + ("respinsă." if is_owner() else "anulată."), "ok")
        return redirect(back)
    if act == "delete" and is_owner():
        if request.form.get("confirm", "").strip().upper() != "STERG":
            flash("Ștergerea nu s-a făcut: trebuie scris STERG.", "error")
            return redirect(back)
        code = c["code"]
        purge_case(case_id)
        flash(f"Cazul {code} a fost șters definitiv.", "ok")
        nxt = request.form.get("after") or ""
        return redirect(nxt if nxt.startswith("/") else url_for("cases"))
    abort(403)


@app.route("/cazuri/<int:case_id>/cerere-modificare", methods=["POST"])
@login_required
def case_edit_request(case_id):
    """Tehnicianul cere corectarea cazului (ex. lucrare greșită); administratorii o văd și editează cazul."""
    if not is_lab():
        abort(403)
    c = get_case_or_404(case_id)
    act = request.form.get("action")
    if act == "request":
        note = request.form.get("note", "").strip()[:500]
        if not note:
            flash("Scrie ce trebuie corectat.", "error")
            return redirect(url_for("case_detail", case_id=case_id))
        ex("UPDATE cases SET edit_req_by=?, edit_req_note=?, edit_req_at=datetime('now') WHERE id=?", (g.user["id"], note, case_id))
        log_event(case_id, f"Modificare solicitată: {note}")
        flash("Cererea a fost trimisă administratorilor.", "ok")
    elif act == "cancel" and c["edit_req_by"] and (can_edit_case() or c["edit_req_by"] == g.user["id"]):
        ex("UPDATE cases SET edit_req_by=NULL, edit_req_note='', edit_req_at=NULL WHERE id=?", (case_id,))
        log_event(case_id, "Cererea de modificare a fost respinsă" if can_edit_case() and c["edit_req_by"] != g.user["id"]
                  else "Cererea de modificare a fost anulată")
        flash("Cererea de modificare a fost închisă.", "ok")
    else:
        abort(403)
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") else url_for("case_detail", case_id=case_id))


@app.route("/admin/cereri-modificare")
@login_required
def case_edit_requests():
    if not can_edit_case():
        abort(403)
    rows = q("""SELECT c.id, c.code, c.patient_code, c.status, c.edit_req_note, c.edit_req_at,
                       COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name, d.name AS doctor_name, d.clinic AS clinic,
                       r.name AS req_name
                FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN work_types w ON w.id=c.work_type_id
                LEFT JOIN users r ON r.id=c.edit_req_by
                WHERE c.edit_req_by IS NOT NULL ORDER BY c.edit_req_at""")
    return render_template("case_edit_requests.html", rows=rows)


@app.context_processor
def inject_edit_requests():
    if g.get("user") is None or not can_edit_case():
        return {}
    return dict(edit_req_n=header_counts()["edit_req"])


@app.route("/admin/cereri-stergere")
@login_required
def case_delete_requests():
    if not is_owner():
        abort(403)
    rows = q("""SELECT c.id, c.code, c.patient_code, c.status, c.division, c.del_req_reason, c.del_req_at,
                       COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name, d.name AS doctor_name, d.clinic AS clinic,
                       r.name AS req_name
                FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN work_types w ON w.id=c.work_type_id
                LEFT JOIN users r ON r.id=c.del_req_by
                WHERE c.del_req_by IS NOT NULL ORDER BY c.del_req_at""")
    return render_template("case_delete_requests.html", rows=rows)


@app.context_processor
def inject_del_requests():
    if g.get("user") is None or not is_owner():
        return {}
    return dict(del_req_n=header_counts()["del_req"])


@app.route("/cam/comenzi-primite/fisier/<int:file_id>")
@perm_required("case_create")
def cam_inbox_file(file_id):
    x = q("SELECT * FROM inbox_files WHERE id=?", (file_id,), one=True) or abort(404)
    if request.args.get("inline"):
        r = direct_view("inbox", x["stored_name"], x["filename"])
        if r is not None:
            return r
    path = os.path.join(upload_dir("inbox"), x["stored_name"])
    if not storage.ensure_local_file("inbox", x["stored_name"], path):
        abort(404)
    resp = send_stored(path, x["filename"], not request.args.get("inline"))
    resp.headers["Cache-Control"] = "private, max-age=604800, immutable"   # un fișier primit nu se mai schimbă
    return resp


@app.route("/comenzi-primite/<int:mail_id>/link/<int:i>", methods=["POST"])
@login_required
def cam_inbox_link_fetch(mail_id, i):
    """Descarcă la email fișierul dintr-un link public (Drive, Dropbox), ca să poată fi văzut în vizualizatorul 3D.
    La „Dă în lucru” intră în caz ca orice atașament."""
    if not is_lab():
        abort(403)
    m = q("SELECT * FROM inbox_mail WHERE id=?", (mail_id,), one=True) or abort(404)
    lks = filelinks.items_from(m["body"], (m["links"] or "").split("\n"))
    if not (0 <= i < len(lks)):
        abort(400)
    it = lks[i]
    have = q("SELECT id, filename FROM inbox_files WHERE mail_id=? AND link_url=?", (mail_id, it["url"]), one=True)
    if have:
        return jsonify(ok=True, name=have["filename"], already=True)
    folder = upload_dir("inbox")
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, uuid.uuid4().hex + ".part")
    fallback = it.get("label") or "fisier"
    if not os.path.splitext(fallback)[1]:
        fallback += ".stl"
    try:
        name, size = filelinks.download(it["url"], tmp, fallback)
    except ValueError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify(ok=False, err=str(e))
    name = os.path.basename(name).strip() or fallback
    stored = uuid.uuid4().hex + os.path.splitext(name)[1].lower()
    path = os.path.join(folder, stored)
    os.replace(tmp, path)
    storage.push_file("inbox", stored, path)
    ex("INSERT INTO inbox_files (mail_id, filename, stored_name, size, link_url) VALUES (?,?,?,?,?)", (mail_id, name, stored, size, it["url"]))
    return jsonify(ok=True, name=name)


@app.context_processor
def inject_inbox_count():
    if g.get("user") is None or not is_lab():
        return {}
    return dict(inbox_new=header_counts()["inbox_new"])


# ---------------------------------------------------------------- Ecranul din laborator (TV)
def screen_token(new=False):
    row = q("SELECT v FROM app_meta WHERE k='screen_token'", one=True)
    if row and not new:
        return row["v"]
    tok = secrets.token_urlsafe(18)
    ex("DELETE FROM app_meta WHERE k='screen_token'")
    ex("INSERT INTO app_meta (k, v) VALUES ('screen_token', ?)", (tok,))
    return tok


def screen_rows(div):
    """Lucrările active, fiecare cu etapa la care se află acum (și cine lucrează la ea).
    Pe ecranul 1LAB apar și cazurile 1LAB CAM care așteaptă o lucrare făcută la 1LAB (ex. separare în Blender)."""
    rows = q(BOARD_SQL + " WHERE c.status NOT IN ('livrat','anulat') AND c.division=?"
             " ORDER BY c.urgent DESC, c.due_date IS NULL, c.due_date, c.due_time, c.id", (div,))
    if div == "lab":
        rows = list(rows) + list(q(BOARD_SQL + """ WHERE c.status NOT IN ('livrat','anulat') AND c.division='cam'
                 AND EXISTS (SELECT 1 FROM case_items i JOIN work_types w2 ON w2.id=i.work_type_id WHERE i.case_id=c.id AND w2.gate=1)
                 ORDER BY c.urgent DESC, c.due_date IS NULL, c.due_date, c.id"""))
    out = []
    prefetch_case_steps([c["id"] for c in rows])
    dn = dept_names()
    for c in rows:
        pf = _case_pf(c["id"])
        lines = [(r["id"], r["work_type_id"], ((wt_row(r["work_type_id"]) or {"gate": 0})["gate"] or 0)) for r in pf["items"]] \
            or [(0, c["work_type_id"], 0)]
        done = {(r["item_id"], r["step_id"]) for r in pf["done"]}
        taken = {(r["item_id"], r["step_id"]): r for r in pf["taken"]}
        cur, n, n_done = None, 0, 0
        for item_id, wt_id, gate in lines:
            for st in item_steps(wt_id):
                n += 1
                if (item_id, st["id"]) in done:
                    n_done += 1
                elif cur is None:
                    t = taken.get((item_id, st["id"]))
                    cur = dict(step=st["name"], dept=dn.get(st["dept_id"]), who=(t["tech"] if t else None), working=bool(t),
                               gate=bool(gate), rest=len(lines) > 1)
        for_cam = c["division"] == "cam" and div == "lab"
        if for_cam and not (cur and cur["gate"]):
            continue   # pe ecranul 1LAB: doar cât timp lucrarea de la 1LAB nu e gata
        out.append(dict(c=c, cur=cur, n=n, n_done=n_done, for_cam=for_cam))
    if div == "cam":
        # cazurile 1LAB ajunse la „Producție CAM” apar și la CAM (același caz, fără dublură)
        merged = {}   # o singură carte pe caz, chiar dacă la CAM sunt mai multe etape deodată (model, transfer check…)
        for r in lab_cases_at_cam():
            m = merged.get(r["c"]["id"])
            parts = [f"{p['name']} · {fmt_qty(p['qty'])} {p['unit'] or ''}".strip() for p in r["parts"]]
            if m:
                m["parts"] += parts
                m["cur"]["working"] = m["cur"]["working"] or r["taken"]
                m["cur"]["who"] = m["cur"]["who"] or r["taker"]
                continue
            merged[r["c"]["id"]] = dict(c=r["c"], cur=dict(step="Producție CAM", dept=None, who=r["taker"], working=r["taken"], gate=False, rest=False),
                                        n=1, n_done=0, for_cam=False, for_lab=True, parts=parts)
        for m in merged.values():
            m["parts"] = " + ".join(m["parts"])
            out.append(m)
        out.sort(key=lambda r: (not r["c"]["urgent"], r["c"]["due_date"] is None, r["c"]["due_date"] or "", r["c"]["id"]))
    return out


def screen_auth(token):
    ok = [screen_token(), os.environ.get("SCREEN_TOKEN", ""), os.environ.get("SCREEN_SHORT", "")]
    if not any(t and secrets.compare_digest(token, t) for t in ok):
        abort(404)
    return request.args.get("parte") if request.args.get("parte") in DIVISIONS else "lab"


def screen_board(div):
    rows = screen_rows(div)
    today_s = today_local().isoformat()
    stats = dict(total=len(rows), urgent=sum(1 for r in rows if r["c"]["urgent"]),
                 late=sum(1 for r in rows if r["c"]["due_date"] and r["c"]["due_date"] < today_s),
                 today=sum(1 for r in rows if r["c"]["due_date"] == today_s),
                 wait=sum(1 for r in rows if r["cur"] and not r["cur"]["working"]))
    inbox = []
    if div == "cam":
        inbox = q("""SELECT m.id, m.from_name, m.from_email, m.subject, m.received_at,
                     (SELECT COUNT(*) FROM inbox_files f WHERE f.mail_id=m.id) AS n_files, m.links
                     FROM inbox_mail m WHERE m.status='nou' ORDER BY m.received_at DESC, m.id DESC LIMIT 30""")
    cols = screen_columns(rows, inbox, today_s) if div == "cam" else None
    alarms, timers = machine_alarms() if div == "cam" else ([], [])
    return dict(rows=rows, stats=stats, today_s=today_s, D=DIVISIONS[div], inbox=inbox, cols=cols, alarms=alarms, timers=timers,
                tomorrow_s=date.fromordinal(today_local().toordinal() + 1).isoformat())


def _local_str(s):
    """Oră din baza de date (UTC) → „YYYY-MM-DD HH:MM:SS” ora Moldovei."""
    try:
        return to_local(datetime.fromisoformat(s)).strftime("%Y-%m-%d %H:%M:%S") if s else ""
    except ValueError:
        return s or ""


def arrived_label(loc, today_s):
    """„intrat 15:22” / „intrat ieri 18:12” / „intrat 07.12 18:12”."""
    if not loc:
        return ""
    d, hm = loc[:10], loc[11:16]
    yest = date.fromordinal(date.fromisoformat(today_s).toordinal() - 1).isoformat()
    return f"intrat {hm}" if d == today_s else (f"intrat ieri {hm}" if d == yest else f"intrat {d[8:10]}.{d[5:7]} {hm}")


def screen_columns(rows, inbox, today_s):
    """Ecranul 1LAB CAM în 3 coloane: abia intrate (emailuri de confirmat) · de preluat · în lucru acum.
    În fiecare coloană: urgentele sus, apoi în ordinea intrării (cea mai veche sus)."""
    new = [dict(mail=m, arr=m["received_at"] or "", label=arrived_label(m["received_at"] or "", today_s)) for m in inbox]
    new.sort(key=lambda x: x["arr"])
    wait, work = [], []
    for r in rows:
        c = r["c"]
        if r.get("for_lab"):
            last = q("SELECT MAX(done_at) AS t FROM step_done WHERE case_id=?", (c["id"],), one=True)["t"]
            arr = _local_str(last or c["created_at"])
        else:
            arr = _local_str(c["created_at"])
        x = dict(r=r, arr=arr, label=arrived_label(arr, today_s), since="")
        if r["cur"] and r["cur"]["working"]:
            t = q("SELECT MAX(taken_at) AS t FROM step_taken WHERE case_id=?", (c["id"],), one=True)["t"]
            x["since"] = _local_str(t)[11:16] if t else ""
            work.append(x)
        elif r["cur"]:
            wait.append(x)
        else:
            work.append(x)   # toate etapele gata: rămâne la „în lucru” până se predă
    key = lambda x: (not x["r"]["c"]["urgent"], x["arr"] or "9")
    wait.sort(key=key)
    work.sort(key=key)
    return dict(new=new, wait=wait, work=work)


def case_lines(case_id):
    if _rc_ok():
        out = []
        for i in _case_pf(case_id)["items"]:
            w = wt_row(i["work_type_id"])
            out.append(dict(id=i["id"], pos=i["pos"], work_type_id=i["work_type_id"], gate=(w["gate"] or 0) if w else 0,
                            name=w["name"] if w else None))
        return out
    return q("""SELECT i.id, i.pos, i.work_type_id, COALESCE(w.gate,0) AS gate, w.name FROM case_items i
                LEFT JOIN work_types w ON w.id=i.work_type_id WHERE i.case_id=? ORDER BY i.pos""", (case_id,))


def screen_arrivals(div, after_case, after_reopen, after_done):
    """Lucrările intrate după ultimele id-uri văzute de ecran: cazuri noi, refaceri și lucrări deblocate
    (la 1LAB CAM: frezarea devine activă când 1LAB predă separarea)."""
    out = []
    pack = lambda c, kind, work: dict(kind=kind, id=c["id"], code=c["code"], work=work or "lucrare",
                                      clinic=c["clinic"] or c["doctor_name"] or "", urgent=bool(c["urgent"]), due=c["due_date"] or "")
    new_cases = q(BOARD_SQL + " WHERE c.id>? AND c.status!='anulat' AND c.division IN ('lab','cam') ORDER BY c.id", (after_case,))
    prefetch_case_steps([c["id"] for c in new_cases], kinds=("items",))
    for c in new_cases:
        lines = case_lines(c["id"])
        gate_first = bool(lines and lines[0]["gate"])
        if c["division"] == div and not gate_first:
            out.append(pack(c, "nou", c["work_name"]))
        elif div == "lab" and c["division"] == "cam" and gate_first:
            out.append(pack(c, "nou", lines[0]["name"] + " (pentru 1LAB CAM)"))
    for r in q("""SELECT r.id AS rid, c.id FROM case_reopens r JOIN cases c ON c.id=r.case_id
                  WHERE r.id>? AND c.division=? ORDER BY r.id""", (after_reopen, div)):
        c = q(BOARD_SQL + " WHERE c.id=?", (r["id"],), one=True)
        out.append(pack(c, "refacere", c["work_name"]))
    if div == "cam" and cam_step_ids():
        # lucrare 1LAB care tocmai a ajuns la „Producție CAM” (etapa dinainte a fost predată)
        seen_l = set()
        for d in q("""SELECT d.case_id, d.item_id, d.step_id FROM step_done d JOIN cases c ON c.id=d.case_id
                      WHERE d.id>? AND c.division='lab' AND c.status NOT IN ('livrat','anulat') ORDER BY d.id""", (after_done,)):
            if (d["case_id"], d["item_id"]) in seen_l:
                continue
            c = q(BOARD_SQL + " WHERE c.id=?", (d["case_id"],), one=True)
            cs = next((x for x in case_current_steps(c) if x["item"]["id"] == d["item_id"]), None)
            if not cs or not cs["step"] or cs["blocked"]:
                continue
            cam_id = cs["step"]["id"] if cs["step"]["id"] in cam_step_ids() else (cs.get("cam_open") or [None])[0]
            if not cam_id:
                continue
            steps = [s_["id"] for s_ in item_steps(cs["item"]["work_type_id"])]
            # predată o etapă de dinainte (design, ghipsare — în orice ordine) și lucrarea a ajuns acum la CAM
            if d["step_id"] in steps and d["step_id"] not in cam_step_ids() and steps.index(d["step_id"]) < steps.index(cam_id):
                seen_l.add((d["case_id"], d["item_id"]))
                n_el = len(teeth_set(normalize_teeth(cs["item"]["teeth"] or c["teeth"]))) or cs["item"]["quantity"] or 1
                a = pack(c, "dela1lab", f"{cs['item']['name']} · {n_el} {'element' if n_el == 1 else 'elemente'}")
                out.append(a)
    if div == "cam":
        seen = set()
        for d in q("""SELECT d.case_id, d.item_id FROM step_done d JOIN work_steps s ON s.id=d.step_id
                      JOIN work_types w ON w.id=s.work_type_id JOIN cases c ON c.id=d.case_id
                      WHERE d.id>? AND w.gate=1 AND c.division='cam' ORDER BY d.id""", (after_done,)):
            if (d["case_id"], d["item_id"]) in seen:
                continue
            seen.add((d["case_id"], d["item_id"]))
            lines = case_lines(d["case_id"])
            gate_line = next((l for l in lines if l["id"] == d["item_id"]), None)
            if not gate_line:
                continue
            steps = {r["id"] for r in q("SELECT id FROM work_steps WHERE work_type_id=? AND active=1", (gate_line["work_type_id"],))}
            got = {r["step_id"] for r in q("SELECT step_id FROM step_done WHERE case_id=? AND item_id=?", (d["case_id"], d["item_id"]))}
            rest = [l["name"] for l in lines if l["pos"] > gate_line["pos"] and not l["gate"]]
            if steps <= got and rest:
                c = q(BOARD_SQL + " WHERE c.id=?", (d["case_id"],), one=True)
                out.append(pack(c, "deblocat", " și ".join(rest)))
    return out


def screen_marks(div):
    mc = q("SELECT MAX(id) AS m FROM cases", one=True)["m"] or 0
    mr = q("SELECT MAX(id) AS m FROM case_reopens", one=True)["m"] or 0
    md = q("SELECT MAX(id) AS m FROM step_done", one=True)["m"] or 0
    return mc, mr, md


def inbox_mark():
    return q("SELECT MAX(id) AS m FROM inbox_mail", one=True)["m"] or 0


@app.route("/ecran/<token>")
@app.route("/tv/<token>", endpoint="lab_screen_short")
def lab_screen(token):
    div = screen_auth(token)
    mc, mr, md = screen_marks(div)
    t = today_local()
    xmas = (t.month == 12) or (t.month == 1 and t.day <= 10)   # tema de sărbători: 1 decembrie – 10 ianuarie
    if request.args.get("tema") in ("craciun", "off"):
        xmas = request.args.get("tema") == "craciun"
    return render_template("screen.html", token=token, div=div, mark_case=mc, mark_reopen=mr, mark_done=md, mark_mail=inbox_mark(),
                           xmas=xmas, **screen_board(div))


@app.route("/tv/<token>/date")
def lab_screen_data(token):
    """Ecranul întreabă la câteva secunde: tabloul actualizat + lucrările intrate între timp."""
    div = screen_auth(token)
    if div == "cam":
        try:
            gmail_sync(budget=5.0)   # comenzile din email ajung în „Comenzi primite” și când e deschis doar ecranul
        except Exception:
            pass
    g.pop("_vers", None)    # emailurile noi tocmai importate schimbă versiunea
    key = ("tv", div, tuple(sorted(request.args.items())), today_local().isoformat())
    return jsonify(data_cached(key, 120, lambda: _lab_screen_payload(div)))


def _lab_screen_payload(div):
    after_c, after_r, after_d = (request.args.get(k, 0, type=int) for k in ("c", "r", "d"))
    mc, mr, md = screen_marks(div)
    arrivals = screen_arrivals(div, after_c, after_r, after_d if "d" in request.args else md)
    if div == "cam":
        after_e = request.args.get("e", 0, type=int)
        for m in q("SELECT id, from_name, from_email, subject FROM inbox_mail WHERE id>? AND status='nou' ORDER BY id", (after_e,)):
            arrivals.append(dict(kind="email", id=None, code="email", work=m["subject"] or "(fără subiect)",
                                 clinic=m["from_name"] or m["from_email"], urgent=False, due=""))
    sb = screen_board(div)
    out = dict(board=render_template("_screen_board.html", **sb), arrivals=arrivals, alarms=sb["alarms"],
               c=max(mc, after_c), r=max(mr, after_r), d=max(md, after_d), e=inbox_mark())
    # Rezumatul de dimineață: câte lucrări au intrat între două momente (ecranul trimite orele în UTC)
    frm, to = request.args.get("from", ""), request.args.get("to", "")
    if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", frm) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", to):
        n = q("SELECT COUNT(*) AS n FROM cases WHERE division=? AND status!='anulat' AND created_at>=? AND created_at<?", (div, frm, to), one=True)["n"]
        n += q("""SELECT COUNT(*) AS n FROM case_reopens r JOIN cases c ON c.id=r.case_id
                  WHERE c.division=? AND r.created_at>=? AND r.created_at<?""", (div, frm, to), one=True)["n"]
        out["night"] = n
    return out


@app.route("/tv/<token>/caz/<int:case_id>")
def lab_screen_case(token, case_id):
    """Fișa cazului deschisă prin atingere pe ecran (doar vizualizare)."""
    div = screen_auth(token)
    c = q(BOARD_SQL + " WHERE c.id=? AND c.division IN ('lab','cam')", (case_id,), one=True)
    if not c:
        abort(404)
    g.user = {"id": 0, "role": "tech", "depts": "", "name": "Ecran"}   # ecranul vede ca laboratorul (cine, când)
    try:
        tracks = case_tracks(c)
    finally:
        g.user = None
    photos = [p for p in q("SELECT id, filename, step_label, note FROM files WHERE case_id=? ORDER BY id DESC", (case_id,))
              if os.path.splitext(p["filename"])[1].lower() in IMAGE_EXT][:9]
    notes = q("""SELECT note, step_label FROM files WHERE case_id=? AND note!='' ORDER BY id DESC LIMIT 3""", (case_id,))
    return render_template("_screen_case.html", c=c, tracks=tracks, photos=photos, notes=notes, token=token,
                           today_s=today_local().isoformat(), reopens=q("SELECT * FROM case_reopens WHERE case_id=? ORDER BY id", (case_id,)))


@app.route("/tv/<token>/poza/<int:file_id>")
def lab_screen_photo(token, file_id):
    div = screen_auth(token)
    f = q("SELECT f.* FROM files f JOIN cases c ON c.id=f.case_id WHERE f.id=? AND c.division IN ('lab','cam')", (file_id,), one=True)
    if not f or os.path.splitext(f["filename"])[1].lower() not in IMAGE_EXT:
        abort(404)
    path = os.path.join(upload_dir(f["case_id"]), f["stored_name"])
    if not storage.ensure_local_file(f["case_id"], f["stored_name"], path):
        abort(404)
    return send_file(path, conditional=True, max_age=3600)


@app.route("/admin/ecran", methods=["GET", "POST"])
@perm_required("users")
def admin_screen():
    if request.method == "POST":
        screen_token(new=True)
        flash("Am făcut un link nou. Cel vechi nu mai funcționează: deschide-l pe cel nou pe televizor.", "ok")
        return redirect(url_for("admin_screen"))
    base = (os.environ.get("PUBLIC_URL") or (f"https://{CANONICAL_HOST}" if ON_VERCEL else request.url_root)).rstrip("/")
    tok = screen_token()
    links = [(DIVISIONS[k]["name"], f"{base}{url_for('lab_screen', token=tok)}" + ("" if k == "lab" else f"?parte={k}"))
             for k in DIVISIONS]
    return render_template("admin/screen.html", links=links)


@app.route("/cazuri/<int:case_id>/eticheta")
@perm_required("production")
def case_label(case_id):
    return labels_page([get_case_or_404(case_id)])


@app.route("/etichete")
@perm_required("production")
def labels_bulk():
    ids = [int(x) for x in request.args.get("ids", "").split(",") if x.strip().isdigit()][:100]
    if not ids:
        ids = [r["id"] for r in q("SELECT id FROM cases WHERE stage IN ('nou','primit') AND division=? ORDER BY id", (cur_div(),))]
    rows = [r for r in (q(BOARD_SQL + " WHERE c.id=?", (i,), one=True) for i in ids) if r and r["division"] in user_divs()]
    return labels_page(rows)


def teeth_ranges(raw):
    """„14, 15, 16, 35” → „14–16, 35” (dinți vecini pe aceeași arcadă devin interval)."""
    norm = normalize_teeth(raw)
    if not norm:
        return ""
    toks = [t.strip() for t in norm.split(",") if t.strip()]
    if not all(any(t in r for r in ARCH_ROWS) for t in toks):
        return norm
    out = []
    for r in ARCH_ROWS:
        idx = sorted(r.index(t) for t in toks if t in r)
        run = []
        for i in idx + [None]:
            if run and (i is None or i != run[-1] + 1):
                a, b = r[run[0]], r[run[-1]]
                if a[0] == b[0] and a > b:  # același cadran: scriem crescător (14–16)
                    a, b = b, a
                out.append(a if len(run) == 1 else f"{a}–{b}")
                run = []
            if i is not None:
                run.append(i)
    return ", ".join(out)


SHADE_DESTS = ("Zirconiu", "Litiu disilicat", "PMMA")   # doar aici culoarea contează (nu la modele, metal, titan)


def file_shade(c, filename):
    """Culoarea unui fișier de producție: din constructionInfo (dacă designerul a pus-o) sau din culorile pe dinți
    ale comenzii, după dinții din numele fișierului. None dacă nu se știe."""
    teeth = sorted(file_dest.name_teeth(filename))
    if not teeth:
        return None
    ci = g.get("_ci_colors", {}).get(c["id"]) if has_request_context() else None
    if ci is None:
        ci = {}
        for f in q("SELECT ci_json FROM files WHERE case_id=? AND ci_json IS NOT NULL AND ci_json!=''", (c["id"],)):
            try:
                ci.update(json.loads(f["ci_json"]).get("colors") or {})
            except (ValueError, AttributeError):
                pass
        if has_request_context():
            g.setdefault("_ci_colors", {})[c["id"]] = ci
    base = os.path.basename(filename or "").lower()
    if base in ci:
        return ci[base]
    got = {ci[t] for t in teeth if t in ci}
    if len(got) == 1:
        return got.pop()
    sh = item_shade(c["shade"], ",".join(teeth))
    return sh if sh and sh != "—" else None


def item_shade(case_shade, teeth):
    """Culoarea unei lucrări, din rezumatul cazului („A2 · A3: 16”) și dinții ei."""
    case_shade = (case_shade or "").strip()
    if not case_shade:
        return "—"
    general, per = "", {}
    for part in case_shade.split(" · "):
        sh, sep, ts = part.partition(": ")
        if sep and all(t.strip().isdigit() for t in ts.split(",")):
            for t in ts.split(","):
                per[t.strip()] = sh.strip()
        else:
            general = part.strip()
    toks = [t.strip() for t in (normalize_teeth(teeth) or "").split(",") if t.strip()]
    count = {}
    for t in toks:
        sh = per.get(t, general)
        if sh:
            count[sh] = count.get(sh, 0) + 1
    found = sorted(count, key=lambda k: -count[k])  # culoarea dominantă prima
    if not toks:  # lucrare fără dinți (proteză, gutieră): culoarea generală a cazului
        return general or case_shade.split(" · ")[0].partition(":")[0].strip() or "—"
    return " / ".join(found) or "—"


def label_works(c):
    items = case_items(c["id"])
    if not items:
        return [dict(name=c["work_name"] or "Lucrare", teeth=teeth_ranges(c["teeth"]) or (f"×{c['quantity']}" if c["quantity"] > 1 else ""),
                     shade=item_shade(c["shade"], c["teeth"]) if c["shade"] else "—")]
    return [dict(name=it["work_name"] or "Lucrare",
                 teeth=teeth_ranges(it["teeth"]) or (f"×{it['quantity']}" if it["quantity"] > 1 else ""),
                 shade=item_shade(c["shade"], it["teeth"]) if c["shade"] else "—") for it in items]


def labels_page(rows):
    w = int(request.args.get("w") or os.environ.get("LABEL_W_MM", 80))
    h = int(request.args.get("h") or os.environ.get("LABEL_H_MM", 88))
    o = request.args.get("o") or os.environ.get("LABEL_ORIENT", "portret")
    o = o if o in ("portret", "peisaj") else "portret"
    # Pagina tipărită: în „portret” latura scurtă e lățimea, în „peisaj” invers.
    # Dacă fișa nu are aceeași orientare, se micșorează proporțional ca să încapă (fără rotire).
    pw, ph = (min(w, h), max(w, h)) if o == "portret" else (max(w, h), min(w, h))
    scale = round(min(pw / w, ph / h, 1), 4)
    labels = [dict(c=r, works=label_works(r), qr=qr_svg(public_url(url_for("scan_case", code=r["code"])))) for r in rows]
    # „Înapoi” duce de unde ai venit (cazul, Producție, lista de cazuri), în aceeași filă
    ref = request.referrer or ""
    back = ref if ref.startswith(request.host_url) and "/eticheta" not in ref and "/etichete" not in ref else (
        url_for("case_detail", case_id=labels[0]["c"]["id"]) if len(labels) == 1 else url_for("production"))
    return render_template("labels.html", labels=labels, w=w, h=h, o=o, pw=pw, ph=ph, scale=scale, max_rows=5, back=back)


def case_ids_by_code(code):
    """Cazurile care se potrivesc cu un cod scris și incomplet: „1L-2026-0018”, „1L-18”, „1l 18”, „0018”, „18”.
    Fără prefix (doar numărul) pot fi două: 1L-…-0018 și 1C-…-0018."""
    code = re.sub(r"\s+", "-", (code or "").strip().upper())
    row = q("SELECT id FROM cases WHERE code=?", (code,), one=True)
    if row:
        return [row["id"]]
    m = re.match(r"^(?:(1[LC])-?)?(?:(20\d{2})-)?0*(\d{1,6})$", re.sub(r"-+", "-", code))
    if not m:
        return []
    pre, year, num = m.group(1), m.group(2), int(m.group(3))
    cands = [r for r in q("SELECT id, code FROM cases WHERE code LIKE ?", (f"%-{num:04d}",))
             if (not pre or r["code"].startswith(pre)) and (not year or f"-{year}-" in r["code"])]
    best = {}
    for r in sorted(cands, key=lambda r: r["code"], reverse=True):   # din fiecare parte, anul cel mai recent
        best.setdefault(r["code"][:2], r["id"])
    return list(best.values())


def case_id_by_code(code):
    ids = case_ids_by_code(code)
    return ids[0] if len(ids) == 1 else None


def find_case_by_code(code):
    cid = case_id_by_code(code)
    if not cid:
        abort(404)
    return get_case_or_404(cid)


@app.route("/q/<code>", methods=["GET", "POST"])
@login_required
def scan_case(code):
    c = find_case_by_code(code)
    if not is_lab():
        return redirect(url_for("case_detail", case_id=c["id"]))
    if request.method == "POST" and not can("production"):
        abort(403)
    moved = None
    if request.method == "POST":
        frm, to = request.form.get("from", ""), request.form.get("to", "")
        if to not in STAGE_STATUS:
            abort(400)
        if (c["stage"] or "") != frm:
            flash(f"Lucrarea a fost deja mutată în „{STAGE_LABEL.get(c['stage'], c['stage'])}”. Nu am schimbat nimic.", "error")
        else:
            recorded = record_work(c, g.user["id"], request.form) if request.form.getlist("op") and can("work_log") else []
            if move_case(c, STAGE_STATUS[to], to) is False:
                return redirect(request.url)
            if not c["tech_id"] and g.user["role"] == "tech":
                ex("UPDATE cases SET tech_id=? WHERE id=?", (g.user["id"], c["id"]))
            moved = frm
            if recorded:
                flash("Înregistrat pentru tine: " + ", ".join(recorded), "ok")
        c = find_case_by_code(code)
    mine = [w for w in case_work(c["id"]) if w["tech_id"] == g.user["id"]]
    ops = ops_for_case(c, g.user["id"]) if can("work_log") else []
    return render_template("scan.html", c=c, nxt=next_stage(c) if can("production") else None, moved=moved, ops=ops, mine=mine,
                           tracks=group_tracks(c, case_tracks(c)), photo_counts=case_photo_counts(c["id"]), extra_types=extra_work_types(c["division"]) if c["status"] != "anulat" else [])


@app.route("/scaneaza")
@perm_required("production")
def scanner():
    code = request.args.get("cod", "").strip()
    if code:
        if "/q/" in code:
            code = code.rsplit("/q/", 1)[1]
        ids = case_ids_by_code(code)
        if not ids:
            flash(f"Nu am găsit lucrarea „{code}”. Verifică codul (ex. 1L-18 sau 1C-18) sau caut-o în listă.", "error")
            return redirect(url_for("cases", q=code))
        if len(ids) > 1:     # același număr la 1LAB și la 1LAB CAM: alegi
            pick = q(f"""SELECT c.id, c.code, c.patient_code, c.division, d.name AS doctor_name, d.clinic AS clinic,
                         COALESCE(NULLIF(c.work_summary,''), w.name) AS work_name FROM cases c JOIN users d ON d.id=c.doctor_id
                         LEFT JOIN work_types w ON w.id=c.work_type_id WHERE c.id IN ({",".join(str(int(i)) for i in ids)})
                         ORDER BY c.code DESC""")
            return render_template("scanner.html", pick=pick, cod=code)
        real = q("SELECT code FROM cases WHERE id=?", (ids[0],), one=True)["code"]
        return redirect(url_for("scan_case", code=real))
    return render_template("scanner.html")


# --------------------------------------------------------------------------
# Pentru doctori: situația lunară și prețurile lor
# --------------------------------------------------------------------------
@app.route("/situatia-mea")
@roles_required("doctor")
def my_statement():
    p = report_period()
    d = report_data(g.user["id"], p)
    return render_template("my_statement.html", d=d, p=p, presets=report_presets())


@app.route("/situatia-mea.pdf")
@roles_required("doctor")
def my_statement_pdf():
    import reports
    d = report_data(g.user["id"], report_period())
    return send_file(io.BytesIO(reports.build_pdf(d)), mimetype="application/pdf", as_attachment=True,
                     download_name=reports.filename(d, "pdf"))


@app.route("/preturile-mele")
@roles_required("doctor")
def my_prices():
    prices = client_prices(g.user["id"])
    works = cat_sorted(q("""SELECT * FROM work_types WHERE active=1 AND division=?
                 ORDER BY category = 'Colaborare laboratoare' DESC, category, id""", (user_divs()[0],)), user_divs()[0])
    return render_template("my_prices.html", works=works, prices=prices, cadcol=user_divs()[0] == "cam",
                           discount=g.user["discount"] or 0)


# --------------------------------------------------------------------------
# Manopere și salarizarea tehnicienilor
# --------------------------------------------------------------------------
def tech_rate(tech_id, op):
    if _rc_ok():
        cache = g.__dict__.setdefault("_tech_rates", {})
        if tech_id not in cache:
            cache[tech_id] = {r["operation_id"]: r["price"] for r in q("SELECT operation_id, price FROM tech_rates WHERE tech_id=?", (tech_id,))}
        p = cache[tech_id].get(op["id"])
        return p if p is not None else op["price"]
    r = q("SELECT price FROM tech_rates WHERE tech_id=? AND operation_id=?", (tech_id, op["id"]), one=True)
    return r["price"] if r else op["price"]


MODEL_FILE_RE = re.compile(r"model", re.I)


def model_count(case_id):
    """Câte modele propunem la predare: fișierele de model încărcate de designer (ex. „…-model_cad.stl”), altfel 2 (sus + jos)."""
    key = ("model_count", case_id)
    if key not in g.__dict__.setdefault("_mc", {}):
        n = sum(1 for f in q("SELECT filename FROM files WHERE case_id=? AND kind='design'", (case_id,))
                if os.path.splitext(f["filename"])[1].lower() in MODEL_EXT and MODEL_FILE_RE.search(f["filename"]))
        g._mc[key] = n if n else 2
    return g._mc[key]


def case_teeth_count(c):
    return len(teeth_set(normalize_teeth(c["teeth"]))) or c["quantity"] or 1


LOCKED_UNITS = ("dinte", "caz", "platforma")  # cantitate fixă pentru tehnician (o poate corecta doar cine face salarizarea)


def ops_for_case(c, tech_id):
    """Manoperele active, cele ale etapei curente primele, cu tariful tehnicianului și cantitatea propusă."""
    n = case_teeth_count(c)
    ops = []
    for o in q("SELECT * FROM operations WHERE active=1 ORDER BY pos, id"):
        ops.append(dict(o, rate=tech_rate(tech_id, o), qty=n if o["unit"] == "dinte" else (c["quantity"] or 1) if o["unit"] == "platforma" else 1,
                        here=o["stage"] == (c["stage"] or ""),
                        locked=o["unit"] in LOCKED_UNITS and not can("salaries")))
    ops.sort(key=lambda o: not o["here"])
    return ops


def record_work(c, tech_id, form):
    """Înregistrează manoperele bifate (op=<id>, qty_<id>). Întoarce lista de rânduri salvate."""
    saved = []
    for oid in form.getlist("op"):
        o = q("SELECT * FROM operations WHERE id=?", (oid,), one=True)
        if not o:
            continue
        if o["unit"] in LOCKED_UNITS and not can("salaries"):
            # Tehnicianul nu poate schimba cantitatea: dinții din lucrare, respectiv 1 caz
            qty = float(case_teeth_count(c)) if o["unit"] == "dinte" else float(c["quantity"] or 1) if o["unit"] == "platforma" else 1.0
        else:
            try:
                qty = float((form.get(f"qty_{o['id']}") or "1").replace(",", "."))
            except ValueError:
                qty = 1
            qty = max(0.5, min(qty, 64))
        rate = tech_rate(tech_id, o)
        ex("""INSERT INTO tech_work (case_id, tech_id, operation_id, op_name, unit, qty, rate, amount, currency, created_by, done_on)
              VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
           (c["id"], tech_id, o["id"], o["name"], o["unit"], qty, rate, round(qty * rate, 2), o["currency"], g.user["id"],
            today_local().isoformat()))
        saved.append(f"{o['name']} ×{qty:g}")
    if saved:
        who = q("SELECT name FROM users WHERE id=?", (tech_id,), one=True)["name"]
        log_event(c["id"], f"Manopere {who}: " + ", ".join(saved))
    return saved


def case_work(case_id):
    return q("""SELECT w.*, u.name AS tech_name FROM tech_work w JOIN users u ON u.id=w.tech_id
                WHERE w.case_id=? ORDER BY w.id""", (case_id,))


# --------------------------------------------------------------------------
# Etapele lucrărilor dintr-un caz: ce e bifat, ce urmează
# --------------------------------------------------------------------------
def edit_step_qty(st, it, c, prev_qty):
    """Cantitatea plătită pentru o etapă după schimbarea tipului de lucrare (ca la predare)."""
    if st["unit"] == "dinte":
        return float(len(it.get("teeth") or []) or it.get("qty") or (c["quantity"] if c else 1) or 1)
    if st["unit"] == "platforma":
        return float(it.get("qty") or 1)
    if st["unit"] == "model":
        return float(prev_qty or 1)
    return 1.0


def step_rate(user, st):
    """Cât primește tehnicianul pentru o etapă, pe unitate: 0 dacă e la salariu fix;
    altfel tariful lui personal, dacă există, sau tariful de bază × coeficientul lui."""
    if user["salaried"]:
        return 0.0
    r = q("SELECT price FROM step_rates WHERE tech_id=? AND step_id=?", (user["id"], st["id"]), one=True)
    if r:
        return float(r["price"])
    return round((st["price"] or 0) * (user["step_coef"] if user["step_coef"] is not None else 1), 2)


def step_side_ok(c, step_id, user=None):
    """Tehnicianul bifează doar etapele părții lui: cei de la 1LAB (CAD, ceramică…) nu bifează etapele CAM,
    cei de la 1LAB CAM nu bifează etapele 1LAB. Cine are acces la ambele părți le poate bifa pe toate."""
    u = user if user is not None else g.get("user")
    if not u or u["role"] != "tech" or "divisions" not in u.keys():
        return True
    side = "cam" if c["division"] == "cam" or step_id in cam_step_ids() else "lab"
    if side not in user_divs(u):
        return False
    if "dept_only" in u.keys() and u["dept_only"] and user_dept_ids(u):
        mine = user_dept_ids(u)
        st = step_row(step_id)
        if st and st["dept_id"] in mine:
            return True
        # etapele de design (după nume sau departament) țin de designerii CAD, chiar dacă etapa e în alt departament / fără
        dn = dept_names()
        if step_id in design_step_ids() and any("design" in (dn.get(i) or "").lower() or "cad" in (dn.get(i) or "").lower()
                                                 for i in mine):
            return True
        app.logger.warning("etapă refuzată pentru %s: %s (dept %s, ale lui %s)", u["name"], st and st["name"], st and st["dept_id"], mine)
        return False
    return True


def mark_behind(steps):
    """Etapă nepredată, deși o etapă de după ea a fost deja preluată / predată: „lucrarea a trecut deja la …”."""
    ahead = None
    for x in reversed(steps):
        x["behind"] = ahead if (ahead and not x["done"]) else None
        if x["taken"] and not x["skipped"]:
            ahead = ahead or x["name"]


def jump_ok(c, step_id, dept_id, done):
    """Departamentele de după CAD/CAM (ex. Ceramică) pot prelua / preda etapa lor chiar dacă CAD sau CAM au uitat să
    apese „Predau”. Etapele rămase nepredate stau deschise pentru cei care le-au făcut (și se plătesc la predare)."""
    if done or not g.get("user") or c["division"] != "lab" or not dept_id:
        return False
    if dept_id not in user_dept_ids(g.user):
        return False
    return step_id not in cam_step_ids() and step_id not in design_step_ids()


def open_cam_ids(steps, cur, c):
    """La 1LAB CAM intră toate etapele CAM odată (modele la printare, transfer check la sinter…): când lucrarea a ajuns
    la prima etapă CAM, toate etapele CAM nefăcute se pot prelua / preda în orice ordine."""
    if not cur or c["division"] != "lab":
        return []
    cams = cam_step_ids()
    if cur["id"] in cams:
        return [x["id"] for x in steps if not x["done"] and x["id"] in cams]
    des = design_step_ids()
    if cur["id"] in des:
        # Design CAD: toate etapele de design nefăcute din blocul curent se pot porni în orice ordine (fără „Sar”)
        out, started = [], False
        for x in steps:
            if x["id"] == cur["id"]:
                started = True
            if not started or x["done"]:
                continue
            if x["id"] not in des:
                break
            out.append(x["id"])
        out += [i for i in cam_parallel_ids(steps, lambda x: x["done"], cur["id"]) if i not in out]
        return out
    gh = ghips_step_ids()
    if cur["id"] in gh:
        # Ghipsarea (Creare model) nu ține designul în loc: designerii lucrează pe scanare, deci etapele
        # Design CAD de după ea se deschid în paralel; lucrarea merge mai departe când sunt gata amândouă
        out, started = [cur["id"]], False
        for x in steps:
            if x["id"] == cur["id"]:
                started = True
                continue
            if not started or x["done"]:
                continue
            if x["id"] in gh:
                out.append(x["id"])
                continue
            if x["id"] not in des:
                break
            out.append(x["id"])
        out += [i for i in cam_parallel_ids(steps, lambda x: x["done"], cur["id"]) if i not in out]
        return out if len(out) > 1 else []
    return []


def pair_concept(suffix):
    """Ce produce o etapă (pentru a lega Design CAD de Producție CAM când numele nu sunt identice):
    „Carcas sinterizat CrCo” și „confecționare structură metal CrCo” → („mat”, „Sinter CrCo”)."""
    t = suffix or ""
    if not t:
        return None
    if "transfer" in t:
        return ("transfer",)
    if "machet" in t:
        return ("macheta",)
    if "model" in t or "wax" in t:
        return ("model",)
    if "abutment" in t or "bont" in t:
        return ("abutment",)
    m = guess_material(t)
    if t.split()[0].startswith("bar"):
        return ("bara", m)
    return ("mat", m) if m not in ("Altele", "Printare") else None


def cam_design_pairs(steps):
    """{id etapă CAM: [id-urile etapelor Design CAD de care depinde]} — întâi după același nume după „ - ”,
    apoi după ce produc (material / machetă / model / transfer check). Lista goală = fără pereche."""
    des, cams = design_step_ids(), cam_step_ids()
    ds = [x for x in steps if x["id"] in des and step_suffix(x["name"])]
    cs = [x for x in steps if x["id"] in cams]
    by_suf = {}
    for x in ds:
        by_suf.setdefault(step_suffix(x["name"]), []).append(x["id"])
    out, used = {}, set()
    for x in cs:
        k = step_suffix(x["name"])
        if k and k in by_suf:
            out[x["id"]] = by_suf[k]
            used.update(by_suf[k])
    for x in cs:
        if x["id"] in out:
            continue
        cc = pair_concept(step_suffix(x["name"]))
        m = [d["id"] for d in ds if d["id"] not in used and cc and pair_concept(step_suffix(d["name"])) == cc]
        if not m and cc and cc[0] == "bara":    # bara iese din „Separare blender”
            m = [d["id"] for d in ds if "separare" in step_suffix(d["name"])]
        out[x["id"]] = m
    return out


def cam_parallel_ids(steps, is_done, cur_id):
    """Etapele CAM care se pot face deja, cât lucrarea e încă la Ghipsare sau la Design CAD:
    - o etapă CAM cu pereche de design (același nume după „ - ” sau același produs: CrCo, PMMA, machetă, model…)
      se deschide imediat ce designul ei e predat (sau sărit), chiar dacă restul designului / ghipsul nu sunt gata;
    - o etapă CAM fără pereche se deschide când tot designul de dinaintea ei e gata.
    Etapele de după CAM (ex. ceramica) rămân să aștepte ca înainte."""
    gh, des, cams = ghips_step_ids(), design_step_ids(), cam_step_ids()
    if cur_id not in gh and cur_id not in des:
        return []
    pairs = cam_design_pairs(steps)
    done_ids = {x["id"] for x in steps if is_done(x)}
    out, des_pending = [], False
    for x in steps:
        if x["id"] in done_ids:
            continue
        if x["id"] in gh:
            continue
        if x["id"] in des:
            des_pending = True
            continue
        if x["id"] in cams:
            p = pairs.get(x["id"]) or []
            if (p and all(i in done_ids for i in p)) or (not p and not des_pending):
                out.append(x["id"])
            continue
        break
    return out


def ghips_step_ids():
    """Etapele de ghipsare / creare model (departamentul „Ghipsare” sau numele „Creare model…”)."""
    if "ghips_steps" not in g:
        g.ghips_steps = cfg_cached("ghips_steps", lambda: {r["id"] for r in q("""SELECT s.id FROM work_steps s JOIN work_types w ON w.id=s.work_type_id
                            LEFT JOIN departments d ON d.id=s.dept_id
                            WHERE w.division='lab' AND (lower(COALESCE(d.name,'')) LIKE '%ghips%'
                                  OR lower(s.name) LIKE 'creare model%')""")} - cam_step_ids() - design_step_ids())
    return g.ghips_steps


def case_tracks(c, items=None):
    """O „pistă” pentru fiecare lucrare din caz, cu etapele tipului de lucrare și ce s-a bifat.
    Medicul vede doar etapele, fără cine le-a făcut (done_by/tech se completează doar pentru laborator)."""
    items = case_items(c["id"]) if items is None else items
    lines = [(it["id"], it["work_type_id"], it["work_name"] or "Lucrare", it["teeth"], it["quantity"]) for it in items]
    extras = {it["id"]: it for it in items if "extra" in it.keys() and it["extra"]}
    if not lines and c["work_type_id"]:
        lines = [(0, c["work_type_id"], c["work_name"] if "work_name" in c.keys() else "Lucrare", c["teeth"], c["quantity"])]
    rc = _rc_ok()
    pf = _case_pf(c["id"]) if rc else None
    done = {(d["item_id"], d["step_id"]): d for d in (pf["done"] if rc else q(
        """SELECT d.*, u.name AS tech FROM step_done d LEFT JOIN users u ON u.id=d.done_by WHERE d.case_id=?""", (c["id"],)))}
    taken = {(d["item_id"], d["step_id"]): d for d in (pf["taken"] if rc else q(
        """SELECT d.*, u.name AS tech FROM step_taken d LEFT JOIN users u ON u.id=d.taken_by WHERE d.case_id=?""", (c["id"],)))}
    lab = is_lab()
    redos = {}
    if lab:
        for r in (pf["redo"] if rc else q("""SELECT r.*, u.name AS prev_name, a.name AS req_name FROM step_redo r LEFT JOIN users u ON u.id=r.prev_by
                      LEFT JOIN users a ON a.id=r.requested_by WHERE r.case_id=? ORDER BY r.id""", (c["id"],))):
            redos.setdefault((r["item_id"], r["step_id"]), []).append(r)
    me = g.user["id"] if g.get("user") else None
    dnames = dept_names() if lab else {}
    my_depts = user_dept_ids(g.user) if lab else set()
    tracks = []
    for item_id, wt_id, name, teeth, qty in lines:
        steps = []
        for st in (item_steps(wt_id) if rc else q("SELECT * FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (wt_id,))):
            d, t = done.get((item_id, st["id"])), taken.get((item_id, st["id"]))
            steps.append({"id": st["id"], "name": st["name"], "done": bool(d),
                          "unit": st["unit"], "mq": model_count(c["id"]) if st["unit"] == "model" else None,
                          "at": d["done_at"] if d else None,
                          "tech": (d["tech"] if lab else None) if d else None,
                          "mine": bool(d and me and d["done_by"] == me),
                          "taken": bool(t or d), "taken_at": t["taken_at"] if t else None,
                          "taker": (t["tech"] if lab else None) if t else None,
                          "taken_mine": bool(t and me and t["taken_by"] == me),
                          "redos": redos.get((item_id, st["id"]), []),
                          "skipped": bool(d and "skipped" in d.keys() and d["skipped"]),
                          "skip_reason": (d["skip_reason"] if d and "skip_reason" in d.keys() else ""),
                          "dept_id": st["dept_id"] if "dept_id" in st.keys() else None,
                          "side_ok": step_side_ok(c, st["id"]) if lab else True,
                          "jump": jump_ok(c, st["id"], st["dept_id"] if "dept_id" in st.keys() else None, bool(d)) if lab else False,
                          "op": st["operation_id"]})
        n_done = sum(1 for x in steps if x["done"])
        cur = next((x for x in steps if not x["done"]), None)
        mark_behind(steps)
        # grupuri pe departamente: etape vecine din același departament (ordinea etapelor rămâne neschimbată)
        groups = []
        for x in steps:
            dep = dnames.get(x["dept_id"]) if x["dept_id"] else None
            if not groups or groups[-1]["dept_id"] != x["dept_id"]:
                groups.append({"dept_id": x["dept_id"], "dept": dep or "Alte etape", "steps": []})
            groups[-1]["steps"].append(x)
        for gr in groups:
            gr["n"], gr["n_done"] = len(gr["steps"]), sum(1 for x in gr["steps"] if x["done"])
            gr["has_cur"] = any(cur and x["id"] == cur["id"] for x in gr["steps"])
            gr["mine"] = gr["dept_id"] in my_depts
            gr["open"] = gr["has_cur"]   # deschis e doar grupul unde se află lucrarea acum; cele gata și cele care urmează stau închise
        tracks.append({"item_id": item_id, "work_type_id": wt_id, "name": name, "teeth": teeth_ranges(teeth) if teeth else "",
                       "qty": qty, "steps": steps, "n": len(steps), "n_done": n_done, "groups": groups,
                       "grouped": lab and any(x["dept_id"] for x in steps),
                       "current": cur["name"] if cur else None, "current_id": cur["id"] if cur else None,
                       "open_ids": open_cam_ids(steps, cur, c),
                       "current_taken": bool(cur and cur["taken"]), "finished": bool(steps) and cur is None,
                       "extra": item_id in extras, "billed": bool(extras[item_id]["billed"]) if item_id in extras else True,
                       "added_by": extras[item_id]["added_by"] if item_id in extras else None,
                       "removable": item_id in extras and not any(x["taken"] and not x["skipped"] for x in steps)
                                    and bool(me) and (extras[item_id]["added_by"] == me or g.user["role"] == "admin")})
    # O lucrare „care se face prima” (ex. separarea în Blender la 1LAB) blochează lucrările de după ea până e gata
    if rc:
        gates = {t["work_type_id"] for t in tracks if (wt_row(t["work_type_id"]) or {"gate": 0})["gate"] == 1}
    else:
        gates = {r["id"] for r in q(f"SELECT id FROM work_types WHERE gate=1 AND id IN ({','.join('?' * len(tracks)) or 'NULL'})",
                                    tuple(t["work_type_id"] for t in tracks))} if tracks else set()
    need_files = c["division"] == "lab" and any(not st["done"] for t in tracks for st in t["steps"]) and not case_has_design_files(c["id"])
    if need_files:
        for t in tracks:
            for st in t["steps"]:
                st["need_files"] = (not st["done"]) and is_design_step(step_row(st["id"]))
    waiting = None
    for t in tracks:
        t["gate"] = t["work_type_id"] in gates
        t["blocked_by"] = waiting if not t["gate"] else None
        if t["gate"] and t["n"] and not t["finished"] and waiting is None:
            waiting = t["name"]
    return tracks


def group_tracks(c, tracks):
    """Lucrările identice din caz (același tip, aceleași etape, ex. coroane pe 26 și pe 46) apar ca o singură pistă:
    Preiau / Predau se aplică pe toate odată (în baza de date rămân pe fiecare lucrare, deci plata pe bucată nu se schimbă)."""
    out, by = [], {}
    for t in tracks:
        key = (t["work_type_id"], t["extra"], tuple(x["id"] for x in t["steps"]), t.get("gate"), t.get("blocked_by"))
        if t["n"] and key in by:
            by[key]["_members"].append(t)
        else:
            t = dict(t, _members=[t])
            by[key] = t
            out.append(t)
    lab = is_lab()
    dnames = dept_names() if lab else {}
    my_depts = user_dept_ids(g.user) if lab and g.get("user") else set()
    for t in out:
        mem = t.pop("_members")
        t["item_ids"] = [m["item_id"] for m in mem]
        if len(mem) == 1:
            continue
        t["teeth"] = ", ".join(m["teeth"] for m in mem if m["teeth"])
        t["qty"] = sum((m["qty"] or 1) for m in mem)
        t["removable"] = False
        steps = []
        for i, s0 in enumerate(mem[0]["steps"]):
            ss = [m["steps"][i] for m in mem]
            first = next((x for x in ss if x["done"]), None) or next((x for x in ss if x["taken"]), None) or s0
            st = dict(first)
            st["done"] = all(x["done"] for x in ss)
            st["skipped"] = all(x["skipped"] for x in ss)
            st["taken"] = any(x["taken"] for x in ss)
            st["taken_mine"] = any(x["taken_mine"] for x in ss)
            st["mine"] = all(x["mine"] for x in ss if x["done"]) if st["done"] else False
            st["redos"] = [r for x in ss for r in x["redos"]]
            st["need_files"] = any(x.get("need_files") for x in ss)
            st["jump"] = all(x.get("jump") for x in ss)
            if not st["done"]:
                st["at"] = None
            steps.append(st)
        t["steps"] = steps
        t["n_done"] = sum(1 for x in steps if x["done"])
        cur = next((x for x in steps if not x["done"]), None)
        mark_behind(steps)
        t["current"], t["current_id"] = (cur["name"], cur["id"]) if cur else (None, None)
        t["current_taken"] = bool(cur and cur["taken"])
        t["finished"] = bool(steps) and cur is None
        t["open_ids"] = open_cam_ids(steps, cur, c)
        groups = []
        for x in steps:
            if not groups or groups[-1]["dept_id"] != x["dept_id"]:
                groups.append({"dept_id": x["dept_id"], "dept": (dnames.get(x["dept_id"]) if x["dept_id"] else None) or "Alte etape", "steps": []})
            groups[-1]["steps"].append(x)
        for gr in groups:
            gr["n"], gr["n_done"] = len(gr["steps"]), sum(1 for x in gr["steps"] if x["done"])
            gr["has_cur"] = any(cur and x["id"] == cur["id"] for x in gr["steps"])
            gr["mine"] = gr["dept_id"] in my_depts
            gr["open"] = gr["has_cur"]
        t["groups"] = groups
    return out


def tracks_summary(tracks):
    """Un rând scurt pentru liste: „Ceramică (5/8)” sau, la mai multe lucrări, etapa primei neterminate."""
    tr = [t for t in tracks if t["n"]]
    if not tr:
        return ""
    open_ = [t for t in tr if not t["finished"]]
    if not open_:
        return "Toate etapele finalizate"
    t = open_[0]
    more = f" · +{len(open_) - 1} lucrări" if len(open_) > 1 else ""
    return f"{t['current']} ({t['n_done']}/{t['n']}){more}"


def can_undo_step(d):
    return d["done_by"] == g.user["id"] or can("salaries") or g.user["role"] == "admin"


def redo_step(case_id, track, st, existing, reason, paid):
    """Trimite etapa înapoi: ea și cele de după ea se refac. Ce se bifase intră în istoric; plata deja înregistrată rămâne."""
    item_id, step_id = track["item_id"], st["id"]
    steps_ids = [x["id"] for x in track["steps"]]
    later = steps_ids[steps_ids.index(step_id):]
    ex("""INSERT INTO step_redo (case_id, item_id, step_id, step_name, reason, paid, prev_by, prev_at, requested_by)
          VALUES (?,?,?,?,?,?,?,?,?)""", (case_id, item_id, step_id, st["name"], reason, paid,
                                          existing["done_by"] if existing else None, existing["done_at"] if existing else None, g.user["id"]))
    marks = ",".join("?" * len(later))
    # plata deja înregistrată rămâne legată de etapă: la predarea din nou nu se mai plătește (doar dacă refacerea se plătește)
    for d in q(f"SELECT work_id, step_id FROM step_done WHERE case_id=? AND item_id=? AND step_id IN ({marks}) AND work_id IS NOT NULL",
               (case_id, item_id, *later)):
        ex("UPDATE tech_work SET item_id=?, step_id=? WHERE id=? AND step_id IS NULL", (item_id, d["step_id"], d["work_id"]))
    ex(f"DELETE FROM step_done WHERE case_id=? AND item_id=? AND step_id IN ({marks})", (case_id, item_id, *later))
    ex(f"DELETE FROM step_taken WHERE case_id=? AND item_id=? AND step_id IN ({marks})", (case_id, item_id, *later))
    label = track["name"] + (f" {track['teeth']}" if track["teeth"] else "")
    log_event(case_id, f"Refacere: {st['name']} ({label})" + (f" — {reason}" if reason else ""))


@app.route("/cazuri/<int:case_id>/redeschide", methods=["POST"])
@login_required
def case_reopen(case_id):
    """Clientul (sau laboratorul în numele lui) redeschide o lucrare livrată, pentru refacere. Rămâne același caz,
    cu tot istoricul; nu se facturează din nou."""
    c = get_case_or_404(case_id)
    if not (is_lab() and can("production", "case_create")) and not (g.user["role"] == "doctor" and c["doctor_id"] == g.user["id"]):
        abort(403)
    if c["status"] not in ("gata", "livrat") or c["redo_open"]:
        flash("Se poate redeschide doar o lucrare finalizată sau livrată.", "error")
        return redirect(url_for("case_detail", case_id=case_id))
    reason = request.form.get("reason", "").strip()[:1000]
    if not reason:
        flash("Scrieți motivul refacerii.", "error")
        return redirect(url_for("case_detail", case_id=case_id) + "#refacere")
    n = (c["redo_count"] or 0) + 1
    ex("INSERT INTO case_reopens (case_id, round, reason, prev_status, requested_by) VALUES (?,?,?,?,?)",
       (case_id, n, reason, c["status"], g.user["id"]))
    ex("UPDATE cases SET redo_open=1, redo_count=?, status='nou', stage='nou', updated_at=datetime('now') WHERE id=?", (n, case_id))
    ex("INSERT INTO comments (case_id, user_id, body) VALUES (?,?,?)", (case_id, g.user["id"], f"↻ Refacere #{n}: {reason}"))
    log_event(case_id, f"Redeschis pentru refacere #{n}: {reason}")
    # laboratorul poate trimite direct înapoi la etapa care se reface
    pick = request.form.get("step", "")
    if is_lab() and ":" in pick:
        try:
            item_id, step_id = (int(x) for x in pick.split(":", 1))
        except ValueError:
            item_id = step_id = 0
        c2 = get_case_or_404(case_id)
        track = next((t for t in case_tracks(c2) if t["item_id"] == item_id), None)
        st = q("SELECT * FROM work_steps WHERE id=?", (step_id,), one=True)
        if track and st and step_id in [x["id"] for x in track["steps"]]:
            existing = q("SELECT * FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, step_id), one=True)
            redo_step(case_id, track, st, existing, f"Refacere #{n}: {reason}", 1 if request.form.get("paid") else 0)
            sync_extras(case_id)
    if g.user["role"] == "doctor":
        notify_lab(c, f"Refacere cerută: {c['code']}", [case_line(c), f"Doctor: {c['doctor_name']}", f"„{reason}”"])
    flash(f"Cazul a fost redeschis pentru refacere (#{n}).", "ok")
    return redirect(url_for("case_detail", case_id=case_id))


# --------------------------------------------------------------------------
# Lucrări suplimentare: adăugate de laborator la scanare (ex. o capă de bruxism la un All-on-X).
# Vin din „Etape și manopere” cu etapele lor (tehnicianul ia tariful etapei), iar clinica plătește
# prețul lucrării din lista de prețuri (sau prețul ei special) — abia după ce lucrarea e predată.
# --------------------------------------------------------------------------
def extra_work_types(division):
    """Lucrările care se pot adăuga suplimentar: cele active, cu cel puțin o etapă, din partea cazului (lab/cam)."""
    steps = {}
    for s in q("""SELECT s.work_type_id, s.name, d.name AS dept FROM work_steps s LEFT JOIN departments d ON d.id=s.dept_id
                  WHERE s.active=1 ORDER BY s.work_type_id, s.pos, s.id"""):
        steps.setdefault(s["work_type_id"], []).append(s["name"])
    return [{"id": w["id"], "name": w["name"], "cat": w["category"] or "", "steps": steps[w["id"]]}
            for w in cat_sorted(q("SELECT id, name, category, pos FROM work_types WHERE active=1 AND division=? ORDER BY category, pos, name",
                       (division or "lab",)), division or "lab") if w["id"] in steps]


def sync_extras(case_id):
    """Lucrarea suplimentară intră în preț când toate etapele ei sunt gata și cel puțin una a fost făcută (nu doar sărită).
    Recalculează totalul cazului din liniile facturabile."""
    items = q("SELECT * FROM case_items WHERE case_id=?", (case_id,))
    if not any(it["extra"] for it in items):
        return
    done = {}
    for d in q("SELECT item_id, step_id, skipped FROM step_done WHERE case_id=?", (case_id,)):
        done[(d["item_id"], d["step_id"])] = d["skipped"]
    changed = False
    for it in items:
        if not it["extra"]:
            continue
        ids = [s["id"] for s in q("SELECT id FROM work_steps WHERE work_type_id=? AND active=1", (it["work_type_id"],))]
        billed = 1 if ids and all((it["id"], s) in done for s in ids) and any(not done[(it["id"], s)] for s in ids) else 0
        if billed != it["billed"]:
            ex("UPDATE case_items SET billed=? WHERE id=?", (billed, it["id"]))
            changed = True
    if changed:
        recalc_case_total(case_id)


def recalc_case_total(case_id):
    items = q("SELECT price, quantity, extra, billed FROM case_items WHERE case_id=?", (case_id,))
    if items:
        ex("UPDATE cases SET price_total=?, updated_at=datetime('now') WHERE id=?",
           (round(sum(it["price"] for it in items if not it["extra"] or it["billed"]), 2), case_id))


def refresh_case_summary(case_id):
    """Rândul scurt din liste („All-on-X + Capă bruxism”) și cantitatea totală, după adăugarea/ștergerea unei linii."""
    its = case_items(case_id)
    summary = " + ".join((it["work_name"] or "Lucrare") + (f" ×{it['quantity']}" if it["quantity"] > 1 else "")
                         for it in its)[:300] if len(its) > 1 else ""
    ex("UPDATE cases SET work_summary=?, quantity=? WHERE id=?", (summary, sum(it["quantity"] for it in its) or 1, case_id))


def ensure_main_item(c):
    """Cazurile vechi fără linii: lucrarea principală devine linia 0, ca să rămână alături de cea suplimentară
    (bifele vechi, salvate cu item_id=0, se mută pe linia nouă)."""
    if q("SELECT 1 FROM case_items WHERE case_id=? LIMIT 1", (c["id"],), one=True) or not c["work_type_id"]:
        return
    item_id = ex("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency)
                    VALUES (?,0,?,?,?,?,?,?)""", (c["id"], c["work_type_id"], c["teeth"] or "", c["quantity"] or 1,
                                                  c["variant"] or "cad", c["price_total"] or 0, c["currency"] or "MDL"))
    for t in ("step_done", "step_taken", "step_redo"):
        ex(f"UPDATE {t} SET item_id=? WHERE case_id=? AND item_id=0", (item_id, c["id"]))


@app.route("/cazuri/<int:case_id>/suplimentar", methods=["POST"])
@roles_required(*STAFF_ROLES)
def case_extra_add(case_id):
    c = get_case_or_404(case_id)
    back = request.form.get("next") or ""
    dest = back if back.startswith("/") else url_for("case_detail", case_id=case_id) + "#etape"
    if c["status"] == "anulat":
        flash("Cazul este anulat.", "error")
        return redirect(dest)
    try:
        wt_id = int(request.form.get("work_type_id", "0"))
        qty = min(99, max(1, int(request.form.get("qty") or 1)))
    except ValueError:
        abort(400)
    if wt_id not in {w["id"] for w in extra_work_types(c["division"])}:
        flash("Alege lucrarea din listă. Dacă nu există, administratorul o adaugă în Etape și manopere.", "error")
        return redirect(dest)
    wt = q("SELECT * FROM work_types WHERE id=?", (wt_id,), one=True)
    ensure_main_item(c)
    unit, variant = unit_price(wt, "cad", c["doctor_id"])
    pos = (q("SELECT MAX(pos) AS m FROM case_items WHERE case_id=?", (case_id,), one=True)["m"] or 0) + 1
    ex("""INSERT INTO case_items (case_id, pos, work_type_id, teeth, quantity, variant, price, currency,
          extra, billed, added_by, added_at) VALUES (?,?,?,?,?,?,?,?,1,0,?,datetime('now'))""",
       (case_id, pos, wt_id, "", qty, variant, round((unit or 0) * qty, 2), wt["currency"], g.user["id"]))
    refresh_case_summary(case_id)
    log_event(case_id, f"Lucrare suplimentară adăugată: {wt['name']}" + (f" ×{qty}" if qty > 1 else ""))
    flash(f"„{wt['name']}” a fost adăugată. Se facturează clinicii după ce e predată.", "ok")
    return redirect(dest)


@app.route("/cazuri/<int:case_id>/suplimentar/<int:item_id>/sterge", methods=["POST"])
@roles_required(*STAFF_ROLES)
def case_extra_delete(case_id, item_id):
    get_case_or_404(case_id)
    back = request.form.get("next") or ""
    dest = back if back.startswith("/") else url_for("case_detail", case_id=case_id) + "#etape"
    it = q("""SELECT i.*, w.name AS work_name FROM case_items i LEFT JOIN work_types w ON w.id=i.work_type_id
              WHERE i.id=? AND i.case_id=? AND i.extra=1""", (item_id, case_id), one=True)
    if not it:
        abort(404)
    if it["added_by"] != g.user["id"] and g.user["role"] != "admin":
        flash("Doar cine a adăugat lucrarea (sau administratorul) o poate șterge.", "error")
        return redirect(dest)
    if q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? UNION SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND skipped=0",
         (case_id, item_id, case_id, item_id), one=True):
        flash("Lucrarea a fost deja preluată. Anulează întâi preluarea, apoi o poți șterge.", "error")
        return redirect(dest)
    for t in ("step_done", "step_taken", "step_redo"):
        ex(f"DELETE FROM {t} WHERE case_id=? AND item_id=?", (case_id, item_id))
    ex("DELETE FROM case_items WHERE id=?", (item_id,))
    refresh_case_summary(case_id)
    recalc_case_total(case_id)
    log_event(case_id, f"Lucrare suplimentară ștearsă: {it['work_name']}")
    flash(f"„{it['work_name']}” a fost ștearsă.", "ok")
    return redirect(dest)


@app.route("/cazuri/<int:case_id>/etape", methods=["POST"])
@roles_required(*STAFF_ROLES)
def case_step(case_id):
    items = [int(x) for x in (request.form.get("items") or "").split(",") if x.strip().lstrip("-").isdigit()]
    if len(items) > 1:
        # pistă grupată (lucrări identice): aceeași acțiune pe fiecare lucrare care nu e deja în starea cerută
        action = request.form.get("action")
        step_id = request.form.get("step", 0, type=int)
        resp = None
        for iid in items:
            if action in ("take", "done", "skip") and q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=? AND skipped=0",
                                                         (case_id, iid, step_id), one=True):
                continue
            if action == "take" and q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, iid, step_id), one=True):
                continue
            if action == "untake" and not q("SELECT 1 FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, iid, step_id), one=True):
                continue
            if action in ("undo", "redo") and not q("SELECT 1 FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, iid, step_id), one=True):
                continue
            resp = _case_step(case_id, iid)
        fl = session.get("_flashes") or []
        if fl:
            session["_flashes"] = list(dict.fromkeys(tuple(x) for x in fl))   # același mesaj o singură dată
        sync_extras(case_id)
        return resp or redirect(request.form.get("next") or url_for("case_detail", case_id=case_id) + "#etape")
    resp = _case_step(case_id)
    sync_extras(case_id)
    return resp


def mark_in_production(c):
    """Primul „Preiau” / „Predau” pe un caz încă „Nou”: cazul trece în „În producție” (fără notificare)."""
    if c["status"] == "nou":
        move_case(c, "productie", stage_for_status(c, "productie"))


def _case_step(case_id, item_override=None):
    c = get_case_or_404(case_id)
    try:
        item_id = int(request.form.get("item", "0")) if item_override is None else int(item_override)
        step_id = int(request.form.get("step", "0"))
    except ValueError:
        abort(400)
    st = q("SELECT * FROM work_steps WHERE id=?", (step_id,), one=True)
    track = next((t for t in case_tracks(c) if t["item_id"] == item_id and t["work_type_id"] == (st["work_type_id"] if st else None)), None)
    if not st or not track:
        abort(404)
    back = request.form.get("next") or ""
    dest = back if back.startswith("/") else url_for("case_detail", case_id=case_id) + "#etape"
    if request.form.get("action") in ("take", "done", "skip", "redo") and not step_side_ok(c, step_id):
        side = "1LAB CAM" if c["division"] == "cam" or step_id in cam_step_ids() else "1LAB"
        if side in user_divs():
            flash(f"„{st['name']}” nu e în departamentul tău. O bifează colegii de la acel departament.", "error")
        else:
            flash(f"„{st['name']}” e o etapă {side}. O bifează tehnicienii de la {side}.", "error")
        return redirect(dest)
    label = track["name"] + (f" {track['teeth']}" if track["teeth"] else "")
    existing = q("SELECT * FROM step_done WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, step_id), one=True)
    action = request.form.get("action")
    took = q("SELECT * FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, step_id), one=True)
    unskipped = False
    if existing and existing["skipped"] and action in ("take", "done"):
        # te-ai răzgândit: etapa sărită se face totuși — „sărită” dispare și etapa devine normală
        ex("DELETE FROM step_done WHERE id=?", (existing["id"],))
        existing, unskipped = None, True
        log_event(case_id, f"Etapa nu mai e sărită: {st['name']} ({label})")
        if c["division"] == "lab" and is_design_step(st):
            sync_cam_skip(case_id, item_id, st, False)
    if action in ("take", "done", "skip") and not existing and track.get("blocked_by"):
        flash(f"„{track['name']}” așteaptă să fie gata „{track['blocked_by']}”. Se poate prelua după ce aceea e predată.", "error")
        return redirect(dest)
    # designerul predă doar cu fișierele de producție încărcate (STL / constructionInfo), ca CAM să le aibă
    if action == "done" and not existing and c["division"] == "lab" and is_design_step(st) \
            and not case_has_design_files(case_id) and g.user["role"] != "admin":
        flash("Încarcă întâi fișierele de producție (STL / constructionInfo) la „Fișiere”, tip „Design (laborator)”, apoi predă etapa.", "error")
        return redirect(dest)
    # ordinea departamentelor: se preia / se predă doar etapa la care a ajuns lucrarea (administratorul poate corecta oricare)
    jumped = action in ("take", "done") and not existing and track["current_id"] != step_id \
        and step_id not in track.get("open_ids", []) and jump_ok(c, step_id, st["dept_id"] if "dept_id" in st.keys() else None, False)
    if jumped and action == "take" or (jumped and action == "done" and not took):
        left = [x["name"] for x in track["steps"] if not x["done"] and x["id"] != step_id
                and track["steps"].index(x) < [y["id"] for y in track["steps"]].index(step_id)]
        log_event(case_id, f"Preluat peste rând la {st['name']} ({label}) — nepredate încă: {', '.join(left)}")
    if action in ("take", "done", "skip") and not existing and not unskipped and track["current_id"] != step_id \
            and step_id not in track.get("open_ids", []) and g.user["role"] != "admin" and not jumped:
        flash(f"Lucrarea e acum la etapa „{track['current']}”. Etapele se preiau și se predau în ordine.", "error")
        return redirect(dest)
    if action == "redo":
        if not existing:
            return redirect(dest)
        reason = request.form.get("reason", "").strip()[:300]
        redo_step(case_id, track, st, existing, reason, 1 if request.form.get("paid") else 0)
        flash(f"Etapa „{st['name']}” se reface. Lucrarea e din nou la {st['name']}.", "ok")
        return redirect(dest)
    if action == "take":
        if not took and not existing:
            ex("INSERT OR IGNORE INTO step_taken (case_id, item_id, step_id, taken_by) VALUES (?,?,?,?)",
               (case_id, item_id, step_id, g.user["id"]))
            log_event(case_id, f"Preluat la {st['name']}: {label}")
            mark_in_production(c)
            flash(f"Ai preluat lucrarea la „{st['name']}”. Când termini, bifează „Predat”.", "ok")
        return redirect(dest)
    if action == "untake":
        if took and not existing:
            if took["taken_by"] != g.user["id"] and not can("salaries") and g.user["role"] != "admin":
                flash("Doar cine a preluat etapa (sau administratorul) poate anula preluarea.", "error")
            else:
                ex("DELETE FROM step_taken WHERE id=?", (took["id"],))
                log_event(case_id, f"Preluare anulată la {st['name']}: {label}")
        return redirect(dest)
    if action == "skip":
        # „Sari peste” (un click): etapa nu e necesară pe acest caz. Contează ca terminată, nu se plătește.
        if not existing:
            reason = request.form.get("reason", "").strip()[:200]
            ex("""INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id, skipped, skip_reason)
                  VALUES (?,?,?,?,?,NULL,1,?)""", (case_id, item_id, step_id, st["name"], g.user["id"], reason))
            ex("DELETE FROM step_taken WHERE case_id=? AND item_id=? AND step_id=?", (case_id, item_id, step_id))
            if c["division"] == "lab" and is_design_step(st):
                sync_cam_skip(case_id, item_id, st, True)
            nxt = next((x for x in track["steps"] if not x["done"] and x["id"] != step_id), None)
            log_event(case_id, f"Sărită: {st['name']} ({label})" + (f" — {reason}" if reason else "")
                      + (f" → {nxt['name']}" if nxt else ""))
            flash(f"„{st['name']}” a fost sărită." + (f" Lucrarea e acum la „{nxt['name']}”." if nxt else " Toate etapele sunt gata."), "ok")
        return redirect(dest)
    if action == "undo":
        if not existing:
            return redirect(dest)
        if not can_undo_step(existing):
            flash("Doar cine a bifat etapa (sau administratorul) o poate debifa.", "error")
            return redirect(dest)
        if existing["work_id"]:
            ex("DELETE FROM tech_work WHERE id=?", (existing["work_id"],))
        ex("DELETE FROM step_done WHERE id=?", (existing["id"],))
        log_event(case_id, f"Etapă redeschisă: {label} — {st['name']}")
        if c["division"] == "lab" and not existing["skipped"]:
            sync_ghips_skip(case_id, item_id, st, False)
        flash(f"Etapa „{st['name']}” a fost debifată.", "ok")
        return redirect(dest)
    if existing:
        return redirect(dest)
    work_id, rate = None, step_rate(g.user, st)
    cur_step = st["currency"] if "currency" in st.keys() and st["currency"] in CURRENCIES else "MDL"
    redo = q("SELECT * FROM step_redo WHERE case_id=? AND item_id=? AND step_id=? AND closed=0 ORDER BY id DESC",
             (case_id, item_id, step_id), one=True)
    if redo:
        ex("UPDATE step_redo SET closed=1 WHERE case_id=? AND item_id=? AND step_id=? AND closed=0", (case_id, item_id, step_id))
        if not redo["paid"]:
            rate = 0  # refacerea nu se plătește a doua oară
    paid_before = False
    if rate > 0 and not (redo and redo["paid"]):
        prev = q("SELECT created_at FROM tech_work WHERE case_id=? AND item_id=? AND step_id=? AND amount>0 ORDER BY id DESC LIMIT 1",
                 (case_id, item_id, step_id), one=True)
        if not prev and q("SELECT 1 FROM step_redo WHERE case_id=? AND item_id=?", (case_id, item_id), one=True):
            # plăți vechi (dinainte de legătura cu etapa), resetate de o refacere: le găsim după denumire
            prev = q("""SELECT created_at FROM tech_work WHERE case_id=? AND step_id IS NULL AND op_name=? AND amount>0
                        ORDER BY id DESC LIMIT 1""", (case_id, f"{track['name']}: {st['name']}"), one=True)
        if prev:
            # o refacere marcată „se plătește” după plata veche deschide din nou plata pentru etapele de după ea
            later = q("SELECT paid FROM step_redo WHERE case_id=? AND item_id=? AND created_at>=? ORDER BY id DESC LIMIT 1",
                      (case_id, item_id, prev["created_at"]), one=True)
            paid_before = not (later and later["paid"])
    if paid_before:
        rate = 0  # refacere / ajustări după probă: etapa a fost deja plătită în acest caz
    if rate > 0:
        it = next((i for i in case_items(case_id) if i["id"] == item_id), None)
        if st["unit"] == "dinte":
            raw = it["teeth"] if it else c["teeth"]
            qty = float(len(teeth_set(normalize_teeth(raw))) or (it["quantity"] if it else c["quantity"]) or 1)
        elif st["unit"] == "platforma":   # bară: câte platforme (implanturi) are, din cantitatea comenzii
            qty = float((it["quantity"] if it else c["quantity"]) or 1)
        elif st["unit"] == "model":       # câte modele (arcade) s-au făcut — alese de tehnician la predare
            qty = float(max(1, min(request.form.get("qty", type=int) or model_count(case_id), 10)))
        else:
            qty = 1.0
        work_id = ex("""INSERT INTO tech_work (case_id, tech_id, operation_id, op_name, unit, qty, rate, amount, currency, created_by, done_on, item_id, step_id)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (case_id, g.user["id"], None, f"{track['name']}: {st['name']}", st["unit"], qty, rate,
                      round(qty * rate, 2), cur_step, g.user["id"], today_local().isoformat(), item_id, step_id))
    if not took:  # predat direct, fără preluare separată: preluarea se înregistrează odată cu predarea
        ex("INSERT OR IGNORE INTO step_taken (case_id, item_id, step_id, taken_by) VALUES (?,?,?,?)",
           (case_id, item_id, step_id, g.user["id"]))
    ex("INSERT OR IGNORE INTO step_done (case_id, item_id, step_id, step_name, done_by, work_id) VALUES (?,?,?,?,?,?)",
       (case_id, item_id, step_id, st["name"], g.user["id"], work_id))
    mark_in_production(c)
    if c["division"] == "lab":
        sync_ghips_skip(case_id, item_id, st, True)
    nxt = next((x for x in track["steps"] if not x["done"] and x["id"] != step_id), None)
    log_event(case_id, f"Predat: {st['name']} → {nxt['name'] if nxt else 'lucrare finalizată'} ({label})")
    flash(f"✓ Predat: {st['name']}" + (f" → {nxt['name']}" if nxt else " · lucrare finalizată") + (f" · {fmt_money(round(qty * rate, 2), cur_step)} înregistrat pentru tine" if work_id else "")
          + (" · refacere: etapa a fost deja plătită o dată în acest caz, nu se plătește din nou" if paid_before or (redo and not redo["paid"]) else ""), "ok")
    return redirect(dest)


@app.route("/cazuri/<int:case_id>/manopere", methods=["POST"])
@roles_required(*STAFF_ROLES)
def case_work_add(case_id):
    c = get_case_or_404(case_id)
    tech_id = g.user["id"]
    if can("salaries") and request.form.get("tech_id"):
        t = q("SELECT id FROM users WHERE id=? AND role IN ('tech','reception','admin')", (request.form.get("tech_id"),), one=True)
        tech_id = t["id"] if t else tech_id
    saved = record_work(c, tech_id, request.form)
    flash("Manoperă înregistrată: " + ", ".join(saved) if saved else "Bifează cel puțin o manoperă.", "ok" if saved else "error")
    back = request.form.get("back")
    return redirect(back if back and back.startswith("/") else url_for("case_detail", case_id=case_id) + "#manopere")


@app.route("/manopere/<int:work_id>/sterge", methods=["POST"])
@roles_required(*STAFF_ROLES)
def work_delete(work_id):
    w = q("SELECT * FROM tech_work WHERE id=?", (work_id,), one=True)
    if not w:
        abort(404)
    if not can("salaries") and (w["tech_id"] != g.user["id"] or w["done_on"][:7] != today_local().isoformat()[:7]):
        abort(403)  # tehnicianul își poate șterge doar propriile manopere din luna curentă
    ex("DELETE FROM tech_work WHERE id=?", (work_id,))
    log_event(w["case_id"], f"Manoperă ștearsă: {w['op_name']} ×{w['qty']:g}")
    flash("Manopera a fost ștearsă.", "ok")
    back = request.form.get("back")
    return redirect(back if back and back.startswith("/") else url_for("case_detail", case_id=w["case_id"]) + "#manopere")


def salary_base_rows(tech_id, period):
    tu = q("SELECT * FROM users WHERE id=?", (tech_id,), one=True)
    cross = "lab" in user_divs(tu) if tu else False   # tehnician 1LAB care lucrează și pe cazuri 1LAB CAM
    tag = lambda div: "pentru 1LAB CAM · " if cross and div == "cam" else ""
    rows = q("""SELECT w.*, c.code, c.patient_code, c.teeth, c.division, COALESCE(NULLIF(d.clinic,''), d.name) AS client
                FROM tech_work w JOIN cases c ON c.id=w.case_id JOIN users d ON d.id=c.doctor_id
                WHERE w.tech_id=? AND w.done_on BETWEEN ? AND ? ORDER BY w.done_on, w.id""",
             (tech_id, period["start"], period["end"]))
    base = [dict(work_id=r["id"], case_id=r["case_id"], date=fmt_d(r["done_on"]), code=r["code"], patient=r["patient_code"],
                 client=r["client"], work=tag(r["division"]) + r["op_name"], teeth=normalize_teeth(r["teeth"]) if r["unit"] == "dinte" else "",
                 qty=r["qty"], rate=r["rate"], currency=r["currency"], hidden=False) for r in rows]
    if tu and tu["salaried"] and float(tu["fixed_salary"] or 0) > 0:
        out = base + salary_step_rows(tech_id, period)   # la salariu fix: se vede tot ce a lucrat, cu 0
    else:
        out = [r for r in base if float(r["rate"] or 0) > 0]   # plătit pe etape: rândurile cu 0.00 nu apar
    out.sort(key=lambda r: (r["date"][6:10], r["date"][3:5], r["date"][:2]))  # dd.mm.yyyy → cronologic
    return fixed_salary_rows(tech_id, period) + out


def fixed_salary_months(period):
    """Câte luni de salariu intră în perioadă: o lună întreagă = 1; o bucată de lună = zilele ei / zilele lunii."""
    import calendar
    start, end = period["start"], period["end"]
    start = start if isinstance(start, date) else datetime.strptime(str(start), "%Y-%m-%d").date()
    end = end if isinstance(end, date) else datetime.strptime(str(end), "%Y-%m-%d").date()
    total, y, m = 0.0, start.year, start.month
    while (y, m) <= (end.year, end.month):
        dim = calendar.monthrange(y, m)[1]
        a = max(start, date(y, m, 1))
        b = min(end, date(y, m, dim))
        total += ((b - a).days + 1) / dim
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return round(total, 2)


def fixed_salary_rows(tech_id, period):
    t = q("SELECT salaried, fixed_salary, fixed_currency FROM users WHERE id=?", (tech_id,), one=True)
    if not t or not t["salaried"] or not t["fixed_salary"]:
        return []
    months = fixed_salary_months(period)
    return [dict(work_id="fix", case_id=None, date=fmt_d(str(period["start"])), code="", patient="", client="",
                 work="Salariu fix" + ("" if months == 1 else f" ({months:g} luni)"), teeth="",
                 qty=months, rate=float(t["fixed_salary"]), currency=t["fixed_currency"] or "MDL", hidden=False, fixed=True)]


def salary_step_rows(tech_id, period):
    """Etapele bifate fără plată separată (tehnician la salariu fix sau etapă fără cost) — apar în raport cu 0,
    ca să se vadă tot ce a lucrat. Etapele sărite („Sari peste”) nu apar deloc. work_id negativ = id-ul bifei, ca să nu se amestece cu manoperele."""
    out = []
    for d in q("""SELECT d.*, c.code, c.patient_code, c.teeth AS case_teeth, c.quantity AS case_qty,
                         COALESCE(NULLIF(u.clinic,''), u.name) AS client, i.teeth AS item_teeth, i.quantity AS item_qty,
                         COALESCE(w1.name, w2.name, 'Lucrare') AS wt_name, s.unit
                  FROM step_done d JOIN cases c ON c.id=d.case_id JOIN users u ON u.id=c.doctor_id
                  LEFT JOIN case_items i ON i.id=d.item_id LEFT JOIN work_types w1 ON w1.id=i.work_type_id
                  LEFT JOIN work_types w2 ON w2.id=c.work_type_id LEFT JOIN work_steps s ON s.id=d.step_id
                  WHERE d.done_by=? AND d.work_id IS NULL AND COALESCE(d.skipped, 0)=0
                    AND date(d.done_at) BETWEEN ? AND ? ORDER BY d.done_at, d.id""",
               (tech_id, period["start"], period["end"])):
        teeth = normalize_teeth(d["item_teeth"] if d["item_id"] else d["case_teeth"])
        per_tooth = (d["unit"] or "dinte") == "dinte"
        qty = (len(teeth_set(teeth)) or (d["item_qty"] if d["item_id"] else d["case_qty"]) or 1) if per_tooth else \
            (((d["item_qty"] if d["item_id"] else d["case_qty"]) or 1) if d["unit"] == "platforma" else 2 if d["unit"] == "model" else 1)
        out.append(dict(work_id=-d["id"], case_id=d["case_id"], date=fmt_d(d["done_at"][:10]), code=d["code"],
                        patient=d["patient_code"], client=d["client"], work=f"{d['wt_name']}: {d['step_name']}",
                        teeth=teeth if per_tooth else "", qty=float(qty), rate=0.0, currency="MDL", hidden=False))
    return out


def salary_edit(tech_id, period):
    import json
    r = q("SELECT * FROM salary_edits WHERE tech_id=? AND period_start=? AND period_end=?",
          (tech_id, period["start"], period["end"]), one=True)
    if not r:
        return None
    e = json.loads(r["data"])
    e["updated_at"] = r["updated_at"]
    return e


def salary_data(tech_id, period, use_edit=True):
    tech = q("SELECT * FROM users WHERE id=? AND role IN ('tech','reception','admin')", (tech_id,), one=True)
    if not tech:
        abort(404)
    base = salary_base_rows(tech_id, period)
    edit = salary_edit(tech_id, period) if use_edit else None
    new_rows = []
    if edit:
        known = set(edit.get("work_ids") or [])
        new_rows = [r for r in base if r["work_id"] not in known]  # manopere înregistrate după editare
        rows = edit["rows"] + [dict(r, new=True) for r in new_rows]
    else:
        rows = base
    out, totals, summ = [], {}, {}
    for r in rows:
        if r.get("hidden"):
            continue
        total = round(r["qty"] * r["rate"], 2)
        out.append(dict(r, nr=len(out) + 1, total=total))
        totals[r["currency"]] = round(totals.get(r["currency"], 0) + total, 2)
        k = (r["work"], r["rate"], r["currency"])
        sm = summ.setdefault(k, dict(work=r["work"], rate=r["rate"], currency=r["currency"], qty=0, total=0))
        sm["qty"] += r["qty"]
        sm["total"] += total
    return dict(tech=tech, rows=out, totals=totals, summary=sorted(summ.values(), key=lambda x: -x["total"]),
                period=period["text"], label=period["label"], key=period["key"], month_label=period["label"],
                note=(edit or {}).get("note", ""), edited=bool(edit), edited_at=(edit or {}).get("updated_at"),
                new_since_edit=len(new_rows), generated=now_local().strftime("%d.%m.%Y %H:%M"),
                lab=reports.lab_for("cam" if user_divs(tech) == ["cam"] else "lab"))


@app.route("/salarizare/<int:tech_id>/editeaza", methods=["GET", "POST"])
@perm_required("salaries")
def salary_edit_view(tech_id):
    import json
    p = report_period()
    d = salary_data(tech_id, p)
    args = {"de": p["start"], "pana": p["end"]}
    key = (tech_id, p["start"], p["end"])
    if request.method == "POST":
        f = request.form
        if f.get("action") == "reset":
            ex("DELETE FROM salary_edits WHERE tech_id=? AND period_start=? AND period_end=?", key)
            flash("Raportul a revenit la manoperele înregistrate.", "ok")
            return redirect(url_for("salary_view", tech_id=tech_id, **args))
        rows = []
        try:
            n = min(int(f.get("n") or 0), 3000)
        except ValueError:
            abort(400)
        for i in range(n):
            g_ = lambda k: (f.get(f"r{i}_{k}") or "").strip()
            if g_("deleted") == "1" or (not g_("work") and not g_("rate")):
                continue
            try:
                qty = float(g_("qty").replace(",", ".") or 1)
                rate = float(g_("rate").replace(",", ".").replace(" ", "") or 0)
            except ValueError:
                flash(f"Rândul „{g_('work') or i + 1}”: cantitatea și tariful trebuie să fie numere.", "error")
                return redirect(url_for("salary_edit_view", tech_id=tech_id, **args))
            wid, cid = g_("work_id"), g_("case_id")
            rows.append(dict(work_id=int(wid) if wid.isdigit() else None, case_id=int(cid) if cid.isdigit() else None,
                             date=g_("date")[:20], code=g_("code")[:40], patient=g_("patient")[:80], client=g_("client")[:120],
                             work=g_("work")[:200] or "—", teeth=g_("teeth")[:120], qty=qty, rate=round(rate, 2),
                             currency=g_("currency") if g_("currency") in CURRENCIES else "MDL", hidden=g_("hidden") == "1"))
        data = dict(rows=rows, note=f.get("note", "").strip()[:2000],
                    work_ids=[r["work_id"] for r in salary_base_rows(tech_id, p)])
        get_db().execute("""INSERT INTO salary_edits (tech_id, period_start, period_end, data, updated_by) VALUES (?,?,?,?,?)
                            ON CONFLICT(tech_id, period_start, period_end) DO UPDATE SET data=excluded.data,
                            updated_by=excluded.updated_by, updated_at=datetime('now')""",
                         (*key, json.dumps(data, ensure_ascii=False), g.user["id"]))
        get_db().commit()
        flash("Raportul a fost salvat. PDF-ul și Excel-ul folosesc acum varianta editată.", "ok")
        return redirect(url_for("salary_view", tech_id=tech_id, **args))
    edit = salary_edit(tech_id, p)
    if edit:
        known = set(edit.get("work_ids") or [])
        rows = edit["rows"] + [r for r in salary_base_rows(tech_id, p) if r["work_id"] not in known]
    else:
        rows = salary_base_rows(tech_id, p)
    return render_template("salary_edit.html", d=d, p=p, rows=rows, note=(edit or {}).get("note", ""),
                           edited=bool(edit), args=args)


@app.route("/admin/salarizare")
@perm_required("salaries")
def admin_salaries():
    p = report_period()
    techs = q("""SELECT u.id, u.name, u.role, u.active, u.salaried, u.fixed_salary, u.fixed_currency,
                        COUNT(w.id) AS n, COUNT(DISTINCT w.case_id) AS n_cases,
                        COALESCE(SUM(w.amount),0) AS total
                 FROM users u LEFT JOIN tech_work w ON w.tech_id=u.id AND w.done_on BETWEEN ? AND ?
                 WHERE u.role IN ('tech','reception','admin')
                 GROUP BY u.id, u.name, u.role, u.active, u.salaried, u.fixed_salary, u.fixed_currency
                 HAVING u.active=1 OR COUNT(w.id)>0 ORDER BY u.role='admin', u.name""", (p["start"], p["end"]))
    p_months = fixed_salary_months(p)
    techs = [dict(t) for t in techs]
    for t in techs:  # totalul din raport, inclusiv modificările manuale (bonusuri, rețineri)
        d = salary_data(t["id"], p)
        t["totals"], t["edited"] = {k: v for k, v in d["totals"].items() if v}, d["edited"]
    grand = {}
    for t in techs:
        for k, v in t["totals"].items():
            grand[k] = round(grand.get(k, 0) + v, 2)
    return render_template("admin/salaries.html", p=p, techs=techs, presets=report_presets(), grand=grand,
                           currencies=CURRENCIES, p_months=p_months)


@app.route("/admin/salarizare/fix/<int:tech_id>", methods=["POST"])
@perm_required("salaries")
def admin_fixed_salary(tech_id):
    """Salariul fix lunar, pus direct din „Salarizare tehnicieni”. Gol = fără salariu fix (plătit pe etape)."""
    t = q("SELECT * FROM users WHERE id=? AND role IN ('tech','reception','admin')", (tech_id,), one=True)
    if not t:
        abort(404)
    if t["is_owner"] and not g.user["is_owner"]:
        abort(403)
    amount = parse_price(request.form.get("fixed_salary"))
    ex("UPDATE users SET fixed_salary=?, fixed_currency=?, salaried=? WHERE id=?",
       (amount, request.form.get("fixed_currency") if request.form.get("fixed_currency") in CURRENCIES else "MDL",
        1 if amount else 0, tech_id))
    flash(f"{t['name']}: " + (f"salariu fix {fmt_money(amount, request.form.get('fixed_currency') or 'MDL')} pe lună. Etapele bifate nu se mai plătesc separat."
                              if amount else "fără salariu fix, plătit pe etape."), "ok")
    return redirect(request.form.get("next") or url_for("admin_salaries"))


@app.route("/salarizare/<int:tech_id>")
@roles_required(*STAFF_ROLES)
def salary_view(tech_id):
    if not can("salaries") and (tech_id != g.user["id"] or not sees_own_pay()):
        abort(404)
    p = report_period() if (request.args.get("de") or request.args.get("luna") or can("salaries")) else _this_month()
    return render_template("salary_view.html", d=salary_data(tech_id, p), p=p, presets=report_presets())


def _this_month():
    t = today_local()
    a, b = _month_bounds(t.year, t.month)
    import reports
    return dict(start=a.isoformat(), end=b.isoformat(), label=reports.month_label(a.strftime("%Y-%m")), key=a.strftime("%Y-%m"),
                full_month=True, text=f"{a:%d.%m.%Y} – {b:%d.%m.%Y}")


@app.route("/manoperele-mele")
@roles_required(*STAFF_ROLES)
def my_work():
    if not sees_own_pay():
        abort(404)
    return redirect(url_for("admin_salaries") if can("salaries") else url_for("salary_view", tech_id=g.user["id"]))


@app.route("/salarizare/<int:tech_id>.<fmt>")
@roles_required(*STAFF_ROLES)
def salary_file(tech_id, fmt):
    import reports
    if fmt not in ("pdf", "xlsx") or (not can("salaries") and (tech_id != g.user["id"] or not sees_own_pay())):
        abort(404)
    p = report_period() if (request.args.get("de") or request.args.get("luna")) else _this_month()
    d = salary_data(tech_id, p)
    body = reports.build_salary_pdf(d) if fmt == "pdf" else reports.build_salary_xlsx(d)
    mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return send_file(io.BytesIO(body), mimetype=mime, as_attachment=True, download_name=reports.salary_filename(d, fmt))


@app.route("/admin/salarizare.zip")
@perm_required("salaries")
def admin_salaries_zip():
    import reports
    import zipfile
    p = report_period()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for t in q("""SELECT DISTINCT tech_id FROM tech_work WHERE done_on BETWEEN ? AND ?""", (p["start"], p["end"])):
            d = salary_data(t["tech_id"], p)
            z.writestr(reports.salary_filename(d, "pdf"), reports.build_salary_pdf(d))
            z.writestr(reports.salary_filename(d, "xlsx"), reports.build_salary_xlsx(d))
    return send_file(io.BytesIO(buf.getvalue()), mimetype="application/zip", as_attachment=True,
                     download_name=f"Salarizare_{p['key']}.zip")


# Etapele unei lucrări într-un rând („Creare model → Design CAD · 60 → …”)
STEP_FLOW_SQL = ("""(SELECT string_agg(s.name || CASE WHEN s.price > 0 THEN ' · ' || rtrim(to_char(s.price, 'FM999999990.99'), '.') || CASE WHEN s.currency='EUR' THEN ' €' ELSE '' END ELSE '' END,
                     ' → ' ORDER BY s.pos, s.id) FROM work_steps s WHERE s.work_type_id=w.id AND s.active=1)""" if dbmod.IS_PG else
                 """(SELECT GROUP_CONCAT(name, ' → ') FROM (SELECT name || CASE WHEN s.price > 0 THEN ' · ' || printf('%g', s.price) || CASE WHEN s.currency='EUR' THEN ' €' ELSE '' END ELSE '' END AS name
                     FROM work_steps s WHERE s.work_type_id=w.id AND s.active=1 ORDER BY pos, id))""")


@app.route("/admin/etape", methods=["GET", "POST"])
@perm_required("price_list", "salaries")
def admin_steps():
    if request.method == "POST":
        f = request.form
        name = f.get("name", "").strip()[:120]
        if not name:
            flash("Scrie denumirea lucrării sau a serviciului.", "error")
            return redirect(url_for("admin_steps"))
        wt_id = ex("INSERT INTO work_types (name, unit, price, currency, category, division) VALUES (?,?,0,'MDL',?,?)",
                   (name, f.get("unit", "").strip()[:30] or "element", f.get("category", "").strip()[:60], cur_div()))
        first = f.get("step", "").strip()[:80] or (name[:80] if cur_div() == "cam" else "")
        if first:
            ex("INSERT INTO work_steps (work_type_id, name, pos, price, unit, currency) VALUES (?,?,0,?,?,?)",
               (wt_id, first, parse_price(f.get("price")), f.get("sunit") if f.get("sunit") in STEP_UNITS else "dinte",
                f.get("scur") if f.get("scur") in CURRENCIES else "EUR"))
        elif cur_div() == "lab":
            insert_flow(get_db(), wt_id, suggest_flow(name))
            get_db().commit()
        flash(f"„{name}” a fost adăugat. Adaugă etapele și tarifele de bază; prețul pentru clienți se pune în lista de prețuri.", "ok")
        return redirect(url_for("admin_steps_edit", wt_id=wt_id))
    wts = q(f"""SELECT w.*, (SELECT COUNT(*) FROM work_steps s WHERE s.work_type_id=w.id AND s.active=1) AS n_steps,
                      {STEP_FLOW_SQL} AS flow
               FROM work_types w WHERE w.division=? AND w.deleted=0
               ORDER BY w.category = 'Colaborare laboratoare', w.category, w.active DESC, w.id""",
            (cur_div(),))
    wts = cat_sorted(wts, cur_div())
    div = cur_div()
    techs = [t for t in q("""SELECT u.*, (SELECT COUNT(*) FROM step_rates r JOIN work_steps s ON s.id=r.step_id
                                            JOIN work_types w ON w.id=s.work_type_id
                                            WHERE r.tech_id=u.id AND w.division=?) AS n_custom FROM users u
                             WHERE u.role IN ('tech','reception','admin') AND u.active=1 ORDER BY u.role='tech' DESC, u.name""", (div,))
             if div in user_divs(t)] if can("salaries") else []
    cats = sorted({w["category"] for w in wts if w["category"]})
    depts = q("""SELECT d.*, (SELECT COUNT(*) FROM work_steps s WHERE s.dept_id=d.id AND s.active=1) AS n_steps,
                        (SELECT COUNT(*) FROM users u WHERE u.active=1 AND (','||u.depts||',') LIKE ('%,'||d.id||',%')) AS n_users
                 FROM departments d WHERE d.division=? AND d.active=1 ORDER BY d.pos, d.id""", (cur_div(),))
    return render_template("admin/steps.html", wts=wts, techs=techs, cats=cats, units=STEP_UNITS, currencies=CURRENCIES,
                           depts=depts)


# Ordinea categoriilor de lucrări (aleasă din „Etape și manopere”), pe fiecare parte (1LAB / 1LAB CAM)
def cat_order(div):
    key = f"_cat_order_{div}"
    if _rc_ok() and key in g:
        return g.get(key)
    row = q("SELECT v FROM app_meta WHERE k=?", (f"cat_order:{div}",), one=True)
    if _rc_ok():
        try:
            setattr(g, key, json.loads(row["v"]) if row else [])
        except (ValueError, TypeError):
            setattr(g, key, [])
        return g.get(key)
    try:
        return json.loads(row["v"]) if row else []
    except (ValueError, TypeError):
        return []


def cat_sorted(rows, div):
    """Sortează lucrările după ordinea categoriilor; în interiorul categoriei rămâne ordinea primită."""
    order = cat_order(div)
    seen = []
    for r in rows:
        if r["category"] not in seen:
            seen.append(r["category"])
    rank = {c: i for i, c in enumerate([c for c in order if c in seen] + [c for c in seen if c not in order])}
    return sorted(rows, key=lambda r: (rank.get(r["category"], 999), r["pos"] if "pos" in r.keys() else 0))


@app.route("/admin/etape/lucrare/muta", methods=["POST"])
@perm_required("price_list")
def admin_work_type_move():
    """Mută o lucrare mai sus / mai jos în categoria ei (ordinea apare și în lista de prețuri și la comenzi noi)."""
    wt = q("SELECT * FROM work_types WHERE id=? AND division=?", (request.form.get("id"), cur_div()), one=True)
    if wt:
        rows = cat_sorted(q("""SELECT * FROM work_types WHERE division=? AND deleted=0 AND category=?
                               ORDER BY category = 'Colaborare laboratoare', category, active DESC, id""",
                            (cur_div(), wt["category"])), cur_div())
        ids = [r["id"] for r in rows]
        i = ids.index(wt["id"])
        j = i - 1 if request.form.get("dir") == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            for n, x in enumerate(ids):
                ex("UPDATE work_types SET pos=? WHERE id=?", (n, x))
    return redirect(url_for("admin_steps") + f"#wt{request.form.get('id')}")


@app.route("/admin/departamente", methods=["POST"])
@perm_required("price_list")
def admin_departments():
    f, div = request.form, cur_div()
    a = f.get("action")
    if a == "add" and f.get("name", "").strip():
        pos = (q("SELECT MAX(pos) AS m FROM departments WHERE division=?", (div,), one=True)["m"] or 0) + 1
        ex("INSERT INTO departments (name, pos, division) VALUES (?,?,?)", (f["name"].strip()[:60], pos, div))
        flash(f"Departamentul „{f['name'].strip()}” a fost adăugat.", "ok")
    elif a == "rename" and f.get("name", "").strip():
        ex("UPDATE departments SET name=? WHERE id=? AND division=?", (f["name"].strip()[:60], f.get("id"), div))
        flash("Departamentul a fost redenumit.", "ok")
    elif a == "delete":
        ex("UPDATE departments SET active=0 WHERE id=? AND division=?", (f.get("id"), div))
        ex("UPDATE work_steps SET dept_id=NULL WHERE dept_id=?", (f.get("id"),))
        flash("Departamentul a fost șters; etapele lui au rămas fără departament.", "ok")
    return redirect(url_for("admin_steps") + "#departamente")


@app.route("/admin/etape/categorie/muta", methods=["POST"])
@perm_required("price_list")
def admin_category_move():
    div, cat, d = cur_div(), request.form.get("cat", ""), request.form.get("dir")
    cats = []
    for w in cat_sorted(q("""SELECT category FROM work_types WHERE division=? AND deleted=0
                                ORDER BY category = 'Colaborare laboratoare', category, id""", (div,)), div):
        if w["category"] not in cats:
            cats.append(w["category"])
    if cat in cats:
        i = cats.index(cat)
        j = i - 1 if d == "up" else i + 1
        if 0 <= j < len(cats):
            cats[i], cats[j] = cats[j], cats[i]
            ex("DELETE FROM app_meta WHERE k=?", (f"cat_order:{div}",))
            ex("INSERT INTO app_meta (k, v) VALUES (?,?)", (f"cat_order:{div}", json.dumps(cats, ensure_ascii=False)))
    return redirect(url_for("admin_steps") + "#lista")


@app.route("/admin/etape/categorie", methods=["POST"])
@perm_required("price_list")
def admin_category_rename():
    """Redenumește o categorie: se schimbă la toate lucrările din ea (și în lista de prețuri)."""
    old, new = request.form.get("old", ""), request.form.get("new", "").strip()[:60]
    if not new:
        flash("Denumirea categoriei nu poate fi goală.", "error")
    elif new != old:
        ex("UPDATE work_types SET category=? WHERE division=? AND category=?", (new, cur_div(), old))
        order = [new if c == old else c for c in cat_order(cur_div())]
        order = [c for i, c in enumerate(order) if c not in order[:i]]
        ex("DELETE FROM app_meta WHERE k=?", (f"cat_order:{cur_div()}",))
        ex("INSERT INTO app_meta (k, v) VALUES (?,?)", (f"cat_order:{cur_div()}", json.dumps(order, ensure_ascii=False)))
        flash(f"Categoria „{old}” se numește acum „{new}”.", "ok")
    return redirect(url_for("admin_steps"))


@app.route("/admin/etape/sterge", methods=["POST"])
@perm_required("price_list")
def admin_work_types_delete():
    """Șterge mai multe tipuri de lucrări odată. Cele folosite deja pe cazuri dispar din liste și din comenzi noi,
    dar rămân în istoricul cazurilor vechi; cele nefolosite se șterg de tot."""
    ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
    gone = hidden = 0
    for wt in q(f"SELECT * FROM work_types WHERE division=? AND id IN ({','.join('?' * len(ids)) or 'NULL'})", (cur_div(), *ids)):
        used = q("""SELECT 1 FROM cases WHERE work_type_id=? UNION SELECT 1 FROM case_items WHERE work_type_id=?
                    UNION SELECT 1 FROM step_done d JOIN work_steps s ON s.id=d.step_id WHERE s.work_type_id=? LIMIT 1""",
                 (wt["id"], wt["id"], wt["id"]), one=True)
        if used:
            ex("UPDATE work_types SET deleted=1, active=0 WHERE id=?", (wt["id"],))
            ex("UPDATE work_steps SET active=0 WHERE work_type_id=?", (wt["id"],))
            hidden += 1
        else:
            for sql in ("DELETE FROM step_rates WHERE step_id IN (SELECT id FROM work_steps WHERE work_type_id=?)",
                        "DELETE FROM step_taken WHERE step_id IN (SELECT id FROM work_steps WHERE work_type_id=?)",
                        "DELETE FROM step_redo WHERE step_id IN (SELECT id FROM work_steps WHERE work_type_id=?)",
                        "DELETE FROM work_steps WHERE work_type_id=?", "DELETE FROM client_prices WHERE work_type_id=?",
                        "DELETE FROM work_types WHERE id=?"):
                ex(sql, (wt["id"],))
            gone += 1
    if gone or hidden:
        flash(f"Șterse: {gone + hidden}." + (f" {hidden} erau folosite pe cazuri: rămân doar în istoricul acelor cazuri." if hidden else ""), "ok")
    nxt = request.form.get("next", "")
    return redirect(nxt if nxt.startswith("/admin/") else url_for("admin_steps"))


@app.route("/admin/etape/<int:wt_id>", methods=["GET", "POST"])
@perm_required("price_list", "salaries")
def admin_steps_edit(wt_id):
    wt = q("SELECT * FROM work_types WHERE id=?", (wt_id,), one=True)
    if not wt:
        abort(404)
    if request.method == "POST":
        f = request.form
        action = f.get("action")
        steps = q("SELECT * FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (wt_id,))
        price = parse_price(f.get("price"))
        unit = f.get("unit") if f.get("unit") in STEP_UNITS else "dinte"
        if action == "rename":
            name = f.get("wt_name", "").strip()[:120]
            if not name:
                flash("Denumirea nu poate fi goală.", "error")
            else:
                ex("UPDATE work_types SET name=?, category=?, unit=?, gate=? WHERE id=?",
                   (name, f.get("wt_category", "").strip()[:60], f.get("wt_unit", "").strip()[:30] or wt["unit"],
                    1 if f.get("wt_gate") else 0, wt_id))
                if name != wt["name"]:
                    flash(f"Denumirea a fost schimbată: „{wt['name']}” → „{name}”. Cazurile vechi o arată pe cea nouă.", "ok")
                else:
                    flash("Salvat.", "ok")
            return redirect(url_for("admin_steps_edit", wt_id=wt_id))
        if action == "reorder":
            # ordinea nouă, trimisă la tragerea unei etape de mâner (⠿); răspuns JSON, pagina nu se reîncarcă
            ids = [int(x) for x in f.get("order", "").split(",") if x.strip().isdigit()]
            mine = {st["id"] for st in steps}
            if set(ids) != mine:
                return jsonify(ok=False, error="Lista s-a schimbat între timp. Reîncarcă pagina."), 409
            for n, i in enumerate(ids):
                ex("UPDATE work_steps SET pos=? WHERE id=? AND work_type_id=?", (n, i, wt_id))
            return jsonify(ok=True)
        if action == "saveall":
            changed = 0
            for st in steps:
                if f"name_{st['id']}" not in f:
                    continue
                nm = f.get(f"name_{st['id']}", "").strip()[:80] or st["name"]
                pr = parse_price(f.get(f"price_{st['id']}"))
                un = f.get(f"unit_{st['id']}") if f.get(f"unit_{st['id']}") in STEP_UNITS else st["unit"]
                cu = f.get(f"cur_{st['id']}") if f.get(f"cur_{st['id']}") in CURRENCIES else st["currency"]
                dp = (int(f.get(f"dept_{st['id']}")) if (f.get(f"dept_{st['id']}") or "").isdigit() else None) \
                    if f"dept_{st['id']}" in f else st["dept_id"]
                if (nm, pr, un, cu, dp) != (st["name"], st["price"], st["unit"], st["currency"], st["dept_id"]):
                    ex("UPDATE work_steps SET name=?, price=?, unit=?, currency=?, dept_id=? WHERE id=? AND work_type_id=?",
                       (nm, pr, un, cu, dp, st["id"], wt_id))
                    changed += 1
            added = f.get("new_name", "").strip()[:80]
            if added:
                ex("INSERT INTO work_steps (work_type_id, name, pos, price, unit, currency, dept_id) VALUES (?,?,?,?,?,?,?)",
                   (wt_id, added, (steps[-1]["pos"] + 1) if steps else 0, parse_price(f.get("new_price")),
                    f.get("new_unit") if f.get("new_unit") in STEP_UNITS else "dinte",
                    f.get("new_cur") if f.get("new_cur") in CURRENCIES else "EUR",
                    int(f.get("new_dept")) if (f.get("new_dept") or "").isdigit() else None))
            msg = [f"{changed} etape modificate" if changed else "", f"etapa „{added}” adăugată" if added else ""]
            flash("Salvat: " + ", ".join(m for m in msg if m) + "." if any(msg) else "Nimic de schimbat.", "ok")
            return redirect(url_for("admin_steps_edit", wt_id=wt_id))
        if action == "add" and f.get("name", "").strip():
            pos = (steps[-1]["pos"] + 1) if steps else 0
            ex("INSERT INTO work_steps (work_type_id, name, pos, price, unit, currency) VALUES (?,?,?,?,?,'EUR')",
               (wt_id, f["name"].strip()[:80], pos, price, unit))
            flash("Etapa a fost adăugată.", "ok")
        elif action == "edit":
            ex("UPDATE work_steps SET name=?, price=?, unit=? WHERE id=? AND work_type_id=?",
               (f.get("name", "").strip()[:80] or "Etapă", price, unit, f.get("id"), wt_id))
            flash("Etapa a fost salvată.", "ok")
        elif action == "delete":
            # păstrăm etapa în istoric (cazurile care au bifat-o), doar nu mai apare
            ex("UPDATE work_steps SET active=0 WHERE id=? AND work_type_id=?", (f.get("id"), wt_id))
            flash("Etapa a fost scoasă din flux.", "ok")
        elif action == "delete_many":
            ids = [int(x) for x in f.getlist("ids") if x.isdigit()]
            for i in ids:
                ex("UPDATE work_steps SET active=0 WHERE id=? AND work_type_id=?", (i, wt_id))
            flash(f"Etape șterse: {len(ids)}.", "ok")
        elif action in ("up", "down"):
            ids = [x["id"] for x in steps]
            try:
                i = ids.index(int(f.get("id")))
            except (ValueError, TypeError):
                i = -1
            j = i - 1 if action == "up" else i + 1
            if i >= 0 and 0 <= j < len(ids):
                ids[i], ids[j] = ids[j], ids[i]
                for k, sid in enumerate(ids):
                    ex("UPDATE work_steps SET pos=? WHERE id=?", (k, sid))
        elif action in ("copy", "suggest"):
            if action == "copy":
                src = q("SELECT * FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (f.get("from"),))
                if src:
                    ex("UPDATE work_steps SET active=0 WHERE work_type_id=?", (wt_id,))
                    for k, x in enumerate(src):
                        ex("INSERT INTO work_steps (work_type_id, name, pos, price, unit, currency, dept_id) VALUES (?,?,?,?,?,?,?)",
                           (wt_id, x["name"], k, x["price"], x["unit"], x["currency"] or "EUR", x["dept_id"]))
            else:
                ex("UPDATE work_steps SET active=0 WHERE work_type_id=?", (wt_id,))
                insert_flow(get_db(), wt_id, suggest_flow(wt["name"]))
                get_db().commit()
            flash("Etapele au fost înlocuite.", "ok")
        return redirect(url_for("admin_steps_edit", wt_id=wt_id))
    steps = q("SELECT * FROM work_steps WHERE work_type_id=? AND active=1 ORDER BY pos, id", (wt_id,))
    others = q("""SELECT w.id, w.name FROM work_types w WHERE w.id!=? AND w.active=1 AND w.division=?
                  AND EXISTS (SELECT 1 FROM work_steps s WHERE s.work_type_id=w.id AND s.active=1) ORDER BY w.name""", (wt_id, wt["division"]))
    cats = [r["category"] for r in q("SELECT DISTINCT category FROM work_types WHERE division=? AND category<>'' ORDER BY category",
                                     (wt["division"],))]
    return render_template("admin/steps_edit.html", wt=wt, steps=steps, others=others, units=STEP_UNITS, cats=cats,
                           currencies=CURRENCIES, depts=departments(wt["division"]))


@app.route("/admin/etape/tehnician/<int:tech_id>", methods=["GET", "POST"])
@perm_required("salaries")
def admin_step_rates(tech_id):
    tech = q("SELECT * FROM users WHERE id=? AND role IN ('tech','reception','admin')", (tech_id,), one=True)
    if not tech:
        abort(404)
    steps = q("""SELECT s.*, w.name AS wt_name, w.category FROM work_steps s JOIN work_types w ON w.id=s.work_type_id
                 WHERE s.active=1 AND w.active=1 AND w.division=?
                 ORDER BY w.category = 'Colaborare laboratoare', w.category, w.id, s.pos, s.id""", (cur_div(),))
    if request.method == "POST":
        f = request.form
        try:
            coef = float((f.get("coef") or "1").replace(",", "."))
        except ValueError:
            coef = 1.0
        coef = max(0.0, min(coef, 10.0))
        if tech["role"] == "admin" and not is_owner() and tech_id != g.user["id"]:
            abort(403)  # tarifele altor administratori le schimbă doar administratorul principal
        ex("UPDATE users SET step_coef=?, salaried=?, fixed_salary=?, fixed_currency=? WHERE id=?",
           (coef, 1 if f.get("salaried") else 0, parse_price(f.get("fixed_salary")),
            f.get("fixed_currency") if f.get("fixed_currency") in CURRENCIES else "MDL", tech_id))
        n = 0
        for st in steps:
            v = parse_price(f.get(f"p_{st['id']}"))
            if v is None:
                ex("DELETE FROM step_rates WHERE tech_id=? AND step_id=?", (tech_id, st["id"]))
            else:
                ex("""INSERT INTO step_rates (tech_id, step_id, price) VALUES (?,?,?)
                      ON CONFLICT (tech_id, step_id) DO UPDATE SET price=excluded.price""", (tech_id, st["id"], v))
                n += 1
        flash(f"Tarifele lui {tech['name']} au fost salvate." + (f" {n} etape cu tarif personal." if n else ""), "ok")
        return redirect(url_for("admin_step_rates", tech_id=tech_id))
    custom = {r["step_id"]: r["price"] for r in q("SELECT * FROM step_rates WHERE tech_id=?", (tech_id,))}
    return render_template("admin/step_rates.html", tech=tech, steps=steps, custom=custom, units=STEP_UNITS)


@app.route("/admin/manopere", methods=["GET", "POST"])
@perm_required("salaries")
def admin_operations():
    if request.method == "POST":
        f = request.form
        action = f.get("action")
        try:
            price = float((f.get("price") or "0").replace(",", "."))
        except ValueError:
            price = 0
        unit = f.get("unit") if f.get("unit") in OP_UNITS else "dinte"
        stage = f.get("stage") if f.get("stage") in STAGE_KEYS else ""
        if action == "add" and f.get("name", "").strip():
            pos = (q("SELECT MAX(pos) m FROM operations", one=True)["m"] or 0) + 1
            ex("INSERT INTO operations (name, unit, price, stage, pos) VALUES (?,?,?,?,?)",
               (f["name"].strip()[:120], unit, max(price, 0), stage, pos))
            flash("Manopera a fost adăugată.", "ok")
        elif action == "edit":
            ex("UPDATE operations SET name=?, unit=?, price=?, stage=? WHERE id=?",
               (f.get("name", "").strip()[:120] or "Manoperă", unit, max(price, 0), stage, f.get("id")))
            flash("Manopera a fost salvată.", "ok")
        elif action == "toggle":
            ex("UPDATE operations SET active=1-active WHERE id=?", (f.get("id"),))
        return redirect(url_for("admin_operations"))
    ops = q("""SELECT o.*, (SELECT COUNT(*) FROM tech_rates r WHERE r.operation_id=o.id) AS n_custom
               FROM operations o ORDER BY o.active DESC, o.pos, o.id""")
    techs = q("""SELECT u.id, u.name, (SELECT COUNT(*) FROM tech_rates r WHERE r.tech_id=u.id) AS n_custom
                 FROM users u WHERE u.role='tech' AND u.active=1 ORDER BY u.name""")
    return render_template("admin/operations.html", ops=ops, techs=techs, units=OP_UNITS)


@app.route("/admin/manopere/tehnician/<int:tech_id>", methods=["GET", "POST"])
@perm_required("salaries")
def admin_tech_rates(tech_id):
    tech = q("SELECT * FROM users WHERE id=? AND role IN ('tech','reception','admin')", (tech_id,), one=True)
    if not tech:
        abort(404)
    ops = q("SELECT * FROM operations WHERE active=1 ORDER BY pos, id")
    if request.method == "POST":
        n = 0
        for o in ops:
            raw = (request.form.get(f"p_{o['id']}") or "").strip().replace(",", ".")
            if raw == "":
                ex("DELETE FROM tech_rates WHERE tech_id=? AND operation_id=?", (tech_id, o["id"]))
                continue
            try:
                v = max(float(raw), 0)
            except ValueError:
                continue
            ex("""INSERT INTO tech_rates (tech_id, operation_id, price) VALUES (?,?,?)
                  ON CONFLICT (tech_id, operation_id) DO UPDATE SET price=excluded.price""", (tech_id, o["id"], v))
            n += 1
        flash(f"Tarifele lui {tech['name']} au fost salvate" + (f" ({n} diferite de bază)." if n else " (toate ca la bază)."), "ok")
        return redirect(url_for("admin_tech_rates", tech_id=tech_id))
    custom = {r["operation_id"]: r["price"] for r in q("SELECT * FROM tech_rates WHERE tech_id=?", (tech_id,))}
    return render_template("admin/tech_rates.html", tech=tech, ops=ops, custom=custom)


# --------------------------------------------------------------------------
# Notificări: preferințe, conectare Telegram, webhook
# --------------------------------------------------------------------------
@app.route("/cont/notificari", methods=["POST"])
@login_required
def account_notifications():
    action = request.form.get("action", "save")
    if action == "tg_connect":
        token = secrets.token_urlsafe(12)
        ex("UPDATE users SET tg_token=? WHERE id=?", (token, g.user["id"]))
        return redirect(f"https://t.me/{notify.bot_name()}?start={token}")
    if action == "tg_disconnect":
        ex("UPDATE users SET tg_chat_id=NULL, tg_token=NULL WHERE id=?", (g.user["id"],))
        flash("Telegram a fost deconectat.", "ok")
    else:
        ex("UPDATE users SET notify_email=?, notify_telegram=? WHERE id=?",
           (1 if request.form.get("notify_email") else 0, 1 if request.form.get("notify_telegram") else 0, g.user["id"]))
        flash("Preferințele de notificare au fost salvate.", "ok")
    return redirect(url_for("account") + "#notificari")


@app.route("/telegram/<secret>", methods=["POST"])
def telegram_webhook(secret):
    expected = os.environ.get("TELEGRAM_SECRET", "")
    if not expected or not secrets.compare_digest(secret, expected):
        abort(404)
    msg = (request.get_json(silent=True) or {}).get("message") or {}
    chat, text = msg.get("chat", {}).get("id"), (msg.get("text") or "").strip()
    if not chat:
        return {"ok": True}
    if text.startswith("/start"):
        token = text[6:].strip()
        u = q("SELECT * FROM users WHERE tg_token=? AND active=1", (token,), one=True) if token else None
        if u:
            ex("UPDATE users SET tg_chat_id=?, tg_token=NULL, notify_telegram=1 WHERE id=?", (str(chat), u["id"]))
            notify.send_telegram(chat, "Gata, ești conectat la 1LAB ✓",
                                 [f"Salut, {u['name']}! De acum primești aici notificările despre lucrările tale."])
        else:
            notify.send_telegram(chat, "1LAB · notificări",
                                 ["Ca să primești notificări, intră în platformă → „Contul meu” → „Conectează Telegram”."])
    return {"ok": True}


@app.route("/admin/notificari", methods=["GET", "POST"])
@perm_required("notifications")
def admin_notifications():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "webhook":
            sec = os.environ.get("TELEGRAM_SECRET", "")
            if not sec:
                flash("Lipsește variabila TELEGRAM_SECRET.", "error")
            else:
                ok, info = notify.telegram_set_webhook(public_url(url_for("telegram_webhook", secret=sec)))
                flash("Botul Telegram este activ." if ok else f"Telegram a refuzat: {info}", "ok" if ok else "error")
        elif action == "test":
            sent = send_to_user(g.user, None, "Test 1LAB · notificările funcționează",
                                ["Acesta este un mesaj de test din platforma 1LAB."], public_url(url_for("index")))
            if not sent:
                flash("Nu s-a trimis nimic: verifică setările de mai jos și canalele din „Contul meu”.", "error")
            else:
                flash(" · ".join(f"{ch}: {'trimis' if ok else 'eroare — ' + info}" for ch, ok, info in sent),
                      "ok" if all(ok for _, ok, _ in sent) else "error")
        return redirect(url_for("admin_notifications"))
    log = q("""SELECT n.*, u.name AS user_name, c.code FROM notif_log n LEFT JOIN users u ON u.id=n.user_id
               LEFT JOIN cases c ON c.id=n.case_id ORDER BY n.id DESC LIMIT 60""")
    counts = q("""SELECT COUNT(tg_chat_id) tg, SUM(notify_email) em, COUNT(*) n
                  FROM users WHERE active=1 AND role='doctor'""", one=True)
    return render_template("admin/notifications.html", log=log, counts=counts,
                           email_ready=notify.email_ready(), telegram_ready=notify.telegram_ready(),
                           has_secret=bool(os.environ.get("TELEGRAM_SECRET")), bot=notify.bot_name(),
                           public=os.environ.get("PUBLIC_URL", ""))


# --------------------------------------------------------------------------
# Administrator
# --------------------------------------------------------------------------
def doctor_balances():
    """Sold pe doctor/clinică și monedă: facturat (cazuri gata/livrate) minus achitat."""
    return q(f"""SELECT u.id, u.name, u.clinic, x.currency, SUM(x.billed) AS billed, SUM(x.paid) AS paid
                 FROM users u JOIN (
                     SELECT doctor_id, currency, price_total AS billed, 0 AS paid FROM cases WHERE (status IN {BILLABLE} OR redo_open=1)
                     UNION ALL SELECT doctor_id, currency, 0, amount FROM payments) x ON x.doctor_id = u.id
                 WHERE u.role='doctor' GROUP BY u.id, x.currency ORDER BY u.name, x.currency""")


def sums_by_currency(sql, args=()):
    return {r[0]: r[1] for r in q(sql, args) if r[1]}


@app.route("/admin")
@perm_required("dashboard")
def admin_dashboard():
    month = today_local().strftime("%Y-%m")
    dv = cur_div()  # cifrele de producție sunt pe partea aleasă; banii (încasări, cheltuieli) sunt comuni
    stats = {
        "active": q("SELECT COUNT(*) n FROM cases WHERE status NOT IN ('livrat','anulat') AND division=?", (dv,), one=True)["n"],
        "approval": q("SELECT COUNT(*) n FROM cases WHERE status='aprobare' AND division=?", (dv,), one=True)["n"],
        "overdue": q("""SELECT COUNT(*) n FROM cases WHERE due_date < date('now')
                        AND status NOT IN ('gata','livrat','anulat') AND division=?""", (dv,), one=True)["n"],
        "new_month": q("SELECT COUNT(*) n FROM cases WHERE strftime('%Y-%m', created_at)=? AND division=?", (month, dv), one=True)["n"],
        "income_month": sums_by_currency("""SELECT currency, SUM(amount) FROM payments
                                            WHERE strftime('%Y-%m', paid_on)=? GROUP BY currency""", (month,)),
        "expenses_month": sums_by_currency("""SELECT currency, SUM(amount) FROM expenses
                                              WHERE strftime('%Y-%m', spent_on)=? GROUP BY currency""", (month,)),
        "billed_month": sums_by_currency(f"""SELECT currency, SUM(price_total) FROM cases WHERE (status IN {BILLABLE} OR redo_open=1)
                                             AND strftime('%Y-%m', updated_at)=? AND division=? GROUP BY currency""", (month, dv)),
    }
    debt = {}
    for b in doctor_balances():
        debt[b["currency"]] = debt.get(b["currency"], 0) + max(b["billed"] - b["paid"], 0)
    stats["debt"] = {k: v for k, v in debt.items() if v}
    low_stock = q("SELECT * FROM stock_items WHERE qty <= min_qty ORDER BY name")
    by_status = q("SELECT status, COUNT(*) n FROM cases WHERE division=? GROUP BY status", (dv,))
    by_tech = q("""SELECT COALESCE(t.name,'Neatribuit') name, COUNT(*) n FROM cases c LEFT JOIN users t ON t.id=c.tech_id
                   WHERE c.status NOT IN ('livrat','anulat') AND c.division=? GROUP BY c.tech_id, t.name ORDER BY n DESC""", (dv,))
    recent = q("""SELECT e.*, c.code, u.name author FROM events e JOIN cases c ON c.id=e.case_id
                  LEFT JOIN users u ON u.id=e.user_id WHERE c.division=? ORDER BY e.id DESC LIMIT 12""", (dv,))
    return render_template("admin/dashboard.html", stats=stats, low_stock=low_stock,
                           by_status={r["status"]: r["n"] for r in by_status}, by_tech=by_tech, recent=recent)


@app.route("/admin/utilizatori", methods=["GET", "POST"])
@perm_required("users")
def admin_users():
    """Două file: clienții (doctorii) și echipa laboratorului (tehnicieni, administratori)."""
    if request.method == "POST":
        f = request.form
        team = f.get("kind") == "echipa"
        email = f.get("email", "").strip().lower()
        role = f.get("role", "tech") if team else "doctor"
        if team and (role not in STAFF_ROLES or (role == "admin" and not is_owner())):
            abort(403)
        pw = f.get("password", "")
        tab = "echipa" if team else "clienti"
        if not email or not f.get("name", "").strip() or len(pw) < 8:
            flash("Completează numele, emailul" + (", rolul" if team else "") + " și o parolă de minim 8 caractere.", "error")
        elif q("SELECT 1 FROM users WHERE email=?", (email,), one=True):
            flash("Există deja un cont cu acest email.", "error")
        else:
            divs = ",".join(d for d in DIVISIONS if f.get("div_" + d)) or cur_div()
            ex("""INSERT INTO users (email, name, role, clinic, phone, password_hash, division, divisions)
                  VALUES (?,?,?,?,?,?,?,?)""",
               (email, f["name"].strip(), role, "" if team else f.get("clinic", "").strip(), f.get("phone", "").strip(),
                generate_password_hash(pw), cur_div(), divs if team else ""))
            if not team:
                crm_sync_client(get_db(), q("SELECT * FROM users WHERE email=?", (email,), one=True))
                get_db().commit()
            if f.get("req", "").isdigit():
                uid = q("SELECT id FROM users WHERE email=?", (email,), one=True)["id"]
                ex("UPDATE partner_requests SET status='acceptat', user_id=?, handled_by=? WHERE id=?", (uid, g.user["id"], int(f["req"])))
            flash(f"Cont creat pentru {email}. Trimite-i parola pe un canal sigur.", "ok")
        return redirect(url_for("admin_users", tab=tab))
    tab = request.args.get("tab") if request.args.get("tab") in ("echipa", "cereri") else "clienti"
    requests_ = q("""SELECT r.*, u.name AS handler FROM partner_requests r LEFT JOIN users u ON u.id=r.handled_by
                     ORDER BY r.status='nou' DESC, r.id DESC LIMIT 200""")
    clients = q("""SELECT u.*,
                          (SELECT COUNT(*) FROM cases c WHERE c.doctor_id=u.id AND c.status NOT IN ('livrat','anulat')) AS n_active,
                          (SELECT COUNT(*) FROM cases c WHERE c.doctor_id=u.id) AS n_cases,
                          (SELECT MAX(created_at) FROM cases c WHERE c.doctor_id=u.id) AS last_case,
                          (SELECT COUNT(*) FROM client_prices p WHERE p.doctor_id=u.id) AS n_prices,
                          (SELECT COUNT(*) FROM users x WHERE x.role='doctor' AND x.clinic_id=u.clinic_id) AS n_colleagues
                   FROM users u WHERE u.role='doctor' AND u.division=?
                   ORDER BY u.active DESC, lower(COALESCE(NULLIF(u.clinic,''), u.name)), u.name""", (cur_div(),))
    team = q("""SELECT u.*,
                       (SELECT COUNT(*) FROM cases c WHERE c.tech_id=u.id AND c.status NOT IN ('gata','livrat','anulat')) AS n_work,
                       (SELECT MAX(e.created_at) FROM events e WHERE e.user_id=u.id) AS last_seen
                FROM users u WHERE u.role<>'doctor'
                ORDER BY u.is_owner DESC, u.active DESC,
                         CASE u.role WHEN 'admin' THEN 0 WHEN 'reception' THEN 1 WHEN 'tech' THEN 2 ELSE 3 END, u.name""")
    clinic_names = [r["name"] for r in q("""SELECT name FROM clinics WHERE division=?
                                             ORDER BY status='client' DESC, lower(name)""", (cur_div(),))]
    return render_template("admin/users.html", reset_link=session.pop("reset_link", None), tab=tab, clients=clients, team=team, prefill=request.args, requests=requests_,
                           clinic_names=clinic_names, all_depts=departments("lab"),
                           team_roles={k: v for k, v in ROLES.items() if k in STAFF_ROLES and (k != "admin" or is_owner())},
                           PERMISSIONS=PERMISSIONS, user_perms=user_perms, is_owner=is_owner, ROLE_DEFAULT_PERMS=ROLE_DEFAULT_PERMS)


def purge_user(user):
    """Ștergere definitivă a unui cont dezactivat. Clientul se șterge împreună cu cazurile și plățile lui.
    Un membru al echipei care a lucrat deja (manopere, etape bifate) rămâne doar dezactivat, ca să nu se piardă istoricul salariilor."""
    uid = user["id"]
    back = redirect(url_for("admin_users", tab="clienti" if user["role"] == "doctor" else "echipa"))
    if user["active"] or uid == g.user["id"] or is_owner(user):
        flash("Se pot șterge definitiv doar conturile dezactivate.", "error")
        return back
    if user["role"] != "doctor" and (q("SELECT 1 FROM tech_work WHERE tech_id=? LIMIT 1", (uid,), one=True)
                                     or q("SELECT 1 FROM step_done WHERE done_by=? LIMIT 1", (uid,), one=True)):
        flash("Acest membru al echipei are lucrări înregistrate (salarizare). Rămâne dezactivat, ca să se păstreze istoricul.", "error")
        return back
    me = g.user["id"]
    n_cases = 0
    if user["role"] == "doctor":
        for c in q("SELECT id FROM cases WHERE doctor_id=?", (uid,)):
            for sql in ("DELETE FROM tech_work WHERE case_id=?", "DELETE FROM step_done WHERE case_id=?",
                        "DELETE FROM step_taken WHERE case_id=?", "DELETE FROM step_redo WHERE case_id=?",
                        "DELETE FROM case_reopens WHERE case_id=?", "DELETE FROM comments WHERE case_id=?",
                        "DELETE FROM files WHERE case_id=?", "DELETE FROM events WHERE case_id=?",
                        "DELETE FROM case_items WHERE case_id=?", "DELETE FROM cases WHERE id=?"):
                try:
                    ex(sql, (c["id"],))
                except Exception:
                    get_db().rollback()
            n_cases += 1
        ex("DELETE FROM payments WHERE doctor_id=?", (uid,))
    # ce a mai rămas legat de cont, în alte locuri
    for sql in ("DELETE FROM comments WHERE user_id=?", "UPDATE files SET uploader_id=? WHERE uploader_id=?",
                "UPDATE events SET user_id=NULL WHERE user_id=?", "UPDATE cases SET tech_id=NULL WHERE tech_id=?",
                "UPDATE cases SET created_by=NULL WHERE created_by=?", "UPDATE payments SET created_by=NULL WHERE created_by=?",
                "UPDATE expenses SET created_by=NULL WHERE created_by=?", "UPDATE stock_moves SET user_id=NULL WHERE user_id=?",
                "UPDATE partner_requests SET user_id=NULL WHERE user_id=?", "UPDATE partner_requests SET handled_by=NULL WHERE handled_by=?",
                "UPDATE step_taken SET taken_by=NULL WHERE taken_by=?", "UPDATE step_redo SET requested_by=NULL WHERE requested_by=?",
                "UPDATE step_redo SET prev_by=NULL WHERE prev_by=?", "UPDATE case_reopens SET requested_by=NULL WHERE requested_by=?",
                "UPDATE tech_work SET created_by=NULL WHERE created_by=?", "UPDATE settlements SET updated_by=NULL WHERE updated_by=?",
                "UPDATE report_edits SET updated_by=NULL WHERE updated_by=?", "UPDATE salary_edits SET updated_by=NULL WHERE updated_by=?",
                "DELETE FROM client_prices WHERE doctor_id=?", "DELETE FROM settlements WHERE doctor_id=?",
                "DELETE FROM report_edits WHERE doctor_id=?", "DELETE FROM notif_log WHERE user_id=?",
                "DELETE FROM tech_rates WHERE tech_id=?", "DELETE FROM step_rates WHERE tech_id=?",
                "DELETE FROM salary_edits WHERE tech_id=?"):
        try:
            ex(sql, (me, uid) if sql.startswith("UPDATE files") else (uid,))
        except Exception:
            get_db().rollback()   # tabel sau coloană care nu există în această instalare
    ex("DELETE FROM users WHERE id=?", (uid,))
    flash(f"Contul „{user['name']}” a fost șters definitiv" + (f", împreună cu {n_cases} {'caz' if n_cases == 1 else 'cazuri'}." if n_cases else "."), "ok")
    return back


@app.route("/admin/utilizatori/clienti.pdf")
@perm_required("users")
def clients_pdf():
    """Clienții activi 1LAB și 1LAB CAM într-un PDF (coloanele goale la toți nu apar)."""
    import clients_pdf as cp
    sections = []
    for dv in DIVISIONS:
        rows = []
        for u in q("""SELECT u.*, k.name AS kname FROM users u LEFT JOIN clinics k ON k.id=u.clinic_id
                      WHERE u.role='doctor' AND u.division=? AND u.active=1 AND u.email NOT IN (?,?)
                      ORDER BY LOWER(COALESCE(NULLIF(u.clinic,''), k.name, u.name)), LOWER(u.name)""",
                   (dv, INTERNAL_CLIENT_EMAIL, DEMO_SEP_EMAIL)):
            disc = u["discount"] or 0
            rows.append(dict(clinic=u["clinic"] or u["kname"] or "", name=u["name"], phone=u["phone"] or "",
                             email=u["email"] if "@" in (u["email"] or "") else "", legal_name=u["legal_name"] or "",
                             idno=u["idno"] or "", legal_address=u["legal_address"] or "",
                             discount=f"{disc:g}%" if disc else ""))
        sections.append((f"Clienți {DIVISIONS[dv]['name']}", rows))
    data = cp.build(sections, now_local().strftime("%d.%m.%Y %H:%M"))
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=Clienti_1LAB_{today_local().isoformat()}.pdf"})


@app.route("/admin/utilizatori/<int:user_id>", methods=["POST"])
@perm_required("users")
def admin_user_update(user_id):
    user = q("SELECT * FROM users WHERE id=?", (user_id,), one=True)
    if not user:
        abort(404)
    action = request.form.get("action")
    if user["role"] == "admin" and not is_owner() and user_id != g.user["id"]:
        abort(403)  # doar administratorul principal gestionează alți administratori
    if is_owner(user) and action in ("toggle", "perms", "role"):
        flash("Contul administratorului principal nu poate fi restricționat.", "error")
        return redirect(url_for("admin_users", tab="echipa"))
    if action == "purge":
        return purge_user(user)
    if action == "toggle":
        if user_id == g.user["id"]:
            flash("Nu îți poți dezactiva propriul cont.", "error")
        else:
            ex("UPDATE users SET active=? WHERE id=?", (0 if user["active"] else 1, user_id))
            flash("Statusul contului a fost schimbat.", "ok")
    elif action == "reset_link":
        # link de resetare pe care adminul îl trimite pe Viber/WhatsApp — doar pentru echipa internă, nu pentru clienți
        if user["role"] not in STAFF_ROLES or not user["active"]:
            flash("Linkul de resetare se poate genera doar pentru conturile active ale echipei.", "error")
        else:
            token = _reset_serializer().dumps({"u": user["id"], "h": _reset_fp(user)})
            session["reset_link"] = {"uid": user["id"], "url": public_url(url_for("reset_password", token=token))}
            ex("INSERT INTO notif_log (user_id, case_id, channel, title, ok, error) VALUES (?,?,?,?,?,?)",
               (user["id"], None, "link", f"Link de resetare a parolei generat de {g.user['name']}"[:200], 1, ""))
        return redirect(url_for("admin_users", tab="echipa"))
    elif action == "password":
        pw = request.form.get("password", "")
        if len(pw) < 8:
            flash("Parola trebuie să aibă minim 8 caractere.", "error")
        else:
            ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), user_id))
            flash(f"Parola pentru {user['email']} a fost resetată.", "ok")
    elif action == "edit":
        f = request.form
        email = f.get("email", user["email"]).strip().lower() or user["email"]
        if email != user["email"]:
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                flash("Adresa de email nu pare corectă.", "error")
                return redirect(url_for("admin_users", tab="clienti" if user["role"] == "doctor" else "echipa"))
            if q("SELECT 1 FROM users WHERE lower(email)=? AND id<>?", (email, user_id), one=True):
                flash(f"Există deja un cont cu emailul {email}.", "error")
                return redirect(url_for("admin_users", tab="clienti" if user["role"] == "doctor" else "echipa"))
            ex("UPDATE users SET email=? WHERE id=?", (email, user_id))
            flash(f"Emailul de autentificare e acum {email}.", "ok")
        ex("UPDATE users SET name=?, clinic=?, phone=?, legal_name=?, idno=?, legal_address=? WHERE id=?",
           (f.get("name", user["name"]).strip() or user["name"], f.get("clinic", "").strip(),
            f.get("phone", "").strip(), f.get("legal_name", "").strip(), f.get("idno", "").strip(),
            f.get("legal_address", "").strip(), user_id))
        if user["role"] == "doctor":
            crm_sync_client(get_db(), q("SELECT * FROM users WHERE id=?", (user_id,), one=True))
            get_db().commit()
        flash("Datele au fost salvate.", "ok")
    elif action in ("perms", "role") and user["role"] in STAFF_ROLES:
        role = request.form.get("role", user["role"])
        if role not in STAFF_ROLES or (role == "admin" and not is_owner()):
            abort(403)
        if request.form.get("defaults") == "1":
            perms = None
        else:
            chosen = [k for k in PERM_KEYS if request.form.get("p_" + k)]
            if not is_owner():  # nimeni nu poate da drepturi pe care nu le are
                mine = user_perms(g.user)
                keep = [k for k in user_perms(user) if k not in mine]
                chosen = [k for k in chosen if k in mine] + keep
            perms = None if set(chosen) == set(ROLE_DEFAULT_PERMS.get(role, [])) else json.dumps(sorted(set(chosen)))
        divs = ",".join(d for d in DIVISIONS if request.form.get("div_" + d)) or "lab"
        depts = ",".join(str(d["id"]) for d in q("SELECT id FROM departments") if request.form.get(f"dept_{d['id']}"))
        ex("UPDATE users SET role=?, perms=?, divisions=?, depts=?, dept_only=? WHERE id=?",
           (role, perms, divs, depts, 1 if request.form.get("dept_only") and depts else 0, user_id))
        flash(f"Drepturile pentru {user['name']} au fost salvate.", "ok")
    return redirect(url_for("admin_users", tab="clienti" if user["role"] == "doctor" else "echipa"))


@app.route("/admin/cereri/<int:req_id>", methods=["POST"])
@perm_required("users")
def partner_request_update(req_id):
    st = request.form.get("status")
    if st not in ("nou", "respins", "acceptat"):
        abort(400)
    ex("UPDATE partner_requests SET status=?, handled_by=? WHERE id=?", (st, g.user["id"], req_id))
    flash("Cererea a fost actualizată.", "ok")
    return redirect(url_for("admin_users", tab="cereri"))


def _num_or_none(v):
    """„” → None; număr valid ≥ 0 → float; altfel ValueError."""
    v = (v or "").replace(",", ".").replace(" ", "").strip()
    if not v:
        return None
    x = float(v)
    if x < 0:
        raise ValueError(v)
    return x


@app.route("/admin/utilizatori/<int:user_id>/preturi", methods=["GET", "POST"])
@perm_required("price_list")
def admin_client_prices(user_id):
    doc = q("SELECT * FROM users WHERE id=? AND role='doctor'", (user_id,), one=True)
    if not doc:
        abort(404)
    items = cat_sorted(q("""SELECT * FROM work_types WHERE division=? AND deleted=0 ORDER BY category = 'Colaborare laboratoare' DESC, category,
                 active DESC, id""", (doc["division"],)), doc["division"])
    if request.method == "POST":
        f = request.form
        try:
            disc = _num_or_none(f.get("discount")) or 0
            if disc >= 100:
                raise ValueError
            rows = []
            for w in items:
                p = _num_or_none(f.get(f"p{w['id']}"))
                pc = _num_or_none(f.get(f"c{w['id']}")) if w["price_cad"] is not None else None
                rows.append((w["id"], p, pc))
        except ValueError:
            flash("Verifică valorile: prețurile trebuie să fie numere pozitive, iar reducerea sub 100%.", "error")
            return redirect(url_for("admin_client_prices", user_id=user_id))
        db = get_db()
        db.execute("UPDATE users SET discount=? WHERE id=?", (disc, user_id))
        db.execute("DELETE FROM client_prices WHERE doctor_id=?", (user_id,))
        n = 0
        for wid, p, pc in rows:
            if p is not None or pc is not None:
                db.execute("INSERT INTO client_prices (doctor_id, work_type_id, price, price_cad) VALUES (?,?,?,?)",
                           (user_id, wid, p, pc))
                n += 1
        db.commit()
        flash(f"Prețurile pentru {doc['name']} au fost salvate ({n} personalizate"
              f"{f', reducere generală {disc:g}%' if disc else ''}). Se aplică la cazurile noi.", "ok")
        return redirect(url_for("admin_client_prices", user_id=user_id))
    custom = {r["work_type_id"]: r for r in q("SELECT * FROM client_prices WHERE doctor_id=?", (user_id,))}
    groups = {}
    for w in items:
        groups.setdefault(w["category"] or "Fără categorie", []).append(w)
    return render_template("admin/client_prices.html", doc=doc, groups=groups, custom=custom,
                           effective=client_prices(user_id))


@app.route("/admin/preturi/servicii.xlsx")
@perm_required("price_list")
def services_export():
    """Toate serviciile 1LAB și 1LAB CAM într-un Excel (pentru contabilitate și corectarea denumirilor)."""
    divs = [d for d in DIVISIONS if d in user_divs()]
    rows = [r for d in divs for r in cat_sorted(q("SELECT * FROM work_types WHERE division=? ORDER BY category, pos, id", (d,)), d)]
    steps = {}
    for st in q("SELECT work_type_id, name FROM work_steps WHERE active=1 ORDER BY work_type_id, pos, id"):
        steps.setdefault(st["work_type_id"], []).append(st["name"])
    data = services_xlsx.build(rows, steps, {d: DIVISIONS[d]["name"] for d in divs})
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Servicii-1LAB-{today_local().isoformat()}.xlsx"'})


@app.route("/admin/preturi/import-denumiri", methods=["GET", "POST"])
@perm_required("price_list")
def services_import():
    """Excelul corectat → previzualizare a schimbărilor → aplicare (denumire, categorie, unitate)."""
    divs = [d for d in DIVISIONS if d in user_divs()]
    if request.method == "POST" and request.form.get("action") == "apply":
        try:
            changes = json.loads(request.form.get("changes", "[]"))
        except ValueError:
            changes = []
        n = 0
        for ch in changes:
            w = q("SELECT * FROM work_types WHERE id=?", (int(ch["id"]),), one=True)
            if not w or w["division"] not in divs:
                continue
            ex("UPDATE work_types SET name=?, category=?, unit=? WHERE id=?",
               (ch["name"][:200], ch["category"][:80], ch["unit"][:40], w["id"]))
            n += 1
        flash(f"Am actualizat {n} {'serviciu' if n == 1 else 'servicii'}. Cazurile vechi își păstrează textul de pe factură.", "ok")
        return redirect(url_for("admin_prices"))
    changes = None
    if request.method == "POST":
        ups = request_files("file")
        up = ups[0] if ups else None
        if not up or not up.filename.lower().endswith(".xlsx"):
            flash("Alege fișierul Excel (.xlsx) descărcat din platformă și completat.", "error")
            return redirect(url_for("services_import"))
        tmp = os.path.join(app.config["DATA_DIR"], "tmpup", uuid.uuid4().hex + ".xlsx")
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        try:
            up.save(tmp)
            with open(tmp, "rb") as fh:
                got = services_xlsx.read(fh.read())
        except Exception:
            flash("Nu am putut citi fișierul. Verifică să fie cel descărcat din platformă, salvat ca .xlsx.", "error")
            return redirect(url_for("services_import"))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        changes = []
        for r in got:
            w = q("SELECT * FROM work_types WHERE id=?", (r["id"],), one=True)
            if not w or w["division"] not in divs:
                continue
            name = r["new_name"] or w["name"]
            cat = w["category"] if r["category"] is None else r["category"]
            unit = w["unit"] if r["unit"] is None or not r["unit"] else r["unit"]
            if (name, cat or "", unit or "") != (w["name"], w["category"] or "", w["unit"] or ""):
                changes.append(dict(id=w["id"], div=DIVISIONS[w["division"]]["name"], old_name=w["name"], name=name,
                                    old_category=w["category"] or "", category=cat or "", old_unit=w["unit"] or "", unit=unit or ""))
    return render_template("admin/services_import.html", changes=changes)


CAM_GROUPS = [("Sinter CrCo", "SINTER"), ("Zirconiu", "ZIRCONIU"), ("Titan", "TITAN"), ("PMMA", "PMMA"),
              ("Printare", "PRINTARE"), ("Altele", "ALTELE")]


@app.route("/admin/etape/grupare", methods=["GET", "POST"])
@perm_required("price_list")
def cam_group_preview():
    """Previzualizarea împărțirii serviciilor 1LAB CAM pe materiale (SINTER, ZIRCONIU, TITAN, PMMA, PRINTARE, ALTELE)."""
    wts = q("""SELECT * FROM work_types WHERE division='cam' AND COALESCE(deleted,0)=0
               ORDER BY category, pos, id""")
    by = {lab: [] for _, lab in CAM_GROUPS}
    lab_of = dict(CAM_GROUPS)
    for w in wts:
        mat = (w["material"] or "").strip() or guess_material(w["name"])
        by[lab_of.get(mat, "ALTELE")].append(w)
    if request.method == "POST" and request.form.get("action") == "apply":
        # mută serviciile în categoriile de material; în fiecare grup păstrează ordinea de acum (renumerotată)
        for _, lab in CAM_GROUPS:
            for i, w in enumerate(by[lab]):
                ex("UPDATE work_types SET category=?, pos=? WHERE id=? AND division='cam'", (lab, i, w["id"]))
        order = [lab for _, lab in CAM_GROUPS if by[lab]]
        order += [c for c in cat_order("cam") if c not in order and q(
            "SELECT 1 FROM work_types WHERE division='cam' AND category=? AND COALESCE(deleted,0)=0", (c,), one=True)]
        ex("DELETE FROM app_meta WHERE k=?", ("cat_order:cam",))
        ex("INSERT INTO app_meta (k, v) VALUES (?,?)", ("cat_order:cam", json.dumps(order, ensure_ascii=False)))
        meta_set("cam_grouped", "1")
        flash(f"Gata: cele {len(wts)} servicii CAM sunt împărțite pe {len(order)} categorii. "
              "Acum poți trage de mânerul ⠿ ca să schimbi ordinea în fiecare categorie.", "ok")
        return redirect(url_for("admin_steps") + "#lista")
    return render_template("admin/cam_grouping.html", groups=[(lab, by[lab]) for _, lab in CAM_GROUPS], total=len(wts))


@app.route("/admin/preturi", methods=["GET", "POST"])
@perm_required("price_list")
def admin_prices():
    if request.method == "POST" and request.form.get("action") == "saveall":
        return prices_saveall(request.form)
    if request.method == "POST" and request.form.get("action") == "reorder":
        # ordinea nouă dintr-o categorie, trimisă când tragi un rând de mâner (⠿); pagina nu se reîncarcă
        ids = [int(x) for x in request.form.get("order", "").split(",") if x.strip().isdigit()]
        for i, wid in enumerate(ids):
            ex("UPDATE work_types SET pos=? WHERE id=? AND division=?", (i, wid, cur_div()))
        return jsonify(ok=True)
    if request.method == "POST":
        f = request.form

        def num(key, required):
            v = (f.get(key) or "").replace(",", ".").strip()
            if not v:
                return None if not required else -1
            try:
                return float(v)
            except ValueError:
                return -1
        price, price_cad = num("price", True), num("price_cad", False)
        currency = f.get("currency") if f.get("currency") in CURRENCIES else "MDL"
        wid = f.get("id")
        if not f.get("name", "").strip() or price < 0 or (price_cad is not None and price_cad < 0):
            flash("Completează denumirea și prețuri valide.", "error")
        elif wid:
            ex("""UPDATE work_types SET name=?, unit=?, price=?, price_cad=?, currency=?, category=?, active=?
                  WHERE id=?""",
               (f["name"].strip(), f.get("unit", "unitate").strip(), price, price_cad, currency,
                f.get("category", "").strip(), 1 if f.get("active") else 0, wid))
            flash("Prețul a fost actualizat.", "ok")
        else:
            new_id = ex("INSERT INTO work_types (name, unit, price, price_cad, currency, category, division) VALUES (?,?,?,?,?,?,?)",
                        (f["name"].strip(), f.get("unit", "unitate").strip() or "unitate", price, price_cad, currency,
                         f.get("category", "").strip(), cur_div()))
            insert_flow(get_db(), new_id, suggest_flow(f["name"]))  # etape propuse; se pot schimba din „Etape de lucru”
            if cur_div() == "cam":
                ex("UPDATE work_types SET material=? WHERE id=?", (guess_material(f["name"]), new_id))
            get_db().commit()
            flash("Lucrare adăugată în lista de prețuri, cu etapele de lucru propuse.", "ok")
        return redirect(url_for("admin_prices"))
    items = cat_sorted(q("""SELECT * FROM work_types WHERE division=? AND deleted=0 ORDER BY category = 'Colaborare laboratoare' DESC, category,
                 active DESC, id""", (cur_div(),)), cur_div())
    groups = {}
    for w in items:
        groups.setdefault(w["category"] or "Fără categorie", []).append(w)
    return render_template("admin/prices.html", groups=groups,
                           categories=sorted({w["category"] for w in items if w["category"]}))


def prices_saveall(f):
    """Toată lista de prețuri salvată odată (un singur buton „Salvează”)."""
    def num(v):
        v = (v or "").replace(",", ".").strip()
        if not v:
            return None
        try:
            x = float(v)
        except ValueError:
            return -1
        return x
    changed, bad = 0, []
    for wid in [int(x) for x in f.getlist("row") if x.isdigit()]:
        w = q("SELECT * FROM work_types WHERE id=? AND division=?", (wid, cur_div()), one=True)
        if not w:
            continue
        name = (f.get(f"name_{wid}") or "").strip()
        price, price_cad = num(f.get(f"price_{wid}")), num(f.get(f"price_cad_{wid}"))
        if f"price_cad_{wid}" not in f:
            price_cad = w["price_cad"]
        if not name or price is None or price < 0 or (price_cad is not None and price_cad < 0):
            bad.append(w["name"])
            continue
        unit = (f.get(f"unit_{wid}") or "").strip() or w["unit"]
        cur = f.get(f"cur_{wid}") if f.get(f"cur_{wid}") in CURRENCIES else w["currency"]
        active = 1 if f.get(f"active_{wid}") else 0
        new = (name, unit, round(price, 2), None if price_cad is None else round(price_cad, 2), cur, active)
        old = (w["name"], w["unit"], round(w["price"] or 0, 2), None if w["price_cad"] is None else round(w["price_cad"], 2), w["currency"], w["active"])
        mat = f.get(f"material_{wid}")
        if mat in CAM_MATERIALS and mat != (w["material"] or ""):
            ex("UPDATE work_types SET material=? WHERE id=?", (mat, wid))
            if new == old:
                changed += 1
        if new != old:
            ex("UPDATE work_types SET name=?, unit=?, price=?, price_cad=?, currency=?, active=? WHERE id=?", (*new, wid))
            changed += 1
    if bad:
        flash("Nu am salvat (denumire sau preț invalid): " + ", ".join(bad[:5]) + ("…" if len(bad) > 5 else ""), "error")
    flash(f"Salvat: {changed} {'lucrare modificată' if changed == 1 else 'lucrări modificate'}." if changed else "Nicio modificare de salvat.", "ok")
    return redirect(url_for("admin_prices"))


@app.route("/admin/finante")
@perm_required("finance")
def admin_finance():
    month = request.args.get("luna") or today_local().strftime("%Y-%m")
    payments = q("""SELECT p.*, u.name doctor_name, u.clinic FROM payments p JOIN users u ON u.id=p.doctor_id
                    WHERE strftime('%Y-%m', p.paid_on)=? ORDER BY p.paid_on DESC, p.id DESC""", (month,))
    expenses = q("SELECT * FROM expenses WHERE strftime('%Y-%m', spent_on)=? ORDER BY spent_on DESC, id DESC", (month,))
    balances = doctor_balances()
    doctors = q("SELECT id, name, clinic FROM users WHERE role='doctor' ORDER BY name")
    tot_in, tot_out = {}, {}
    for p in payments:
        tot_in[p["currency"]] = tot_in.get(p["currency"], 0) + p["amount"]
    for e in expenses:
        tot_out[e["currency"]] = tot_out.get(e["currency"], 0) + e["amount"]
    return render_template("admin/finance.html", month=month, payments=payments, expenses=expenses,
                           balances=balances, doctors=doctors, tot_in=tot_in, tot_out=tot_out)


def parse_amount(v):
    try:
        a = float((v or "").replace(",", ".").replace(" ", ""))
        return a if a > 0 else None
    except ValueError:
        return None


@app.route("/admin/plati", methods=["POST"])
@perm_required("finance")
def admin_payment_add():
    f = request.form
    amount = parse_amount(f.get("amount"))
    if not amount or not q("SELECT 1 FROM users WHERE id=? AND role='doctor'", (f.get("doctor_id"),), one=True):
        flash("Alege doctorul și o sumă validă.", "error")
    else:
        ex("INSERT INTO payments (doctor_id, amount, paid_on, method, note, created_by, currency) VALUES (?,?,?,?,?,?,?)",
           (f["doctor_id"], amount, f.get("paid_on") or today_local().isoformat(), f.get("method", ""),
            f.get("note", "").strip(), g.user["id"], f.get("currency") if f.get("currency") in CURRENCIES else "MDL"))
        flash("Plata a fost înregistrată.", "ok")
    return redirect(url_for("admin_finance"))


@app.route("/admin/cheltuieli", methods=["POST"])
@perm_required("finance")
def admin_expense_add():
    f = request.form
    amount = parse_amount(f.get("amount"))
    if not amount:
        flash("Introdu o sumă validă.", "error")
    else:
        ex("INSERT INTO expenses (amount, spent_on, category, note, created_by, currency) VALUES (?,?,?,?,?,?)",
           (amount, f.get("spent_on") or today_local().isoformat(), f.get("category", "").strip(),
            f.get("note", "").strip(), g.user["id"], f.get("currency") if f.get("currency") in CURRENCIES else "MDL"))
        flash("Cheltuiala a fost înregistrată.", "ok")
    return redirect(url_for("admin_finance"))


@app.route("/admin/stoc", methods=["GET", "POST"])
@perm_required("stock")
def admin_stock():
    if request.method == "POST":
        if g.user["role"] != "admin":
            abort(403)
        f = request.form
        try:
            qty = float((f.get("qty") or "0").replace(",", "."))
            min_qty = float((f.get("min_qty") or "0").replace(",", "."))
        except ValueError:
            qty = min_qty = None
        if not f.get("name", "").strip() or qty is None:
            flash("Completează denumirea și cantități valide.", "error")
        else:
            ex("INSERT INTO stock_items (name, unit, qty, min_qty) VALUES (?,?,?,?)",
               (f["name"].strip(), f.get("unit", "buc").strip() or "buc", qty, min_qty))
            flash("Material adăugat.", "ok")
        return redirect(url_for("admin_stock"))
    items = q("SELECT * FROM stock_items ORDER BY name")
    moves = q("""SELECT m.*, i.name item_name, i.unit, u.name author, c.code case_code, c.id cid
                 FROM stock_moves m JOIN stock_items i ON i.id=m.item_id
                 LEFT JOIN users u ON u.id=m.user_id LEFT JOIN cases c ON c.id=m.case_id
                 ORDER BY m.id DESC LIMIT 50""")
    return render_template("admin/stock.html", items=items, moves=moves)


@app.route("/admin/stoc/<int:item_id>/miscare", methods=["POST"])
@perm_required("stock")
def admin_stock_move(item_id):
    item = q("SELECT * FROM stock_items WHERE id=?", (item_id,), one=True)
    if not item:
        abort(404)
    try:
        qty = float(request.form.get("qty", "0").replace(",", "."))
    except ValueError:
        qty = 0
    direction = request.form.get("dir", "in")
    if qty <= 0:
        flash("Cantitate invalidă.", "error")
    else:
        delta = qty if direction == "in" else -qty
        ex("INSERT INTO stock_moves (item_id, delta, reason, user_id) VALUES (?,?,?,?)",
           (item_id, delta, request.form.get("reason", "").strip() or ("Intrare" if delta > 0 else "Ieșire"),
            g.user["id"]))
        ex("UPDATE stock_items SET qty = qty + ? WHERE id=?", (delta, item_id))
        flash("Mișcarea de stoc a fost înregistrată.", "ok")
    return redirect(url_for("admin_stock"))


# --------------------------------------------------------------------------
# Rapoarte pe client (orice perioadă)
# --------------------------------------------------------------------------
DONE_DATE = "COALESCE(c.done_at, c.updated_at)"  # data finalizării (cazurile vechi: ultima modificare)
IN_PERIOD = f"date({DONE_DATE}) BETWEEN ? AND ?"


def _month_bounds(y, m):
    first = date(y, m, 1)
    last = date(y + (m == 12), 1 if m == 12 else m + 1, 1) - date.resolution
    return first, last


def report_period():
    """Perioada din ?de=…&pana=… (sau ?luna=YYYY-MM). Implicit: luna trecută. Întoarce dict cu start, end, etichete."""
    import reports
    a = request.args
    start = end = None
    try:
        start = datetime.strptime(a.get("de", ""), "%Y-%m-%d").date()
        end = datetime.strptime(a.get("pana", ""), "%Y-%m-%d").date()
    except ValueError:
        start = end = None
    if not start:
        try:
            y, m = map(int, a.get("luna", "").split("-"))
            start, end = _month_bounds(y, m)
        except ValueError:
            t = today_local()
            start, end = _month_bounds(t.year - (t.month == 1), 12 if t.month == 1 else t.month - 1)
    if end < start:
        start, end = end, start
    full_month = start.day == 1 and (start, end) == _month_bounds(start.year, start.month)
    if full_month:
        label, key = reports.month_label(start.strftime("%Y-%m")), start.strftime("%Y-%m")
    else:
        label, key = f"{start:%d.%m.%Y} – {end:%d.%m.%Y}", f"{start:%Y-%m-%d}_{end:%Y-%m-%d}"
    return dict(start=start.isoformat(), end=end.isoformat(), label=label, key=key, full_month=full_month,
                text=f"{start:%d.%m.%Y} – {end:%d.%m.%Y}")


def report_presets():
    t = today_local()
    this_m = _month_bounds(t.year, t.month)
    prev_m = _month_bounds(t.year - (t.month == 1), 12 if t.month == 1 else t.month - 1)
    q_start = date(t.year, 3 * ((t.month - 1) // 3) + 1, 1)
    return [("Luna aceasta", this_m[0], t), ("Luna trecută", *prev_m),
            ("Trimestrul acesta", q_start, t), ("Anul acesta", date(t.year, 1, 1), t)]


def _report_rate():
    try:
        r = float((request.args.get("curs") or "").replace(",", "."))
        return r if r > 0 else None
    except ValueError:
        return None


def report_base_rows(doctor_id, period):
    """Rândurile raportului calculate din cazuri (fără modificări manuale)."""
    cases_ = q(f"""SELECT c.*, w.name AS work_name, w.price_cad AS wt_cad, {DONE_DATE} AS done
                   FROM cases c LEFT JOIN work_types w ON w.id=c.work_type_id
                   WHERE c.doctor_id=? AND (c.status IN {BILLABLE} OR c.redo_open=1) AND {IN_PERIOD}
                   ORDER BY {DONE_DATE}, c.id""", (doctor_id, period["start"], period["end"]))
    rows = []
    for c in cases_:
        its = case_items(c["id"])
        if its:
            for it in its:
                if it["extra"] and not it["billed"]:
                    continue  # lucrare suplimentară încă nepredată: nu se facturează
                qty = it["quantity"] or 1
                rows.append(dict(case_id=c["id"], date=fmt_d(c["done"][:10]), code=c["code"], patient=c["patient_code"],
                                 work=it["work_name"] or "Lucrare nespecificată",
                                 variant=it["variant"].upper() if it["wt_cad"] is not None else "", teeth=it["teeth"] or "",
                                 qty=qty, unit_price=round(it["price"] / qty, 2), currency=it["currency"], hidden=False))
            continue
        qty = c["quantity"] or 1
        rows.append(dict(case_id=c["id"], date=fmt_d(c["done"][:10]), code=c["code"], patient=c["patient_code"],
                         work=c["work_name"] or "Lucrare nespecificată",
                         variant=c["variant"].upper() if c["wt_cad"] is not None else "", teeth=c["teeth"] or "",
                         qty=qty, unit_price=round(c["price_total"] / qty, 2), currency=c["currency"], hidden=False))
    return rows


def report_edit(doctor_id, period):
    r = q("SELECT * FROM report_edits WHERE doctor_id=? AND period_start=? AND period_end=?",
          (doctor_id, period["start"], period["end"]), one=True)
    if not r:
        return None
    import json
    e = json.loads(r["data"])
    e["updated_at"] = r["updated_at"]
    return e


def _totals(rows):
    t = {}
    for r in rows:
        t[r["currency"]] = round(t.get(r["currency"], 0) + r["qty"] * r["unit_price"], 2)
    return t


def report_data(doctor_id, period, rate=None, show_balance=True, use_edit=True):
    doc = q("SELECT * FROM users WHERE id=? AND role='doctor'", (doctor_id,), one=True)
    if not doc:
        abort(404)
    rng = (period["start"], period["end"])
    base = report_base_rows(doctor_id, period)
    edit = report_edit(doctor_id, period) if use_edit else None
    src = edit["rows"] if edit else base
    visible = [r for r in src if not r.get("hidden")]
    rows, summary = [], {}
    for n, r in enumerate(visible, 1):
        total = round(r["qty"] * r["unit_price"], 2)
        rows.append(dict(r, nr=n, total=total))
        key = (r["work"], r["variant"], r["unit_price"], r["currency"])
        s = summary.setdefault(key, dict(work=r["work"], variant=r["variant"], unit_price=r["unit_price"],
                                         currency=r["currency"], qty=0, total=0, manual=True))
        s["manual"] = s["manual"] and not r.get("case_id")
        s["qty"] += r["qty"]
        s["total"] = round(s["total"] + total, 2)
    totals = _totals(visible)
    paid = sums_by_currency("""SELECT currency, SUM(amount) FROM payments WHERE doctor_id=?
                               AND date(paid_on) BETWEEN ? AND ? GROUP BY currency""", (doctor_id, *rng))
    balance = {b["currency"]: b["billed"] - b["paid"] for b in doctor_balances() if b["id"] == doctor_id}
    changed = None
    if edit:
        # soldul din raport ține cont de diferența dintre raportul editat și cel calculat din cazuri
        orig = _totals(base)
        for cur in set(orig) | set(totals):
            diff = totals.get(cur, 0) - orig.get(cur, 0)
            if diff:
                balance[cur] = balance.get(cur, 0) + diff
        now_ids = {r["case_id"] for r in base}
        was_ids = set(edit.get("case_ids", []))
        if now_ids != was_ids:
            changed = dict(new=len(now_ids - was_ids), gone=len(was_ids - now_ids))
    total_mdl = None
    if rate and totals.get("EUR"):
        total_mdl = round(totals.get("MDL", 0) + totals["EUR"] * rate, 2)
    return dict(
        month=period["key"], month_label=period["label"], period=period["text"],
        client=dict(title=doc["clinic"] or doc["name"], clinic=doc["clinic"], doctor=doc["name"],
                    phone=doc["phone"], email=doc["email"], id=doc["id"]),
        rows=rows, summary=sorted(summary.values(), key=lambda s: (s["currency"], s["manual"], s["unit_price"] < 0, s["work"])),
        totals=totals, paid=paid, balance=balance, rate=rate, total_mdl=total_mdl, show_balance=show_balance,
        note=(edit or {}).get("note", ""), edited=bool(edit), edited_at=(edit or {}).get("updated_at"),
        changed=changed, generated=now_local().strftime("%d.%m.%Y %H:%M"),
        lab=reports.lab_for(doc["division"] if "division" in doc.keys() else "lab"))


@app.route("/admin/rapoarte/<int:doctor_id>/editeaza", methods=["GET", "POST"])
@perm_required("reports")
def admin_report_edit(doctor_id):
    import json
    p = report_period()
    if not q("SELECT 1 FROM users WHERE id=? AND role='doctor'", (doctor_id,), one=True):
        abort(404)
    key = (doctor_id, p["start"], p["end"])
    if request.method == "POST":
        f = request.form
        if f.get("action") == "reset":
            ex("DELETE FROM report_edits WHERE doctor_id=? AND period_start=? AND period_end=?", key)
            flash("Raportul a revenit la datele din cazuri.", "ok")
            return redirect(url_for("admin_report_view", doctor_id=doctor_id, **_report_args(p)))
        rows = []
        try:
            n = min(int(f.get("n") or 0), 2000)
        except ValueError:
            abort(400)
        for i in range(n):
            g_ = lambda k: (f.get(f"r{i}_{k}") or "").strip()
            if g_("deleted") == "1" or (not g_("work") and not g_("price")):
                continue
            try:
                qty = float(g_("qty").replace(",", ".") or 1)
                price = float(g_("price").replace(",", ".").replace(" ", "") or 0)
            except ValueError:
                flash(f"Rândul „{g_('work') or i + 1}”: cantitatea și prețul trebuie să fie numere.", "error")
                return redirect(url_for("admin_report_edit", doctor_id=doctor_id, **_report_args(p)))
            cid = g_("case_id")
            rows.append(dict(case_id=int(cid) if cid.isdigit() else None, date=g_("date")[:20], code=g_("code")[:40],
                             patient=g_("patient")[:80], work=g_("work")[:200] or "—", variant=g_("variant")[:10],
                             teeth=g_("teeth")[:80], qty=qty, unit_price=round(price, 2),
                             currency=g_("currency") if g_("currency") in CURRENCIES else "MDL",
                             hidden=g_("hidden") == "1"))
        data = dict(rows=rows, note=f.get("note", "").strip()[:2000],
                    case_ids=[r["case_id"] for r in report_base_rows(doctor_id, p)])
        get_db().execute("""INSERT INTO report_edits (doctor_id, period_start, period_end, data, updated_by) VALUES (?,?,?,?,?)
                            ON CONFLICT(doctor_id, period_start, period_end) DO UPDATE SET data=excluded.data,
                            updated_by=excluded.updated_by, updated_at=datetime('now')""",
                         (*key, json.dumps(data, ensure_ascii=False), g.user["id"]))
        get_db().commit()
        flash("Modificările au fost salvate. PDF-ul și Excel-ul folosesc acum raportul editat.", "ok")
        return redirect(url_for("admin_report_view", doctor_id=doctor_id, **_report_args(p)))
    edit = report_edit(doctor_id, p)
    rows = edit["rows"] if edit else report_base_rows(doctor_id, p)
    d = report_data(doctor_id, p, show_balance=False)
    counts = {}
    for r in rows:
        counts[r["currency"]] = counts.get(r["currency"], 0) + 1
    main_cur = max(counts, key=counts.get) if counts else "MDL"
    return render_template("admin/report_edit.html", d=d, p=p, rows=rows, note=(edit or {}).get("note", ""),
                           edited=bool(edit), args=_report_args(p), main_cur=main_cur)


def _report_args(period):
    a = {"de": period["start"], "pana": period["end"]}
    if _report_rate():
        a["curs"] = request.args.get("curs")
    if request.args.get("fara_sold"):
        a["fara_sold"] = "1"
    return a


@app.route("/admin/rapoarte")
@perm_required("reports")
def admin_reports():
    p = report_period()
    rng = (p["start"], p["end"])
    clients = q(f"""SELECT u.id, u.name, u.clinic, COUNT(c.id) AS n, SUM(c.quantity) AS units
                    FROM users u JOIN cases c ON c.doctor_id=u.id
                    WHERE u.role='doctor' AND u.division=? AND (c.status IN {BILLABLE} OR c.redo_open=1) AND {IN_PERIOD}
                    GROUP BY u.id ORDER BY COALESCE(NULLIF(u.clinic,''), u.name)""", (cur_div(),) + rng)
    totals, edited = {}, set()
    settled = {}
    for cl in clients:  # totalul din raport (ține cont de editările manuale)
        d = report_data(cl["id"], p, show_balance=False)
        totals[cl["id"]] = d["totals"]
        st = get_settlement(cl["id"], p)
        if st:
            settled[cl["id"]] = dict(st, mismatch=settlement_mismatch(st, d["totals"]))
        if d["edited"]:
            edited.add(cl["id"])
    grand = {}
    for t in totals.values():
        for cur, v in t.items():
            grand[cur] = grand.get(cur, 0) + v
    others = q(f"""SELECT id, name, clinic FROM users WHERE role='doctor' AND division=? AND id NOT IN
                   (SELECT doctor_id FROM cases c WHERE (c.status IN {BILLABLE} OR c.redo_open=1) AND {IN_PERIOD})
                   ORDER BY COALESCE(NULLIF(clinic,''), name)""", (cur_div(),) + rng)
    return render_template("admin/reports.html", p=p, clients=clients, totals=totals, grand=grand, others=others, edited=edited,
                           settled=settled, PAY_LABEL=PAY_LABEL, SETTLE_STATUS=SETTLE_STATUS,
                           args=_report_args(p), presets=report_presets(), rate=request.args.get("curs", ""))


@app.route("/admin/rapoarte/<int:doctor_id>")
@perm_required("reports")
def admin_report_view(doctor_id):
    p = report_period()
    data = report_data(doctor_id, p, _report_rate(), not request.args.get("fara_sold"))
    st = get_settlement(doctor_id, p)
    doc = q("SELECT legal_name, idno FROM users WHERE id=?", (doctor_id,), one=True)
    return render_template("admin/report_view.html", d=data, p=p, args=_report_args(p), presets=report_presets(),
                           rate=request.args.get("curs", ""), st=st, st_mismatch=settlement_mismatch(st, data["totals"]),
                           PAY_METHODS=PAY_METHODS, PAY_LABEL=PAY_LABEL, SETTLE_STATUS=SETTLE_STATUS,
                           billing_missing=not (doc["legal_name"] and doc["idno"]))


@app.route("/admin/rapoarte/<int:doctor_id>.<fmt>")
@perm_required("reports")
def admin_report_file(doctor_id, fmt):
    import reports
    if fmt not in ("pdf", "xlsx"):
        abort(404)
    data = report_data(doctor_id, report_period(), _report_rate(), not request.args.get("fara_sold"))
    body = reports.build_pdf(data) if fmt == "pdf" else reports.build_xlsx(data)
    mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    inline = fmt == "pdf" and request.args.get("inline") == "1"
    return send_file(io.BytesIO(body), mimetype=mime, as_attachment=not inline, download_name=reports.filename(data, fmt))


@app.route("/admin/rapoarte/toate.zip")
@perm_required("reports")
def admin_reports_zip():
    import reports
    p, rate, bal = report_period(), _report_rate(), not request.args.get("fara_sold")
    ids = [r["doctor_id"] for r in q(f"""SELECT DISTINCT c.doctor_id FROM cases c WHERE (c.status IN {BILLABLE} OR c.redo_open=1)
                                         AND {IN_PERIOD}""", (p["start"], p["end"]))]
    if not ids:
        flash("Nu există lucrări finalizate în această perioadă.", "error")
        return redirect(url_for("admin_reports", **_report_args(p)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in ids:
            data = report_data(i, p, rate, bal)
            z.writestr(reports.filename(data, "pdf"), reports.build_pdf(data))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=f"Rapoarte_{p['key']}.zip")


# --------------------------------------------------------------------------
# Modalitatea de plată (doar intern) și lista pentru contabilitate
# --------------------------------------------------------------------------
PAY_METHODS = [("factura", "Factură fiscală (transfer)"), ("numerar", "Numerar, bon fiscal"), ("card", "Card, bon fiscal")]
PAY_LABEL = dict(PAY_METHODS)
SETTLE_STATUS = {"confirmat": "Confirmat de client", "trimis": "Trimis la contabilitate", "facturat": "Facturat"}


def get_settlement(doctor_id, period):
    import json
    r = q("SELECT * FROM settlements WHERE doctor_id=? AND period_start=? AND period_end=?",
          (doctor_id, period["start"], period["end"]), one=True)
    if not r:
        return None
    s = dict(r)
    s["split"], s["totals"] = json.loads(r["split"]), json.loads(r["totals"])
    methods = {m for cur in s["split"].values() for m, v in cur.items() if v}
    s["mode"] = methods.pop() if len(methods) == 1 else "mixt"
    return s


def settlement_mismatch(s, totals):
    """True dacă totalurile raportului s-au schimbat după confirmarea modului de plată."""
    if not s:
        return False
    keys = {k for k, v in totals.items() if v} | {k for k, v in s["totals"].items() if v}
    return any(abs(totals.get(k, 0) - s["totals"].get(k, 0)) > 0.005 for k in keys)


@app.route("/admin/rapoarte/<int:doctor_id>/plata", methods=["POST"])
@perm_required("reports")
def admin_report_settlement(doctor_id):
    import json
    p = report_period()
    key = (doctor_id, p["start"], p["end"])
    back = redirect(url_for("admin_report_view", doctor_id=doctor_id, **_report_args(p)) + "#plata")
    f = request.form
    action = f.get("action", "save")
    if action == "delete":
        ex("DELETE FROM settlements WHERE doctor_id=? AND period_start=? AND period_end=?", key)
        flash("Modalitatea de plată a fost ștearsă.", "ok")
        return back
    if action in SETTLE_STATUS:
        ex("""UPDATE settlements SET status=?, sent_at=CASE WHEN ?='trimis' THEN datetime('now') ELSE sent_at END
              WHERE doctor_id=? AND period_start=? AND period_end=?""", (action, action, *key))
        flash(f"Status: {SETTLE_STATUS[action]}.", "ok")
        return back
    totals = report_data(doctor_id, p, show_balance=False)["totals"]
    totals = {k: v for k, v in totals.items() if v}
    if not totals:
        flash("Raportul nu are nicio sumă de achitat în această perioadă.", "error")
        return back
    mode = f.get("mode", "factura")
    split = {}
    for cur, total in totals.items():
        if mode in PAY_LABEL:
            split[cur] = {mode: round(total, 2)}
            continue
        parts = {}
        for m, _ in PAY_METHODS:
            try:
                v = float((f.get(f"amt_{cur}_{m}") or "0").replace(",", ".").replace(" ", ""))
            except ValueError:
                v = -1
            if v < 0:
                flash("Sumele trebuie să fie numere pozitive.", "error")
                return back
            if v:
                parts[m] = round(v, 2)
        if abs(sum(parts.values()) - total) > 0.005:
            flash(f"Suma împărțită în {cur} ({fmt_money(sum(parts.values()), cur)}) nu e egală cu totalul raportului "
                  f"({fmt_money(total, cur)}).", "error")
            return back
        split[cur] = parts
    get_db().execute("""INSERT INTO settlements (doctor_id, period_start, period_end, split, totals, status, note, updated_by)
                        VALUES (?,?,?,?,?,'confirmat',?,?)
                        ON CONFLICT(doctor_id, period_start, period_end) DO UPDATE SET split=excluded.split,
                        totals=excluded.totals, status='confirmat', note=excluded.note, updated_by=excluded.updated_by,
                        updated_at=datetime('now'), sent_at=NULL""",
                     (*key, json.dumps(split), json.dumps(totals), f.get("note", "").strip()[:500], g.user["id"]))
    get_db().commit()
    flash("Modalitatea de plată a fost salvată. Clientul apare în lista pentru contabilitate.", "ok")
    return back


def accounting_data(period, statuses=("confirmat", "trimis", "facturat")):
    """Înțelegerile din perioadă (rapoarte cu perioada inclusă în intervalul ales), grupate pe modalitate de plată."""
    import json
    rows = q(f"""SELECT s.*, u.name, u.clinic, u.legal_name, u.idno, u.legal_address FROM settlements s
                 JOIN users u ON u.id=s.doctor_id
                 WHERE s.period_start>=? AND s.period_end<=? AND s.status IN ({','.join('?' * len(statuses))})
                 ORDER BY COALESCE(NULLIF(u.legal_name,''), NULLIF(u.clinic,''), u.name)""",
             (period["start"], period["end"], *statuses))
    groups = {m: [] for m, _ in PAY_METHODS}
    totals = {m: {} for m, _ in PAY_METHODS}
    items = []
    for r in rows:
        split, rtot = json.loads(r["split"]), json.loads(r["totals"])
        p_ = dict(start=r["period_start"], end=r["period_end"], key="", label="", text="")
        rep = report_data(r["doctor_id"], p_, show_balance=False)
        item = dict(doctor_id=r["doctor_id"], client=r["clinic"] or r["name"], doctor=r["name"],
                    legal_name=r["legal_name"] or r["clinic"] or r["name"], idno=r["idno"], legal_address=r["legal_address"],
                    period=f"{fmt_d(r['period_start'])} – {fmt_d(r['period_end'])}", status=r["status"], note=r["note"],
                    start=r["period_start"], end=r["period_end"],
                    split=split, totals=rtot, mismatch=settlement_mismatch(dict(totals=rtot), rep["totals"]),
                    summary=rep["summary"], missing_data=not (r["legal_name"] and r["idno"]))
        items.append(item)
        for m, _ in PAY_METHODS:  # un rând pe client și modalitate, cu sumele pe monede
            amounts = {cur: parts[m] for cur, parts in split.items() if parts.get(m)}
            if not amounts:
                continue
            partial = any(abs(rtot.get(cur, 0) - v) > 0.005 for cur, v in amounts.items()) or set(amounts) != {k for k, v in rtot.items() if v}
            groups[m].append(dict(item, amounts=amounts, partial=partial,
                                  summary=[x for x in rep["summary"] if x["currency"] in amounts]))
            for cur, v in amounts.items():
                totals[m][cur] = totals[m].get(cur, 0) + v
    return dict(items=items, groups=groups, totals=totals, period=period["text"], label=period["label"],
                key=period["key"], generated=now_local().strftime("%d.%m.%Y %H:%M"),
                methods=PAY_METHODS, lab=reports.lab_for(cur_div()))


@app.route("/admin/contabilitate", methods=["GET", "POST"])
@perm_required("accounting")
def admin_accounting():
    p = report_period()
    if request.method == "POST":
        action = request.form.get("action")
        if action in ("trimis", "facturat"):
            frm = ("confirmat",) if action == "trimis" else ("trimis",)
            n = get_db().execute(f"""UPDATE settlements SET status=?, sent_at=CASE WHEN ?='trimis' THEN datetime('now') ELSE sent_at END
                                     WHERE period_start>=? AND period_end<=? AND status=?""",
                                 (action, action, p["start"], p["end"], frm[0])).rowcount
            get_db().commit()
            flash(f"{n} client(i) marcați: {SETTLE_STATUS[action]}.", "ok")
        return redirect(url_for("admin_accounting", **_report_args(p)))
    data = accounting_data(p)
    pending = q(f"""SELECT u.id, u.name, u.clinic FROM users u JOIN cases c ON c.doctor_id=u.id
                    WHERE u.role='doctor' AND (c.status IN {BILLABLE} OR c.redo_open=1) AND {IN_PERIOD}
                    AND NOT EXISTS (SELECT 1 FROM settlements s WHERE s.doctor_id=u.id AND s.period_start>=? AND s.period_end<=?)
                    GROUP BY u.id ORDER BY COALESCE(NULLIF(u.clinic,''), u.name)""", (p["start"], p["end"], p["start"], p["end"]))
    return render_template("admin/accounting.html", a=data, p=p, pending=pending, args=_report_args(p),
                           presets=report_presets(), rate=request.args.get("curs", ""), PAY_LABEL=PAY_LABEL,
                           SETTLE_STATUS=SETTLE_STATUS)


@app.route("/admin/contabilitate.pdf")
@perm_required("accounting")
def admin_accounting_pdf():
    import reports
    p = report_period()
    data = accounting_data(p)
    if not data["items"]:
        flash("Nu există clienți cu modalitatea de plată confirmată în această perioadă.", "error")
        return redirect(url_for("admin_accounting", **_report_args(p)))
    return send_file(io.BytesIO(reports.build_accounting_pdf(data)), mimetype="application/pdf", as_attachment=True,
                     download_name=f"Contabilitate_{p['key']}.pdf")


CLINIC_STATUSES = [
    ("prospect", "De contactat"),
    ("contactat", "Contactat"),
    ("interesat", "Interesat"),
    ("client", "Client"),
    ("refuz", "Nu e interesat"),
]
CLINIC_STATUS_LABEL = dict(CLINIC_STATUSES)
CLINIC_SORTS = {
    "nume": "lower(name)",
    "venit": "revenue IS NULL, revenue DESC",
    "angajati": "employees IS NULL, employees DESC",
    "actiune": "next_action IS NULL, next_action",
}


@app.route("/admin/clinici")
@perm_required("crm")
def admin_clinics():
    a = request.args
    where, args = ["division=?"], [cur_div()]
    if a.get("q"):
        where.append("(name LIKE ? OR idno LIKE ? OR leaders LIKE ? OR emails LIKE ? OR phones LIKE ? OR address LIKE ?)")
        args += [f"%{a['q'].strip()}%"] * 6
    for field in ("region", "status", "size"):
        if a.get(field):
            where.append(f"{field}=?")
            args.append(a[field])
    sort = CLINIC_SORTS.get(a.get("sort", "venit"), CLINIC_SORTS["venit"])
    page = max(1, int(a.get("p") or 1))
    per = 50
    total = q(f"SELECT COUNT(*) n FROM clinics WHERE {' AND '.join(where)}", args, one=True)["n"]
    rows = q(f"SELECT * FROM clinics WHERE {' AND '.join(where)} ORDER BY {sort} LIMIT ? OFFSET ?",
             args + [per, (page - 1) * per])
    regions = q("SELECT region, COUNT(*) n FROM clinics WHERE region<>'' AND division=? GROUP BY region ORDER BY n DESC", (cur_div(),))
    sizes = q("SELECT size, COUNT(*) n FROM clinics WHERE size<>'' AND division=? GROUP BY size ORDER BY n DESC", (cur_div(),))
    by_status = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM clinics WHERE division=? GROUP BY status", (cur_div(),))}
    params = {k: v for k, v in a.items() if k != "p"}
    return render_template("admin/clinics.html", rows=rows, total=total, page=page, pages=(total + per - 1) // per,
                           regions=regions, sizes=sizes, by_status=by_status, params=params,
                           CLINIC_STATUSES=CLINIC_STATUSES, CLINIC_STATUS_LABEL=CLINIC_STATUS_LABEL)


@app.route("/contacte-clienti")
@login_required
def client_contacts():
    """Contactele clienților părții curente — doar vizualizare (telefon, email), fără cifre."""
    if not (can("contacts") or can("crm")):
        abort(403)
    term = request.args.get("q", "").strip()
    where, args = ["u.role='doctor'", "u.division=?", "u.active=1"], [cur_div()]
    if term:
        where.append("(u.name LIKE ? OR u.clinic LIKE ? OR u.email LIKE ? OR u.phone LIKE ? OR k.name LIKE ?)")
        args += [f"%{term}%"] * 5
    rows = q(f"""SELECT u.id, u.name, u.email, u.phone, COALESCE(NULLIF(u.clinic,''), k.name, '') AS clinic,
                        k.phones AS clinic_phones, k.emails AS clinic_emails, k.address AS clinic_address
                 FROM users u LEFT JOIN clinics k ON k.id=u.clinic_id
                 WHERE {' AND '.join(where)} ORDER BY clinic, u.name""", args)
    return render_template("client_contacts.html", rows=rows, term=term)


@app.route("/admin/clinici/import", methods=["POST"])
@perm_required("crm")
def admin_clinics_import():
    import clinics_import
    up = request.files.get("file")
    if not up or not up.filename:
        flash("Alege fișierul Excel (.xls) sau CSV.", "error")
        return redirect(url_for("admin_clinics"))
    try:
        rows = clinics_import.read_rows(up.filename, up.read())
        added, updated = clinics_import.upsert(get_db(), rows, cur_div())
    except Exception as e:  # fișier stricat sau format greșit
        flash(f"Importul nu a reușit: {e}", "error")
        return redirect(url_for("admin_clinics"))
    flash(f"Import reușit: {added} clinici noi, {updated} actualizate. Statusurile și notițele existente au fost păstrate.", "ok")
    return redirect(url_for("admin_clinics"))


@app.route("/admin/clinici/<int:clinic_id>", methods=["GET", "POST"])
@perm_required("crm")
def admin_clinic_detail(clinic_id):
    c = q("SELECT * FROM clinics WHERE id=?", (clinic_id,), one=True)
    if not c:
        abort(404)
    if request.method == "POST":
        status = request.form.get("status", c["status"])
        if status not in CLINIC_STATUS_LABEL:
            abort(400)
        note = request.form.get("add_note", "").strip()
        notes = c["notes"] or ""
        if note:
            stamp = now_local().strftime("%d.%m.%Y %H:%M")
            notes = f"[{stamp} · {g.user['name']}] {note}\n" + notes
        ex("UPDATE clinics SET status=?, notes=?, next_action=?, updated_at=datetime('now') WHERE id=?",
           (status, notes[:20000], request.form.get("next_action") or None, clinic_id))
        flash("Fișa clinicii a fost actualizată.", "ok")
        return redirect(url_for("admin_clinic_detail", clinic_id=clinic_id))
    doctors = q("""SELECT u.id, u.name, u.email, u.phone, u.active,
                          (SELECT COUNT(*) FROM cases x WHERE x.doctor_id=u.id) AS n_cases,
                          (SELECT COUNT(*) FROM cases x WHERE x.doctor_id=u.id AND x.status NOT IN ('livrat','anulat')) AS n_active
                   FROM users u WHERE u.role='doctor' AND u.clinic_id=? ORDER BY u.active DESC, u.name""", (clinic_id,))
    clinic_cases = q("""SELECT c.*, d.name AS doctor_name FROM cases c JOIN users d ON d.id=c.doctor_id
                        WHERE d.clinic_id=? ORDER BY c.created_at DESC LIMIT 15""", (clinic_id,))
    return render_template("admin/clinic_detail.html", c=c, doctors=doctors, clinic_cases=clinic_cases,
                           CLINIC_STATUSES=CLINIC_STATUSES, CLINIC_STATUS_LABEL=CLINIC_STATUS_LABEL)


@app.route("/admin/export/<what>.csv")
@perm_required("accounting")
def admin_export(what):
    queries = {
        "cazuri": ("""SELECT c.code Cod, c.created_at Creat, d.name Doctor, d.clinic Clinica, c.patient_code Pacient,
                       w.name Lucrare, c.quantity Cantitate, c.teeth Dinti, c.shade Culoare, c.due_date Termen, c.due_time "Ora fixarii",
                       c.status Status, t.name Tehnician, c.variant Varianta, c.price_total Pret, c.currency Moneda
                     FROM cases c JOIN users d ON d.id=c.doctor_id LEFT JOIN users t ON t.id=c.tech_id
                     LEFT JOIN work_types w ON w.id=c.work_type_id ORDER BY c.id""", ()),
        "plati": ("""SELECT p.paid_on Data, u.name Doctor, u.clinic Clinica, p.amount Suma, p.currency Moneda, p.method Metoda, p.note Nota
                    FROM payments p JOIN users u ON u.id=p.doctor_id ORDER BY p.paid_on""", ()),
        "cheltuieli": ("SELECT spent_on Data, category Categorie, amount Suma, currency Moneda, note Nota FROM expenses ORDER BY spent_on", ()),
        "clinici": ("""SELECT name Denumire, idno IDNO, region Regiune, locality Localitate, address Adresa,
                        phones Telefoane, emails Email, web Web, contacts Contacte, employees Angajati,
                        revenue Venituri2024, net_profit ProfitNet2024, status Status, next_action UrmatoareaActiune,
                        notes Notite FROM clinics ORDER BY name""", ()),
        "preturi": ("""SELECT category Categorie, name Denumire, unit Unitate, price PretSTL, price_cad PretCAD,
                        currency Moneda, active Activ FROM work_types ORDER BY category, id""", ()),
        "stoc": ("SELECT name Material, unit Unitate, qty Cantitate, min_qty Minim FROM stock_items ORDER BY name", ()),
        "datorii": (None, None),
    }
    if what not in queries:
        abort(404)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    if what == "datorii":
        w.writerow(["Doctor", "Clinica", "Moneda", "Facturat", "Achitat", "Sold"])
        for b in doctor_balances():
            w.writerow([b["name"], b["clinic"], b["currency"], f"{b['billed']:.2f}", f"{b['paid']:.2f}",
                        f"{b['billed'] - b['paid']:.2f}"])
    else:
        rows = q(*queries[what])
        if rows:
            w.writerow(rows[0].keys())
            for r in rows:
                w.writerow(list(r))
    data = "﻿" + out.getvalue()  # BOM ca Excel să afișeze corect diacriticele
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=1lab_{what}_{today_local()}.csv"})


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, msg="Nu ai acces la această pagină."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, msg="Pagina nu a fost găsită."), 404


@app.errorhandler(503)
def unavailable(_e):
    return render_template("error.html", code=503, msg="Stocarea nu răspunde momentan. Reîncearcă peste câteva secunde."), 503


@app.errorhandler(413)
def too_large(_e):
    return render_template("error.html", code=413, msg=f"Fișierul este prea mare (maxim {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB)."), 413


# --------------------------------------------------------------------------
# Comenzi de administrare (CLI)
# --------------------------------------------------------------------------
@app.cli.command("init-db")
def init_db_cmd():
    """Creează tabelele."""
    init_db()
    migrate()
    click.echo("Baza de date este gata: " + db_path())


@app.cli.command("create-admin")
@click.option("--email", prompt=True)
@click.option("--name", prompt="Nume")
@click.password_option()
def create_admin_cmd(email, name, password):
    """Creează un cont de administrator."""
    init_db()
    migrate()
    ex("INSERT INTO users (email, name, role, password_hash) VALUES (?,?,?,?)",
       (email.strip().lower(), name, "admin", generate_password_hash(password)))
    click.echo(f"Administrator creat: {email}")


@app.cli.command("seed-demo")
def seed_demo_cmd():
    """Date de test (NU rula în producție)."""
    import demo
    demo.seed(get_db(), init_db, upload_dir)
    migrate()
    click.echo("Date demo încărcate. Parola pentru toate conturile: demo1234")


if __name__ == "__main__":
    app.run(debug=True)
