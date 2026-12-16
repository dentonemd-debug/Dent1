"""Stocare permanentă pe Vercel Blob.

Pe Vercel discul serverului se golește la fiecare repornire. Dacă proiectul are un Blob store conectat
(variabila BLOB_READ_WRITE_TOKEN), aplicația păstrează acolo baza de date SQLite și fișierele încărcate:
- la pornire descarcă baza de date;
- după fiecare modificare (POST) o încarcă înapoi;
- fișierele cazurilor se salvează și în Blob, iar la nevoie se descarcă din nou.
Fără token, totul rămâne local (ca la rularea pe calculator sau pe un VPS).
"""
import logging
import os
import re
import time

log = logging.getLogger("1lab.storage")

ENABLED = bool(os.environ.get("BLOB_READ_WRITE_TOKEN"))
ACCESS = os.environ.get("BLOB_ACCESS", "private")
PREFIX = os.environ.get("BLOB_PREFIX", "1lab/")
DB_KEY = "db/1lab.sqlite3"

state = {"backend": "local", "db": "local", "error": None, "etag": None, "checked": 0.0}
_api = None
if ENABLED:
    try:
        from vercel.blob import sync as _api  # pachetul „vercel” de pe PyPI
        state["backend"] = "blob"
    except Exception as _e:  # noqa: BLE001 - fără SDK, aplicația merge mai departe local
        ENABLED = False
        state["error"] = f"{type(_e).__name__}: {str(_e)[:160]}"


def api():
    return _api


def _note(err):
    state["error"] = f"{type(err).__name__}: {str(err)[:160]}"
    log.exception("blob error")


def _not_found(err):
    return "NotFound" in type(err).__name__ or "404" in str(err)


def put(key, data, content_type=None):
    if not ENABLED:
        return None
    try:
        r = api().put_blob(PREFIX + key, data, access=ACCESS, allow_overwrite=True, add_random_suffix=False,
                           content_type=content_type or "application/octet-stream")
        return getattr(r, "etag", None)
    except Exception as e:  # noqa: BLE001
        _note(e)
        return None


class StorageUnavailable(Exception):
    pass


def head(key):
    """Întoarce (etag, url), None dacă nu există; ridică StorageUnavailable la alte erori."""
    if not ENABLED:
        return None
    try:
        r = api().head_blob(PREFIX + key)
        return getattr(r, "etag", None), getattr(r, "url", None)
    except Exception as e:  # noqa: BLE001
        if _not_found(e):
            return None
        _note(e)
        raise StorageUnavailable(str(e)) from e


def get(key, url=None, version=None):
    if not ENABLED:
        return None
    targets = []
    if url and version:  # ocolim orice copie din cache după o suprascriere
        targets.append(f"{url}{'&' if '?' in url else '?'}v={re.sub(r'[^A-Za-z0-9]', '', version)[:40]}")
    targets.append(PREFIX + key)
    err = None
    for t in targets:
        try:
            return api().get_blob(t, access=ACCESS).body
        except Exception as e:  # noqa: BLE001
            err = e
    if err is not None and not _not_found(err):
        _note(err)
    return None


def delete(key):
    if not ENABLED:
        return
    try:
        api().delete_blob(PREFIX + key)
    except Exception as e:  # noqa: BLE001
        if not _not_found(e):
            _note(e)


# ------------------------------------------------------------------ baza de date
def sync_db_down(db_path, force=False, min_interval=3.0):
    """Aduce baza de date din Blob dacă acolo există o versiune mai nouă. Întoarce True dacă a fost înlocuită."""
    if not ENABLED:
        return False
    now = time.time()
    if not force and now - state["checked"] < min_interval and os.path.exists(db_path):
        return False
    state["checked"] = now
    h = head(DB_KEY)
    if not h:
        return False
    etag, url = h
    if etag and etag == state["etag"] and os.path.exists(db_path):
        return False
    data = get(DB_KEY, url=url, version=etag)
    if not data:
        raise StorageUnavailable("baza de date nu a putut fi descărcată")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    tmp = db_path + ".download"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, db_path)
    state["etag"] = etag
    state["db"] = "restored"
    return True


def push_db(db_path):
    if not ENABLED or not os.path.exists(db_path):
        return
    with open(db_path, "rb") as f:
        data = f.read()
    etag = put(DB_KEY, data, "application/x-sqlite3")
    if etag:
        state["etag"] = etag
        state["checked"] = time.time()


def db_exists_remote():
    return bool(head(DB_KEY)) if ENABLED else False  # poate ridica StorageUnavailable


# ------------------------------------------------------------------ fișiere
def file_key(case_id, stored_name):
    # „@<uid>/<hex>.ext” = fișier încărcat de browser direct în Blob (link semnat), la „direct/<uid>/<hex>.ext”
    if stored_name.startswith("@"):
        return f"direct/{stored_name[1:]}"
    return f"uploads/{case_id}/{stored_name}"


def head_size(key):
    """Mărimea unui fișier din Blob (None dacă nu există)."""
    if not ENABLED:
        return None
    try:
        r = api().head_blob(PREFIX + key)
        return int(getattr(r, "size", 0) or 0)
    except Exception as e:  # noqa: BLE001
        if not _not_found(e):
            _note(e)
        return None


def push_file(case_id, stored_name, path):
    if not ENABLED:
        return
    with open(path, "rb") as f:
        put(file_key(case_id, stored_name), f.read())


def ensure_local_file(case_id, stored_name, path):
    """Dacă fișierul lipsește de pe disc (server repornit), îl descarcă din Blob."""
    if os.path.exists(path) or not ENABLED:
        return os.path.exists(path)
    data = get(file_key(case_id, stored_name))
    if data is None:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return True


def delete_file(case_id, stored_name):
    delete(file_key(case_id, stored_name))
