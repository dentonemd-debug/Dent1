"""Unde merge fiecare fișier de producție în 1LAB CAM: Sinter CrCo, Zirconiu, Titan, PMMA, Printare…

Ordinea indiciilor (de la cel mai sigur):
  1. fișierul exocad .constructionInfo: materialul ales pe fiecare dinte;
  2. cuvinte din numele fișierului (tabel editabil din admin);
  3. lucrările din caz: dacă e un singur material (sau dinții din nume se potrivesc cu o lucrare).
Ce nu se poate deduce rămâne „Nesortat”; oricine din laborator îl mută cu mâna (și atunci nu se mai schimbă automat).
"""
import os
import re
import xml.etree.ElementTree as ET

DESTS = ["Sinter CrCo", "Zirconiu", "Litiu disilicat", "Titan", "PMMA", "Printare", "Altele"]
UNSORTED = "Nesortat"
REF = "Referință"          # modele / antagoniști când cazul nu are printare: nu se produc

# cuvinte implicite din numele fișierelor (cuvânt → destinație). „waxup” și „slm” nu sunt aici: pot fi și zirconiu, și metal.
DEFAULT_RULES = [
    ("emax", "Litiu disilicat"), ("amber", "Litiu disilicat"), ("rosetta", "Litiu disilicat"), ("disilicat", "Litiu disilicat"),
    ("lithium", "Litiu disilicat"), ("litiu", "Litiu disilicat"),
    ("zr", "Zirconiu"), ("zirc", "Zirconiu"), ("zirconia", "Zirconiu"), ("zirconiu", "Zirconiu"),
    ("ti", "Titan"), ("titan", "Titan"), ("titanium", "Titan"), ("tibase", "Titan"), ("abutment", "Titan"),
    ("pmma", "PMMA"), ("temp", "PMMA"), ("provizoriu", "PMMA"),
    ("crco", "Sinter CrCo"), ("cocr", "Sinter CrCo"), ("sinter", "Sinter CrCo"), ("nem", "Sinter CrCo"),
    ("modelbase", "Printare"), ("modelgingiva", "Printare"), ("model", "Printare"), ("die", "Printare"),
    ("gingiva", "Printare"), ("antagonist", "Printare"),
]
MODEL_RE = re.compile(r"model|gingiv|antag|\bdie\b|_die|die_", re.I)
# scanările intraorale (maxilar / mandibulă / preoperator / scanbody / ocluzie): referință, nu se produc
SCAN_RE = re.compile(r"maxillar|mandibul|upper.?jaw|lower.?jaw|preop|pre.?operat|scan.?body|scanbod|"
                     r"\bbite\b|ocluz|occlus|intraoral|\bscan\b|_scan|scan_|-scan|scan-|raw.?scan", re.I)
DATE_RE = re.compile(r"(?<!\d)(?:20\d{2}[-._]\d{1,2}[-._]\d{1,2}|\d{1,2}[-._]\d{1,2}[-._]20\d{2})(?!\d)")
PROD_EXT = (".stl", ".zip", ".ply", ".obj", ".3mf")
TEETH = {f"{q}{n}" for q in "1234" for n in "12345678"}


NO_ABUT_RE = re.compile(r"(?:without|w/o|no|fara|fără)[\s_\-]*abutment", re.I)


def tokens(name):
    stem = os.path.splitext(os.path.basename(name or ""))[0].lower()
    stem = DATE_RE.sub(" ", stem)          # datele (2026-12-12, 10.12.2026) nu sunt dinți
    stem = NO_ABUT_RE.sub(" ", stem)       # „tooth_without_abutment” = coroana, nu bontul de titan
    return [t for t in re.split(r"[^a-z0-9]+", stem) if t]


def name_teeth(name):
    """Dinții din numele fișierului exocad: „…_616-46-47-waxup…” → {46, 47}."""
    stem = DATE_RE.sub(" ", os.path.basename(name or ""))
    return {m for m in re.findall(r"(?<!\d)(\d{2})(?!\d)", stem) if m in TEETH}


def rule_dest(name, rules):
    """Destinația după cuvintele din nume (cuvintele scurte trebuie să fie exacte, cele lungi pot fi început de cuvânt)."""
    toks = tokens(name)
    for word, dest in rules:
        w = word.lower().strip()
        if not w:
            continue
        for t in toks:
            if t == w or (len(w) >= 4 and t.startswith(w)):
                return dest
    return None


