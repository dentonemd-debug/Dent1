# 1lab.md — platforma Untiladent Lab

Un spațiu de lucru comun pentru doctori, tehnicieni și administrator.

## Ce face (versiunea 1)

| Rol | Ce poate face |
|---|---|
| **Doctor** | Creează cazuri (cod pacient, lucrare, dinți, culoare, termen, observații). Încarcă scanări STL/PLY/OBJ, poze, CBCT (.zip), PDF. Vede modelele 3D în browser, aprobă designul sau cere corecturi, scrie mesaje. Vede doar cazurile proprii. |
| **Tehnician** | Vede toate cazurile, își ia cazuri, schimbă statusul, încarcă designuri, descarcă tot cazul într-o arhivă .zip, discută cu doctorul, înregistrează consumul de materiale. |
| **Administrator** | Tot ce poate tehnicianul, plus: panou cu cifrele lunii, utilizatori, listă de prețuri, prețul fiecărui caz, încasări, cheltuieli, soldul fiecărei clinici, stoc cu alerte, export CSV pentru contabil. |

Fluxul unui caz: **Nou → Primit → Design în lucru → Așteaptă aprobarea doctorului → (Corecturi) → În producție → Gata → Livrat**.

## Modulul „Clinici (CRM)”

Îl vede doar administratorul. Îl găsești în meniu, la „Clinici (CRM)”, apoi apeși „Importă Excel” și alegi exportul KompData (.xls) sau un fișier .csv.
Dacă imporți din nou, clinicile existente se actualizează după IDNO, iar statusurile și notițele rămân neschimbate.

## Rulare pe calculator (pentru test)

Ai nevoie de Python 3.10 sau mai nou.

```bash
cd 1lab
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
flask --app app seed-demo      # date de test (opțional)
flask --app app run
```

Deschide http://127.0.0.1:5000. Conturile de test au parola `demo1234`:
`admin@1lab.md`, `tehnician@1lab.md`, `doctor@1lab.md`, `doctor2@1lab.md`.

Pentru o instalare curată, fără date de test:

```bash
flask --app app init-db
flask --app app create-admin
```

## Punerea pe internet (1lab.md)

Recomandat: un server VPS cu Ubuntu, cu 2 vCPU, 4 GB RAM și 80–160 GB disc, într-un centru de date din UE.
Scanările și CBCT-urile ocupă mult spațiu, iar un VPS are disc mare, preț fix și nicio limită la mărimea fișierelor.

1. Copiezi folderul pe server și instalezi dependențele, ca mai sus.
2. Setezi variabilele de mediu:
   - `SECRET_KEY`: un șir lung și aleator. Îl generezi cu `python -c "import secrets;print(secrets.token_hex(32))"`.
   - `SESSION_COOKIE_SECURE=1`
   - `DATA_DIR=/srv/1lab-data`: aici stau baza de date și fișierele.
3. Pornești aplicația cu gunicorn: `gunicorn -w 3 -b 127.0.0.1:8000 --timeout 600 app:app`
4. Pui Nginx în față, cu HTTPS gratuit de la Let's Encrypt (certbot) și `client_max_body_size 2G;` pentru fișiere mari.
5. Faci backup zilnic al folderului `DATA_DIR`, pe alt server sau în cloud.

## Stocare permanentă pe Vercel

- **Baza de date:** PostgreSQL pe Neon (variabila `DATABASE_URL`, pusă automat de integrarea Neon). La prima pornire aplicația creează singură tabelele. Fără `DATABASE_URL`, aplicația folosește SQLite, ca la rularea pe calculator (vezi `db.py`).
- **Fișierele cazurilor:** Vercel Blob privat (variabila `BLOB_READ_WRITE_TOKEN`), vezi `storage.py`.

Starea se verifică la adresa `/healthz`.
Pe un server propriu (VPS) nu e nevoie de Blob: totul stă în `DATA_DIR`.

## Securitate și date medicale

- Pacienții sunt identificați prin cod, nu prin nume.
- Fiecare doctor vede doar cazurile lui, iar fișierele se descarcă doar după verificarea dreptului de acces.
- Parolele sunt salvate criptat (hash). Toate formularele au protecție CSRF.
- Înainte de lansare, verifică cu un jurist obligațiile din Legea nr. 133/2011 privind protecția datelor cu caracter personal: înregistrarea ca operator, acordul pacientului și contractul cu clinicile.

## Etapele următoare

- Notificări pe email sau Telegram la caz nou, la design trimis și la aprobare.
- Viewer CBCT (DICOM) în browser.
- Facturi PDF și acte de predare-primire.
- Mutarea fișierelor în stocare cloud (S3 sau Cloudflare R2) când crește volumul.
- Trecerea la PostgreSQL, dacă ajungeți la mii de cazuri pe lună (SQLite e suficient pentru 100–500).
- Copie locală a three.js în `static/`, ca viewerul 3D să nu depindă de CDN.

## Structura

```
app.py            logica aplicației (rute, roluri, finanțe, stoc)
schema.sql        structura bazei de date
demo.py           date de test
templates/        paginile (HTML)
static/           stil, scripturi, viewer 3D (three.js)
data/             baza de date și fișierele încărcate (se creează automat)
```
