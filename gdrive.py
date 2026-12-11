"""Legătura 1lab ↔ Google Drive (doar citire), ca 1lab să poată deschide fișierele din linkurile de Drive
ale contului laboratorului, chiar dacă nu sunt publice. Autorizare OAuth făcută o singură dată de administrator."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
API = "https://www.googleapis.com/drive/v3"

_cache = {"token": None, "exp": 0, "rt": None}


def auth_url(client_id, redirect_uri, state):
    return AUTH_URL + "?" + urllib.parse.urlencode(dict(
        client_id=client_id, redirect_uri=redirect_uri, response_type="code", scope=SCOPE,
        access_type="offline", prompt="consent", include_granted_scopes="true", state=state))


def _post(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode())
            raise ValueError(d.get("error_description") or d.get("error") or f"eroare {e.code}")
        except (ValueError, json.JSONDecodeError) as x:
            raise ValueError(str(x) or f"eroare {e.code}")


def exchange(code, client_id, client_secret, redirect_uri):
    """Codul primit de la Google → {refresh_token, access_token, expires_in}."""
    return _post(TOKEN_URL, dict(code=code, client_id=client_id, client_secret=client_secret,
                                 redirect_uri=redirect_uri, grant_type="authorization_code"))


def access_token(client_id, client_secret, refresh_token):
    if _cache["token"] and _cache["rt"] == refresh_token and time.time() < _cache["exp"] - 60:
        return _cache["token"]
    d = _post(TOKEN_URL, dict(client_id=client_id, client_secret=client_secret,
                              refresh_token=refresh_token, grant_type="refresh_token"))
    _cache.update(token=d["access_token"], exp=time.time() + int(d.get("expires_in", 3600)), rt=refresh_token)
    return _cache["token"]


def _get(url, token, timeout=20):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=timeout)


def account_email(token):
    with _get(API + "/about?fields=user(emailAddress)", token) as r:
        return json.loads(r.read().decode()).get("user", {}).get("emailAddress", "")


def download(file_id, token, dest_path, max_bytes):
    """Descarcă fișierul din Drive prin API. Întoarce (nume, mărime); None dacă fișierul nu e în acest cont."""
    try:
        with _get(f"{API}/files/{file_id}?fields=name,size,mimeType&supportsAllDrives=true", token) as r:
            meta = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return None
        raise ValueError(f"Google Drive: eroare {e.code}")
    if meta.get("mimeType", "").startswith("application/vnd.google-apps"):
        raise ValueError("e un document Google (Docs/Sheets), nu un fișier — deschide linkul")
    if int(meta.get("size") or 0) > max_bytes:
        raise ValueError(f"fișierul e prea mare (peste {max_bytes // 1048576} MB)")
    size = 0
    with _get(f"{API}/files/{file_id}?alt=media&supportsAllDrives=true", token, timeout=50) as r, open(dest_path, "wb") as fh:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise ValueError(f"fișierul e prea mare (peste {max_bytes // 1048576} MB)")
            fh.write(chunk)
    if not size:
        raise ValueError("fișierul descărcat e gol")
    return meta.get("name") or "fisier", size
