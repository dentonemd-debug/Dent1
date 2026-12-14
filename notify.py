"""Notificări prin email (Resend) și Telegram (bot).

Variabile de mediu:
    RESEND_API_KEY     cheia de la resend.com (email)
    MAIL_FROM          expeditorul, ex. "1LAB <notificari@1lab.md>" (domeniul trebuie verificat în Resend)
    TELEGRAM_BOT_TOKEN tokenul botului, de la @BotFather
    TELEGRAM_BOT_NAME  numele botului, fără @ (ex. untiladent_lab_bot)
    TELEGRAM_SECRET    un text secret, folosit în adresa webhook-ului
    PUBLIC_URL         adresa platformei, ex. https://1lab.md (pentru linkurile din mesaje)

Fără aceste variabile, notificările sunt pur și simplu sărite (platforma funcționează normal).
"""
import html
import json
import os
import urllib.error
import urllib.request

TIMEOUT = 6


def email_ready():
    return bool(os.environ.get("RESEND_API_KEY") and os.environ.get("MAIL_FROM"))


def telegram_ready():
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_BOT_NAME"))


def bot_name():
    return os.environ.get("TELEGRAM_BOT_NAME", "").lstrip("@")


def _post(url, payload, headers=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return True, r.read().decode()[:300]
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode(errors='ignore')[:300]}"
    except Exception as e:  # rețea, timeout
        return False, str(e)[:300]


def send_email(to, subject, title, lines, link=None, link_label="Deschide în 1LAB"):
    if not email_ready():
        return False, "email neconfigurat"
    body = "".join(f"<p style='margin:0 0 10px'>{html.escape(l)}</p>" for l in lines)
    button = (f"<p style='margin:20px 0 0'><a href='{html.escape(link)}' style='background:#111418;color:#fff;"
              f"padding:10px 18px;border-radius:8px;text-decoration:none;font-weight:600'>{html.escape(link_label)}</a></p>"
              if link else "")
    page = (f"<div style='font-family:Inter,Arial,sans-serif;font-size:15px;color:#15181d;max-width:520px'>"
            f"<p style='font-weight:700;font-size:18px;margin:0 0 16px'>1LAB <span style='color:#ff5a1f'>·</span> "
            f"<span style='font-weight:500;color:#6b7280;font-size:13px'>Dental Laboratory</span></p>"
            f"<p style='font-weight:650;font-size:16px;margin:0 0 12px'>{html.escape(title)}</p>{body}{button}"
            f"<p style='color:#98a2b3;font-size:12px;margin-top:28px'>Primești acest mesaj pentru că ai cont în platforma 1LAB. "
            f"Poți opri notificările din „Contul meu”.</p></div>")
    text = "\n".join([title, ""] + lines + ([f"\n{link}"] if link else []))
    return _post("https://api.resend.com/emails",
                 {"from": os.environ["MAIL_FROM"], "to": [to], "subject": subject, "html": page, "text": text},
                 {"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}"})


def send_reset_email(to, first_name, link):
    """Emailul cu linkul de resetare a parolei (doar pentru echipa laboratorului)."""
    if not email_ready():
        return False, "email neconfigurat"
    hi = f"Bună, {html.escape(first_name)}," if first_name else "Bună,"
    page = ("<div style='background:#f3f3f4;padding:28px 12px;font-family:Inter,Arial,sans-serif'>"
            "<div style='max-width:520px;margin:auto;background:#fff;border:1px solid #e3e3e6;border-radius:10px;overflow:hidden'>"
            "<div style='background:#0b0b0c;padding:20px 28px'><span style='display:inline-block;width:6px;height:6px;"
            "background:#800020;margin-right:3px'></span><span style='color:#fff;font-weight:700;font-size:24px;"
            "letter-spacing:-0.5px'>1LAB</span><div style='color:#8a929e;font-size:9px;letter-spacing:3px;margin-top:2px'>"
            "DENTAL LABORATORY</div></div>"
            "<div style='padding:28px;color:#1a1a1c;font-size:15px;line-height:1.55'>"
            f"<p style='margin:0 0 12px'>{hi}</p>"
            "<p style='margin:0 0 12px'>Ai cerut o parolă nouă pentru contul tău 1lab.md. Apasă butonul de mai jos ca să o setezi.</p>"
            f"<p style='margin:24px 0'><a href='{html.escape(link)}' style='background:#800020;color:#fff;padding:12px 22px;"
            "border-radius:6px;text-decoration:none;font-weight:600'>Setează parola nouă</a></p>"
            "<p style='color:#666;font-size:13px;margin:0'>Linkul este valabil o oră și se poate folosi o singură dată. "
            "Dacă nu tu ai cerut resetarea, ignoră acest email — parola rămâne neschimbată.</p></div></div></div>")
    text = (f"{hi}\n\nAi cerut o parolă nouă pentru contul tău 1lab.md. Deschide linkul ca să o setezi:\n{link}\n\n"
            "Linkul este valabil o oră și se poate folosi o singură dată. Dacă nu tu ai cerut resetarea, ignoră acest email.")
    return _post("https://api.resend.com/emails",
                 {"from": os.environ["MAIL_FROM"], "to": [to], "subject": "Resetarea parolei 1lab.md", "html": page, "text": text},
                 {"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}"})


def send_telegram(chat_id, title, lines, link=None, link_label="Deschide în 1LAB"):
    if not telegram_ready():
        return False, "telegram neconfigurat"
    text = f"<b>{html.escape(title)}</b>\n" + "\n".join(html.escape(l) for l in lines)
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if link:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": link_label, "url": link}]]}
    return _post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", payload)


def telegram_set_webhook(url):
    if not telegram_ready():
        return False, "telegram neconfigurat"
    return _post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/setWebhook",
                 {"url": url, "allowed_updates": ["message"], "drop_pending_updates": True})
