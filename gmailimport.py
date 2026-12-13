"""Import automat din Gmail: toate emailurile primite (cu sau fără STL / PLY / OBJ / ZIP / exocad / link)
ajung în „Comenzi primite” la 1LAB CAM. Conexiune IMAP cu o parolă de aplicație Google (nu parola contului)."""
import email
import imaplib
import re
import time
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape

LABEL = "1LAB-importat"
try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("Europe/Chisinau")
except Exception:   # fără baza de fusuri orare: ora serverului
    LOCAL_TZ = None
FILE_EXT = (".stl", ".ply", ".obj", ".zip", ".3oxz", ".dcm", ".3mf", ".xml", ".constructioninfo", ".rar", ".7z", ".pts")
LINK_RE = re.compile(r"https?://(?:drive\.google\.com|docs\.google\.com|we\.tl|wetransfer\.com|[\w.-]*dropbox\.com)/[^\s<>\"')]+", re.I)


def _h(v):
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return v or ""


def _text(msg):
    plain, html = [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_filename():
            continue
        ct = part.get_content_type()
        try:
            data = part.get_payload(decode=True) or b""
            s = data.decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:
            continue
        (plain if ct == "text/plain" else html if ct == "text/html" else []).append(s)
    if plain:
        return "\n".join(plain), "\n".join(html)
    raw = "\n".join(html)
    txt = re.sub(r"<(br|/p|/div)[^>]*>", "\n", raw, flags=re.I)
    return unescape(re.sub(r"<[^>]+>", "", txt)), raw


def parse(raw):
    """Din emailul brut: expeditor, subiect, text, link-uri și atașamentele 3D."""
    msg = email.message_from_bytes(raw)
    name, addr = parseaddr(_h(msg.get("From")))
    text, html = _text(msg)
    try:
        when = parsedate_to_datetime(msg.get("Date")).astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        when = ""
    files = []
    for part in msg.walk():
        fn = part.get_filename()
        if not fn:
            continue
        fn = _h(fn).strip().replace("/", "_").replace("\\", "_")
        if fn.lower().endswith(FILE_EXT):
            data = part.get_payload(decode=True) or b""
            if data:
                files.append((fn, data))
    links = sorted(set(LINK_RE.findall(text + "\n" + html)))
    nul = lambda t: (t or "").replace("\x00", "")     # Postgres nu acceptă caracterul NUL în text
    auto = bool(msg.get("List-Unsubscribe") or msg.get("List-Id")
                or re.search(r"(no-?reply|do-?not-?reply|mailer-daemon|notification|newsletter|news@|info@.*\.(com|net)$)", (addr or "").lower())
                or (msg.get("Auto-Submitted") or "").lower().startswith("auto-") or (msg.get("Precedence") or "").lower() in ("bulk", "list"))
    return dict(msg_id=nul(msg.get("Message-ID") or "").strip(), from_email=nul(addr).lower(), from_name=nul(name or addr),
                subject=nul(_h(msg.get("Subject"))).strip(), body=nul(text).strip()[:6000], received_at=when, files=files,
                links=[nul(x) for x in links], auto=auto)


FAILED = []   # erorile pe emailuri individuale din ultima sincronizare


def fetch(user, password, since, known, save, budget=7.0, limit=6):
    """Citește emailurile noi (fără eticheta LABEL, de la `since` încoace) și le întoarce pe cele relevante.
    `known(msg_id)` spune dacă un email e deja importat; `save(m)` îl salvează în platformă.
    Eticheta LABEL se pune abia după salvare, ca să nu se piardă nimic dacă ceva nu merge."""
    t0 = time.time()
    out, seen = [], 0
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=20)
    try:
        M.login(user, password)
        M.select("INBOX", readonly=False)
        # toate emailurile primite (și cele fără fișiere), fără reclame / rețele sociale / notificări automate
        # fără filtre pe categoriile Gmail: Gmail pune uneori comenzile clienților la „Updates”/„Forums” chiar dacă
        # apar în Inbox; reclamele și notificările automate se recunosc mai jos după antet (List-Unsubscribe, no-reply)
        query = f'in:inbox after:{since} -label:{LABEL}'
        typ, data = M.uid("search", None, "X-GM-RAW", '"' + query.replace('"', "") + '"')
        uids = (data[0] or b"").split() if typ == "OK" else []
        uids = uids[::-1]          # cele mai noi întâi: un email vechi problematic nu mai blochează comenzile noi
        errors = []
        for uid in uids[:limit]:
            if time.time() - t0 > budget:
                break
            seen += 1
            try:
                typ, d = M.uid("fetch", uid, "(BODY.PEEK[])")
                if typ != "OK" or not d or not isinstance(d[0], tuple):
                    continue
                m = parse(d[0][1])
                if m.get("auto"):          # newsletter / notificare automată: se marchează și se sare
                    M.uid("store", uid, "+X-GM-LABELS", f'("{LABEL}")')
                    continue
                if not (m["msg_id"] and known(m["msg_id"])):
                    save(m)
                    out.append(m["subject"])
                M.uid("store", uid, "+X-GM-LABELS", f'("{LABEL}")')
            except imaplib.IMAP4.abort:
                raise
            except Exception as e:  # un singur email stricat nu oprește importul celorlalte
                errors.append(f"{e.__class__.__name__}: {str(e)[:150]}")
        left = max(0, len(uids) - seen)
        if errors:
            FAILED.extend(errors)
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return out, left
