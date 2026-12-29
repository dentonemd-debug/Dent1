PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('doctor','tech','reception','admin')),
  clinic TEXT DEFAULT '',
  phone TEXT DEFAULT '',
  password_hash TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Lista de prețuri (tipuri de lucrări)
CREATE TABLE IF NOT EXISTS work_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'unitate',
  price REAL NOT NULL DEFAULT 0,
  price_cad REAL,
  currency TEXT NOT NULL DEFAULT 'MDL',
  category TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  doctor_id INTEGER NOT NULL REFERENCES users(id),
  tech_id INTEGER REFERENCES users(id),
  patient_code TEXT NOT NULL,
  work_type_id INTEGER REFERENCES work_types(id),
  teeth TEXT DEFAULT '',
  shade TEXT DEFAULT '',
  quantity INTEGER NOT NULL DEFAULT 1,
  due_date TEXT,
  notes TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'nou',
  price_total REAL NOT NULL DEFAULT 0,
  variant TEXT NOT NULL DEFAULT 'cad',
  currency TEXT NOT NULL DEFAULT 'MDL',
  done_at TEXT,
  stage TEXT,                       -- etapa internă de producție (vezi STAGES în app.py)
  implant TEXT NOT NULL DEFAULT '', -- JSON: sistem, conexiune, retenție, etapă clinică (lucrări pe implanturi)
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  uploader_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL,
  filename TEXT NOT NULL,
  stored_name TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  body TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Istoricul cazului (cine, ce, când)
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users(id),
  action TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Plăți primite de la doctori/clinici
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doctor_id INTEGER NOT NULL REFERENCES users(id),
  amount REAL NOT NULL,
  paid_on TEXT NOT NULL,
  method TEXT DEFAULT '',
  currency TEXT NOT NULL DEFAULT 'MDL',
  note TEXT DEFAULT '',
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Cheltuieli ale laboratorului (ieșiri de bani)
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  amount REAL NOT NULL,
  spent_on TEXT NOT NULL,
  category TEXT DEFAULT '',
  currency TEXT NOT NULL DEFAULT 'MDL',
  note TEXT DEFAULT '',
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Stoc materiale
CREATE TABLE IF NOT EXISTS stock_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'buc',
  qty REAL NOT NULL DEFAULT 0,
  min_qty REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS stock_moves (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id INTEGER NOT NULL REFERENCES stock_items(id) ON DELETE CASCADE,
  delta REAL NOT NULL,
  reason TEXT DEFAULT '',
  case_id INTEGER REFERENCES cases(id),
  user_id INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Prețuri personalizate pe client (doctor/clinică). Lipsa unui rând = prețul din lista generală.
CREATE TABLE IF NOT EXISTS client_prices (
  doctor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  work_type_id INTEGER NOT NULL REFERENCES work_types(id) ON DELETE CASCADE,
  price REAL,
  price_cad REAL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (doctor_id, work_type_id)
);

-- Modalitatea de plată convenită pentru raportul unui client (doar intern, nu apare pe raport)
CREATE TABLE IF NOT EXISTS settlements (
  doctor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  split TEXT NOT NULL,              -- JSON {moneda: {factura|numerar|card: sumă}}
  totals TEXT NOT NULL,             -- JSON {moneda: total raport} la momentul confirmării
  status TEXT NOT NULL DEFAULT 'confirmat',   -- confirmat → trimis (la contabilitate) → facturat
  note TEXT NOT NULL DEFAULT '',
  updated_by INTEGER REFERENCES users(id),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  sent_at TEXT,
  PRIMARY KEY (doctor_id, period_start, period_end)
);

-- Rapoarte editate manual (doar textul raportului; cazurile rămân neschimbate)
CREATE TABLE IF NOT EXISTS report_edits (
  doctor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  data TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(id),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (doctor_id, period_start, period_end)
);

CREATE INDEX IF NOT EXISTS idx_cases_doctor ON cases(doctor_id);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
CREATE INDEX IF NOT EXISTS idx_files_case ON files(case_id);
CREATE INDEX IF NOT EXISTS idx_comments_case ON comments(case_id);

-- Baza de clinici (potențiali clienți), importată din Excel
CREATE TABLE IF NOT EXISTS clinics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ext_key TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  idno TEXT DEFAULT '',
  region TEXT DEFAULT '',
  locality TEXT DEFAULT '',
  address TEXT DEFAULT '',
  legal_address TEXT DEFAULT '',
  phones TEXT DEFAULT '',
  emails TEXT DEFAULT '',
  web TEXT DEFAULT '',
  leaders TEXT DEFAULT '',
  contacts TEXT DEFAULT '',
  founded TEXT DEFAULT '',
  employees INTEGER,
  branches INTEGER,
  hours TEXT DEFAULT '',
  brands TEXT DEFAULT '',
  activity TEXT DEFAULT '',
  ownership TEXT DEFAULT '',
  size TEXT DEFAULT '',
  revenue REAL,
  net_profit REAL,
  total_assets REAL,
  market_share REAL,
  founders TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'prospect',
  notes TEXT DEFAULT '',
  next_action TEXT,
  imported_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_clinics_status ON clinics(status);

-- Jurnalul notificărilor trimise (email / Telegram)
CREATE TABLE IF NOT EXISTS notif_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
  case_id INTEGER REFERENCES cases(id) ON DELETE CASCADE,
  channel TEXT NOT NULL,
  title TEXT NOT NULL,
  ok INTEGER NOT NULL,
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_cases_stage ON cases(stage);

-- Mai multe lucrări pe același pacient (ex. 2 coroane zirconiu + 2 metalo-ceramică)
CREATE TABLE IF NOT EXISTS case_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL DEFAULT 0,
  work_type_id INTEGER REFERENCES work_types(id),
  teeth TEXT NOT NULL DEFAULT '',
  quantity INTEGER NOT NULL DEFAULT 1,
  variant TEXT NOT NULL DEFAULT 'cad',
  price REAL NOT NULL DEFAULT 0,          -- totalul liniei
  currency TEXT NOT NULL DEFAULT 'MDL'
);
CREATE INDEX IF NOT EXISTS idx_items_case ON case_items(case_id);

