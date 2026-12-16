"""Linkuri semnate Vercel Blob („Vercel Signed URLs”): browserul descarcă / încarcă direct din / în Blob,
fără ca fiecare byte să treacă prin funcția Flask (mai rapid, fără limita de 4.5 MB pe cerere).

Protocolul e cel din @vercel/blob (issueSignedToken + presignUrl), rescris în Python:
- serverul cere la API-ul Blob un „signed token” (delegationToken public + clientSigningToken secret), valabil max. 7 zile;
- fiecare link e semnat local cu HMAC-SHA256(clientSigningToken, șir canonic).
"""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.parse
import urllib.request

API = os.environ.get("VERCEL_BLOB_API_URL", "https://vercel.com/api/blob")
API_VERSION = "13"
TOKEN = os.environ.get("BLOB_READ_WRITE_TOKEN", "")
ACCESS = os.environ.get("BLOB_ACCESS", "private")
ENABLED = bool(TOKEN)

_lock = threading.Lock()
_cache = {}          # operații → {delegationToken, clientSigningToken, validUntil}
TOKEN_TTL_MS = 24 * 3600 * 1000


def store_id():
    # vercel_blob_rw_<storeId>_<secret>
    parts = TOKEN.split("_")
    return parts[3] if len(parts) > 4 else ""


def _b64url(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _decode_payload(delegation):
    seg = delegation.split(".", 1)[0]
    seg += "=" * (-len(seg) % 4)
    return json.loads(base64.urlsafe_b64decode(seg).decode())


def _now_ms():
    return int(time.time() * 1000)


def issue(operations=("get", "put"), timeout=8):
    """Tokenul de semnare (ținut în memorie și refolosit până aproape de expirare)."""
    key = ",".join(sorted(operations))
    with _lock:
        t = _cache.get(key)
        if t and t["validUntil"] - _now_ms() > 3600 * 1000:
            return t
    body = json.dumps({"pathname": "*", "operations": sorted(operations),
                       "validUntil": _now_ms() + TOKEN_TTL_MS}).encode()
    req = urllib.request.Request(API + "/signed-token", data=body, method="POST", headers={
        "authorization": f"Bearer {TOKEN}", "x-api-version": API_VERSION, "content-type": "application/json",
        "x-vercel-blob-store-id": store_id()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        t = json.loads(r.read().decode())
    if not t.get("delegationToken") or not t.get("clientSigningToken"):
        raise RuntimeError("signed-token: răspuns incomplet")
    t["validUntil"] = int(t.get("validUntil") or _decode_payload(t["delegationToken"]).get("validUntil") or 0)
    with _lock:
        _cache[key] = t
    return t


def _sign(tok, operation, pathname, entries):
    lines = [f"operation={operation}", f"pathname={pathname}"] + [f"{k}={v}" for k, v in entries if v]
    lines.sort(key=lambda s: s.encode())
    canonical = "\n".join(lines)
    return _b64url(hmac.new(tok["clientSigningToken"].encode(), canonical.encode(), hashlib.sha256).digest())


def _entries(tok, valid_until):
    deleg = int(tok["validUntil"])
    until = min(int(valid_until), deleg)
    return [("vercel-blob-valid-until", str(until))] if until < deleg else []


def _query(entries, tok, sig):
    q = dict(entries)
    q["vercel-blob-delegation"] = tok["delegationToken"]
    q["vercel-blob-signature"] = sig
    return urllib.parse.urlencode(q)


def presign_get(pathname, ttl_s=3600, tok=None, stable=False):
    """Link de citire direct de la CDN-ul Blob (pathname complet, ex. „1lab/uploads/12/abc.stl”).
    stable=True: expirarea e rotunjită la blocuri de 6 ore, deci linkul rămâne același o vreme (browserul îl ține minte)."""
    tok = tok or issue()
    until = _now_ms() + ttl_s * 1000
    if stable:
        block = 6 * 3600 * 1000
        until = (_now_ms() // block + 2) * block
    entries = _entries(tok, until)
    sig = _sign(tok, "get", pathname, entries)
    sid = str(_decode_payload(tok["delegationToken"]).get("storeId") or store_id())
    sid = sid[len("store_"):] if sid.startswith("store_") else sid
    url = f"https://{sid.lower()}.{ACCESS}.blob.vercel-storage.com/{urllib.parse.quote(pathname)}"
    return url + "?" + _query(entries, tok, sig)


def presign_put(pathname, ttl_s=3600, tok=None):
    """Link de scriere: browserul face PUT cu fișierul (antete: x-api-version, x-vercel-blob-access)."""
    tok = tok or issue()
    entries = _entries(tok, _now_ms() + ttl_s * 1000)
    sig = _sign(tok, "put", pathname, entries)
    return API + "/?" + urllib.parse.urlencode({"pathname": pathname}) + "&" + _query(entries, tok, sig)


PUT_HEADERS = {"x-api-version": API_VERSION, "x-vercel-blob-access": ACCESS}


def selftest(prefix, timeout=10):
    """Încearcă tot drumul (token → PUT semnat → GET semnat → ștergere) și întoarce un rezumat pentru jurnal."""
    out = {"ok": False}
    try:
        tok = issue()
        out["token"] = True
        path = f"{prefix}selftest/{int(time.time())}-{os.urandom(6).hex()}.txt"
        data = b"1lab presign selftest"
        req = urllib.request.Request(presign_put(path, 300, tok), data=data, method="PUT",
                                     headers=dict(PUT_HEADERS, **{"content-type": "text/plain", "origin": "https://1lab.md"}))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out["put"] = r.status
            out["put_cors"] = r.headers.get("access-control-allow-origin")
            resp = json.loads(r.read().decode() or "{}")
            out["put_path"] = resp.get("pathname")
        req = urllib.request.Request(presign_get(path, 300, tok), headers={"origin": "https://1lab.md"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out["get"] = r.status
            out["get_cors"] = r.headers.get("access-control-allow-origin")
            out["same"] = r.read() == data
        # preflight-ul browserului pentru PUT (CORS)
        req = urllib.request.Request(presign_put(path, 300, tok), method="OPTIONS", headers={
            "origin": "https://1lab.md", "access-control-request-method": "PUT",
            "access-control-request-headers": "x-api-version,x-vercel-blob-access,content-type"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out["preflight"] = r.status
                out["preflight_allow"] = r.headers.get("access-control-allow-origin")
                out["preflight_headers"] = r.headers.get("access-control-allow-headers")
        except Exception as e:  # noqa: BLE001
            out["preflight"] = f"err {e}"
        out["ok"] = bool(out.get("put") == 200 and out.get("same"))
        out["path"] = path
    except urllib.error.HTTPError as e:
        out["err"] = f"HTTP {e.code}: {e.read()[:300]!r}"
    except Exception as e:  # noqa: BLE001
        out["err"] = f"{type(e).__name__}: {str(e)[:300]}"
    return out