def material_dest(text):
    """Denumirea materialului din exocad → destinația CAM."""
    t = (text or "").lower().strip()
    if not t or set(t) <= set("-– ."):
        return None
    codes = set(re.split(r"[\s,;/|]+", t))
    if codes & {"ls2", "ls", "lsi"}:
        return "Litiu disilicat"
    if codes & {"zi", "zr", "zro2", "zir"}:
        return "Zirconiu"
    if codes & {"ti", "tit"}:
        return "Titan"
    if codes & {"cc", "cocr", "crco", "nem", "npm"}:
        return "Sinter CrCo"
    if codes & {"pm", "pmma", "tmp"}:
        return "PMMA"
    if re.search(r"e\.?max|litiu|lithium|disilic|дисиликат|лития|amber|rosetta|\bls2\b|celtra|suprinity|n!ce", t):
        return "Litiu disilicat"
    if re.search(r"zirc|\bzr\b|zro|циркон", t):
        return "Zirconiu"
    if re.search(r"titan|\bti\b|tibase|титан", t):
        return "Titan"
    if re.search(r"pmma|пмма|temp|acryl|акрил|provis|provizor|времен", t):
        return "PMMA"
    if re.search(r"crco|cocr|co-?cr|cr-?co|cobalt|chrom|\bnem\b|non-?prec|sinter|laser|slm|metal|alloy|aliaj|кобальт|хром|металл|сплав", t):
        return "Sinter CrCo"
    if re.search(r"model|print|resin|rasin|модел|печат|смол", t):
        return "Printare"
    if re.search(r"wax|ceara|cast|воск", t):
        return None
    return "Altele"


def parse_construction_info(data):
    """Citește un .constructionInfo (XML exocad). Întoarce {"teeth": {dinte: material}, "files": {nume.stl: material}}.
    Formatul diferă între versiuni, așa că se caută generic: elemente care au un număr de dinte și un material."""
    out = {"teeth": {}, "files": {}, "colors": {}}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return out

    def low(tag):
        return tag.split("}")[-1].lower() if isinstance(tag, str) else ""

    for el in root.iter():
        kids = list(el)
        if not kids:
            continue
        num = None
        mats = []
        stls = []
        color = None
        for k in kids:
            tg, tx = low(k.tag), (k.text or "").strip()
            if not tx:
                continue
            if ("number" in tg or tg in ("tooth", "toothnumber", "fdi", "position")) and tx in TEETH:
                num = tx
            elif tg in ("material", "materialname", "materialtype", "materialdescription", "materialcode") \
                    and not set(tx) <= set("-– ."):
                mats.append(tx)
            if tg in ("toothcolor", "materialcolor", "shade", "toothshade", "color") and not set(tx) <= set("-– ."):
                color = tx[:20]
            if tx.lower().endswith(PROD_EXT):
                stls.append(os.path.basename(tx.replace("\\", "/")).lower())
        if color:      # culoarea pusă de designer în exocad (pe dinte sau pe fișier)
            if num:
                out["colors"].setdefault(num, color)
            for s_ in stls:
                out["colors"].setdefault(s_, color)
        mat = " ".join(mats)
        if mat:
            if num:
                out["teeth"].setdefault(num, mat)
            for s in stls:
                out["files"].setdefault(s, mat)
    return out


def classify(name, kind, *, rules, ci, parts, part_teeth, has_print):
    """Destinația unui fișier și motivul (afișat mic sub fișier).
    ci: {"teeth": {...}, "files": {...}} din toate constructionInfo-urile cazului
    parts: materialele CAM ale cazului (fără Printare); part_teeth: {material: set(dinți)}"""
    base = os.path.basename(name or "").lower()
    if SCAN_RE.search(base) and not MODEL_RE.search(base):
        return REF, "scanare"
    if MODEL_RE.search(base):
        return ("Printare", "model") if has_print else (REF, "model, cazul nu are printare")
    m = ci["files"].get(base)
    if m and material_dest(m):
        return material_dest(m), "constructionInfo"
    teeth = name_teeth(base)
    if teeth and ci["teeth"]:
        ds = {material_dest(ci["teeth"][t]) for t in teeth if t in ci["teeth"]} - {None}
        if len(ds) == 1:
            return ds.pop(), "constructionInfo"
    d = rule_dest(base, rules)
    if d and len(parts) == 1 and d not in parts and d != "Printare":
        # cazul are un singur material: un cuvânt din nume nu-l poate scoate din tura lui
        return next(iter(parts)), f"singurul material din caz (numele sugera {d})"
    if d:
        return d, "din nume"
    if len(parts) == 1:
        return next(iter(parts)), "singurul material din caz"
    if teeth and part_teeth:
        ds = {m for m, ts in part_teeth.items() if teeth & ts}
        if len(ds) == 1:
            return ds.pop(), "după dinți"
    return UNSORTED, ""