-- Manopere (operațiuni făcute de tehnicieni) și tarifele lor, pentru salarizare
CREATE TABLE IF NOT EXISTS operations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'dinte',       -- dinte | caz
  price REAL NOT NULL DEFAULT 0,            -- tariful de bază pe unitate
  currency TEXT NOT NULL DEFAULT 'MDL',
  stage TEXT NOT NULL DEFAULT '',           -- etapa în care se face de obicei (o arată prima la scanare)
  active INTEGER NOT NULL DEFAULT 1,
  pos INTEGER NOT NULL DEFAULT 0
);
-- Tarif diferit pentru un anumit tehnician
CREATE TABLE IF NOT EXISTS tech_rates (
  tech_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  operation_id INTEGER NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
  price REAL NOT NULL,
  PRIMARY KEY (tech_id, operation_id)
);
-- Ce a făcut fiecare tehnician pe fiecare caz (tariful e înghețat la momentul înregistrării)
CREATE TABLE IF NOT EXISTS tech_work (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  tech_id INTEGER NOT NULL REFERENCES users(id),
  operation_id INTEGER REFERENCES operations(id),
  op_name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'dinte',
  qty REAL NOT NULL DEFAULT 1,
  rate REAL NOT NULL DEFAULT 0,
  amount REAL NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'MDL',
  done_on TEXT NOT NULL DEFAULT (date('now')),
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tw_tech ON tech_work(tech_id, done_on);
CREATE INDEX IF NOT EXISTS idx_tw_case ON tech_work(case_id);

-- Raport de salarizare editat manual (bonusuri, rețineri, rânduri ascunse), pe tehnician și perioadă
CREATE TABLE IF NOT EXISTS salary_edits (
  tech_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  data TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(id),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (tech_id, period_start, period_end)
);

-- Cereri de parteneriat trimise din site (clinici noi care vor cont)
CREATE TABLE IF NOT EXISTS partner_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  clinic TEXT NOT NULL,
  contact TEXT NOT NULL,
  phone TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  city TEXT NOT NULL DEFAULT '',
  message TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'nou',      -- nou | acceptat | respins
  user_id INTEGER REFERENCES users(id),
  handled_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Etapele de lucru ale fiecărui tip de lucrare (le stabilește laboratorul; se bifează la scanarea QR)
CREATE TABLE IF NOT EXISTS work_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  work_type_id INTEGER NOT NULL REFERENCES work_types(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  pos INTEGER NOT NULL DEFAULT 0,
  operation_id INTEGER REFERENCES operations(id),   -- (vechi) manopera legată; acum prețul e direct pe etapă
  price REAL,                                        -- tariful de bază al etapei; gol = fără cost
  unit TEXT NOT NULL DEFAULT 'dinte',                -- dinte (× nr. de dinți/elemente) | caz (o dată pe lucrare)
  active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_steps_wt ON work_steps(work_type_id, pos);
-- Etapele bifate pe fiecare lucrare dintr-un caz (item_id = 0 pentru cazurile vechi, fără linii)
CREATE TABLE IF NOT EXISTS step_done (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL DEFAULT 0,
  step_id INTEGER NOT NULL REFERENCES work_steps(id),
  step_name TEXT NOT NULL,
  done_by INTEGER REFERENCES users(id),
  work_id INTEGER,                                   -- rândul din tech_work creat automat
  done_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (case_id, item_id, step_id)
);
CREATE INDEX IF NOT EXISTS idx_stepdone_case ON step_done(case_id);

-- Preluarea unei etape (departamentul a primit lucrarea); predarea e în step_done
CREATE TABLE IF NOT EXISTS step_taken (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL DEFAULT 0,
  step_id INTEGER NOT NULL REFERENCES work_steps(id),
  taken_by INTEGER REFERENCES users(id),
  taken_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (case_id, item_id, step_id)
);
CREATE INDEX IF NOT EXISTS idx_steptaken_case ON step_taken(case_id);

-- Refaceri: o etapă trimisă înapoi (ex. carcasă greșită → încă o dată la CAM). Ce se bifase rămâne aici, în istoric.
CREATE TABLE IF NOT EXISTS step_redo (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL DEFAULT 0,
  step_id INTEGER NOT NULL REFERENCES work_steps(id),
  step_name TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  paid INTEGER NOT NULL DEFAULT 0,                   -- refacerea se plătește din nou tehnicianului?
  prev_by INTEGER REFERENCES users(id),              -- cine făcuse etapa prima dată
  prev_at TEXT,
  requested_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  closed INTEGER NOT NULL DEFAULT 0                  -- 1 = etapa a fost predată din nou
);
CREATE INDEX IF NOT EXISTS idx_stepredo_case ON step_redo(case_id);

-- Redeschideri ale unui caz livrat, pentru refacere (același caz, istoric păstrat)
CREATE TABLE IF NOT EXISTS case_reopens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  round INTEGER NOT NULL DEFAULT 1,
  reason TEXT NOT NULL DEFAULT '',
  prev_status TEXT,
  requested_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  closed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reopens_case ON case_reopens(case_id);

-- Departamentele laboratorului (Ghipsare, Design CAD...): etapele se grupează pe ele, tehnicienii țin de ele
CREATE TABLE IF NOT EXISTS departments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  pos INTEGER NOT NULL DEFAULT 0,
  division TEXT NOT NULL DEFAULT 'lab',
  active INTEGER NOT NULL DEFAULT 1
);

-- Tariful unei etape pentru un anumit tehnician (are prioritate față de tariful de bază × coeficient)
CREATE TABLE IF NOT EXISTS step_rates (
  tech_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  step_id INTEGER NOT NULL REFERENCES work_steps(id) ON DELETE CASCADE,
  price REAL NOT NULL,
  PRIMARY KEY (tech_id, step_id)
);

-- Setări interne ale platformei (de ex. „datele demo au fost șterse”)
CREATE TABLE IF NOT EXISTS app_meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL DEFAULT ''
);

