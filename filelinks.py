"""Link-uri cu fișiere din emailuri (Google Drive, Dropbox, WeTransfer):
listă scurtă cu numele fișierului, text curățat de adrese lungi și descărcarea fișierelor publice."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

LINK_RE = re.compile(r"https?://(?:drive\.google\.com|docs\.google\.com|drive\.usercontent\.google\.com|we\.tl|wetransfer\.com|[\w.-]*dropbox\.com)/[^\s<>\"')\]]+", re.I)
ANY_URL_RE = re.compile(r"<?https?://[^\s<>\"']+>?")
MAX_BYTES = 80 * 1024 * 1024
DRIVE_TOKEN = None   # funcție setată de app: întoarce tokenul Google Drive al laboratorului (sau None)


def source(url):
    u = url.lower()
    if "google.com" in u:
        return "Google Drive"
    if "dropbox.com" in u:
        return "Dropbox"
    if "we.tl" in u or "wetransfer.com" in u:
        return "WeTransfer"
    return "Link"


def _label_for(text, url):
    """Numele fișierului scris lângă link: pe același rând înainte de link sau pe rândul de deasupra."""
    i = text.find(url)
    if i < 0:
        return ""
    line_start = text.rfind("\n", 0, i) + 1
    before = text[line_start:i]
    before = ANY_URL_RE.sub("", before).strip(" \t<>:-–—|·")
    if before:
        return before[:120]
    prev_end = line_start - 1
    while prev_end > 0:
        prev_start = text.rfind("\n", 0, prev_end) + 1
        prev = text[prev_start:prev_end].strip()
        if prev and not ANY_URL_RE.fullmatch(prev):
            return ANY_URL_RE.sub("", prev).strip(" \t<>:-–—|·")[:120]
        if prev:
            return ""
        prev_end = prev_start - 1
    return ""


def items_from(text, links=None):
    """[{label, url, src}] — în ordinea din email, fără dubluri."""
    text = text or ""
    urls = []
    for u in LINK_RE.findall(text) + [x for x in (links or []) if x]:
        u = u.rstrip(">.,;")
        if u not in urls:
            urls.append(u)
    out = []
    for n, u in enumerate(urls, 1):
        label = _label_for(text, u) or f"Fișier {source(u)} {n}"
        out.append({"label": label, "url": u, "src": source(u)})
    return out


def strip_links(text):
    """Textul fără adrese lungi și fără blocul „Link-uri din email:” adăugat la crearea cazului."""
    labels = {it["label"].strip() for it in items_from(text)}
    text = re.split(r"\n\s*Link-uri din email:\s*\n", text or "", maxsplit=1)[0]
    text = ANY_URL_RE.sub("", text)
    text = "\n".join(l for l in text.split("\n") if l.strip() not in labels)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def load(raw):
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def _direct(url):
    """Adresa de descărcare directă, sau None dacă serviciul nu permite descărcarea automată."""
    m = re.search(r"/file/d/([\w-]{10,})", url) or re.search(r"[?&]id=([\w-]{10,})", url)
    if "google.com" in url.lower() and m:
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    if "dropbox.com" in url.lower():
        p = urllib.parse.urlsplit(url)
        qs = dict(urllib.parse.parse_qsl(p.query))
        qs["dl"] = "1"
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(qs), ""))
    return None


def _filename(headers, fallback):
    cd = headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I)
    if m:
        return urllib.parse.unquote(m.group(1)).strip('"')
    m = re.search(r'filename="?([^";]+)"?', cd, re.I)
    return m.group(1) if m else fallback


def download(url, dest_path, fallback_name):
    """Descarcă fișierul în dest_path. Întoarce (nume_fișier, mărime) sau ridică ValueError cu motivul.
    Linkurile de Google Drive se deschid întâi prin contul Drive conectat (merg și cele private), apoi ca linkuri publice."""
    m = re.search(r"/file/d/([\w-]{10,})", url) or re.search(r"[?&]id=([\w-]{10,})", url)
    if "google.com" in url.lower() and m and DRIVE_TOKEN:
        token = None
        try:
            token = DRIVE_TOKEN()
        except Exception:
            token = None
        if token:
            import gdrive
            try:
                got = gdrive.download(m.group(1), token, dest_path, MAX_BYTES)
            except ValueError:
                raise
            except Exception:
                got = None
            if got:
                return got
    direct = _direct(url)
    if not direct:
        raise ValueError("descărcarea automată nu e posibilă pentru acest serviciu — deschide linkul")
    req = urllib.request.Request(direct, headers={"User-Agent": "Mozilla/5.0 1lab.md"})
    try:
        r = urllib.request.urlopen(req, timeout=50)
    except urllib.error.HTTPError as e:
        raise ValueError("linkul nu e public sau fișierul nu mai există" if e.code in (401, 403, 404) else f"eroare {e.code}")
    except Exception:
        raise ValueError("serviciul nu răspunde, încearcă din nou")
    with r:
        if "text/html" in (r.headers.get("Content-Type") or "").lower():
            raise ValueError("linkul nu e public („oricine are linkul”) și nu e în Drive-ul conectat — deschide-l manual")
        name = _filename(r.headers, fallback_name)
        size = 0
        with open(dest_path, "wb") as fh:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("fișierul e prea mare (peste 80 MB)")
                fh.write(chunk)
    if not size:
        raise ValueError("fișierul descărcat e gol")
    return name, size