-- Corespondența 1LAB → 1LAB CAM: ce produce CAM când predă etapa „Producție CAM” a unei lucrări 1LAB
-- qty: elem (nr. de dinți / elemente), buc (1 pe caz), platf (nr. de implanturi / platforme), sup / inf (1 dacă are dinți pe arcada sus / jos)
CREATE TABLE IF NOT EXISTS cam_map (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lab_wt_id INTEGER NOT NULL REFERENCES work_types(id) ON DELETE CASCADE,
  cam_wt_id INTEGER NOT NULL REFERENCES work_types(id) ON DELETE CASCADE,
  qty TEXT NOT NULL DEFAULT 'elem',
  pos INTEGER NOT NULL DEFAULT 0
);

-- Piese CAM găsite cu defect la verificare (șarje): rămân la etapă pentru refacere
CREATE TABLE IF NOT EXISTS cam_defects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL DEFAULT 0,
  step_id INTEGER NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  by_id INTEGER REFERENCES users(id),
  resolved INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Comenzi primite pe email (Gmail) la 1LAB CAM: recepția le verifică și le dă în lucru
CREATE TABLE IF NOT EXISTS inbox_mail (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  msg_id TEXT NOT NULL DEFAULT '',
  from_email TEXT NOT NULL DEFAULT '',
  from_name TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  links TEXT NOT NULL DEFAULT '',
  received_at TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'nou',
  case_id INTEGER,
  handled_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS inbox_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mail_id INTEGER NOT NULL REFERENCES inbox_mail(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  stored_name TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0
);

-- Utilaje cu ture fixe (ex. Sinter: 06/11/16/21) și turele puse: ce lucrări au intrat în fiecare tură
CREATE TABLE IF NOT EXISTS machines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  material TEXT NOT NULL,
  schedule TEXT NOT NULL DEFAULT '{}',
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS machine_shifts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  machine_id INTEGER NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
  slot_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'in',
  keys TEXT NOT NULL DEFAULT '[]',
  left_keys TEXT NOT NULL DEFAULT '[]',
  loaded_by INTEGER REFERENCES users(id),
  loaded_at TEXT NOT NULL DEFAULT (datetime('now')),
  out_by INTEGER REFERENCES users(id),
  out_at TEXT
);

-- Control zilnic (administrator): ce a verificat azi, pe caz sau pe punctele rutinei
CREATE TABLE IF NOT EXISTS daily_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  day TEXT NOT NULL,
  item TEXT NOT NULL,
  case_id INTEGER REFERENCES cases(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users(id),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Ce caz a văzut fiecare om din laborator (pentru „Modificări la cazuri”: scanări/probe noi după ultima vizită)
CREATE TABLE IF NOT EXISTS case_seen (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  seen_at TEXT NOT NULL,
  PRIMARY KEY (user_id, case_id)
);

-- Printare 3D: partea (model sau gingie „:g”) a unei lucrări deja eliberată de pe printer, cât așteaptă cealaltă parte
CREATE TABLE IF NOT EXISTS print_rel (
  key TEXT PRIMARY KEY,
  at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Reprint: un singur fișier de printat din nou (ex. un model cu defect descoperit după eliberare), fără să se refacă etapa
CREATE TABLE IF NOT EXISTS print_redo (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  file_id INTEGER NOT NULL,
  filename TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  status TEXT NOT NULL DEFAULT 'open',
  done_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  done_at TEXT
);

-- Încercări greșite de autentificare (blocare temporară contra ghicirii parolei)
CREATE TABLE IF NOT EXISTS login_fail (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '',
  at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_login_fail_email ON login_fail(email, at);
CREATE INDEX IF NOT EXISTS idx_login_fail_ip ON login_fail(ip, at);

-- 1LAB CAD Separare: separările bară titan / zirconiu (fișierele stau în Blob, sub sep/<id>/)
CREATE TABLE IF NOT EXISTS sep_jobs (
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'simpla',
  wax_name TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'nou',
  stage TEXT NOT NULL DEFAULT '',
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  zip_name TEXT NOT NULL DEFAULT '',
  report TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sep_jobs_created ON sep_jobs(created_at);

-- Split Bar: limita de separare trasată manual de tehnician (puncte în coordonatele STL-ului), ca model pentru separarea automată
CREATE TABLE IF NOT EXISTS sep_marks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL DEFAULT '',
  wax_name TEXT NOT NULL DEFAULT '',
  gum_name TEXT NOT NULL DEFAULT '',
  data TEXT NOT NULL DEFAULT '',
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
