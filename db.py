"""Conexiunea la baza de date: PostgreSQL (Neon, când există DATABASE_URL) sau SQLite (local, fără configurare).

Codul aplicației scrie interogările în stilul SQLite (parametri „?”, datetime('now') etc.).
Pentru PostgreSQL ele sunt traduse automat aici, iar rezultatele arată la fel ca rândurile din sqlite3
(acces după nume sau după poziție), ca restul aplicației să nu știe ce bază de date folosește.
"""
import os
import re
import time
import sqlite3
from functools import lru_cache

DATABASE_URL = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))

if IS_PG:
    import psycopg
    from psycopg.adapt import Dumper
    from psycopg.types.numeric import FloatLoader

    IntegrityError = psycopg.IntegrityError
    OperationalError = psycopg.OperationalError

    class _TextDumper(Dumper):
        """Datele calendaristice ajung în bază ca text („2026-11-30”), exact ca în SQLite."""
        oid = 0  # tip necunoscut: PostgreSQL îl potrivește coloanei

        def dump(self, obj):
            return str(obj).encode()

    class _BoolDumper(Dumper):
        """True/False ajung ca 1/0 (coloanele de tip „da/nu” sunt INTEGER, ca în SQLite)."""
        oid = 0

        def dump(self, obj):
            return b"1" if obj else b"0"
else:
    IntegrityError = sqlite3.IntegrityError
    OperationalError = sqlite3.OperationalError

# Tabelele fără coloana „id” (cheie compusă): la INSERT nu cerem id-ul înapoi
NO_ID_TABLES = {"client_prices", "settlements", "report_edits", "tech_rates", "salary_edits", "step_rates", "app_meta",
                "case_seen", "print_rel"}   # tabele fără coloana id (cheie compusă / text)

NOW_SQL = "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"
TODAY_SQL = "to_char(now() AT TIME ZONE 'Europe/Chisinau', 'YYYY-MM-DD')"   # „azi” = ziua din Moldova


# ------------------------------------------------------------------ traducerea SQLite → PostgreSQL
def _now_expr(m):
    fmt = "YYYY-MM-DD HH24:MI:SS" if m.group(1) == "datetime" else "YYYY-MM-DD"
    shift = f" + interval '{m.group(2)}'" if m.group(2) else ""
    tz = "UTC" if m.group(1) == "datetime" else "Europe/Chisinau"   # orele în UTC; „azi” = ziua din Moldova
    return f"to_char(now() AT TIME ZONE '{tz}'{shift}, '{fmt}')"


_RE_NOW = re.compile(r"\b(datetime|date)\('now'(?:\s*,\s*'([+-]?\d+ \w+)')?\)", re.I)
_RE_YM = re.compile(r"strftime\('%Y-%m',\s*([\w.]+)\)", re.I)
_RE_DATE = re.compile(r"(?<![\w.])date\(", re.I)
_RE_INSERT = re.compile(r"^\s*INSERT\s+(OR\s+IGNORE\s+)?INTO\s+(\w+)", re.I)


@lru_cache(maxsize=2048)
def translate(sql, has_params=True):
    """Întoarce (sql_postgres, tabel_insert | None, returning_id)."""
    sql = _RE_NOW.sub(_now_expr, sql)
    sql = _RE_YM.sub(r"substr(\1, 1, 7)", sql)
    sql = _RE_DATE.sub("sqlite_date(", sql)  # date(x) → primele 10 caractere (text, ca în SQLite)
    m = _RE_INSERT.match(sql)
    ignore = bool(m and m.group(1))
    if ignore:
        sql = sql[:m.start(1)] + sql[m.end(1):]
    # „?” → „%s”, „%” → „%%”, LIKE → ILIKE (în SQLite LIKE nu ține cont de majuscule); textul dintre apostrofuri rămâne neatins
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            lit = sql[i:j + 1]
            out.append(lit.replace("%", "%%") if has_params else lit)
            i = j + 1
            continue
        if ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%" if has_params else "%")
        else:
            out.append(ch)
        i += 1
    sql = re.sub(r"(?<![\w])LIKE(?![\w])", "ILIKE", "".join(out), flags=re.I)
    sql = sql.rstrip().rstrip(";")
    if ignore:
        sql += " ON CONFLICT DO NOTHING"
    table = m.group(2).lower() if m else None
    returning = bool(table) and table not in NO_ID_TABLES and not re.search(r"\bRETURNING\b", sql, re.I)
    if returning:
        sql += " RETURNING id"
    return sql, table, returning


def schema_to_pg(sql):
    """schema.sql (scris pentru SQLite) → PostgreSQL."""
    sql = re.sub(r"PRAGMA[^;]*;", "", sql)
    sql = re.sub(r"INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY", sql, flags=re.I)
    sql = re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)
    sql = sql.replace("(datetime('now'))", f"({NOW_SQL})").replace("(date('now'))", f"({TODAY_SQL})")
    return sql


def coltype_to_pg(typ):
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", typ)


# ------------------------------------------------------------------ rânduri și cursoare
class Row:
    """Ca sqlite3.Row: row["nume"], row[0], dict(row), row.keys()."""
    __slots__ = ("_keys", "_vals", "_idx")

    def __init__(self, keys, idx, vals):
        self._keys, self._idx, self._vals = keys, idx, vals

    def __getitem__(self, k):
        if isinstance(k, str):
            return self._vals[self._idx[k]]
        return self._vals[k]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def __eq__(self, other):
        return isinstance(other, Row) and self._vals == other._vals and self._keys == other._keys

    def __hash__(self):
        return hash(tuple(self._vals))

    def __repr__(self):
        return f"Row({dict(zip(self._keys, self._vals))!r})"


class PgCursor:
    def __init__(self, cur, lastrowid=None, rows=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount
        self._rows = rows
        if cur.description:
            self._keys = tuple(d.name for d in cur.description)
            self._idx = {k: i for i, k in reversed(list(enumerate(self._keys)))}  # la nume duble câștigă primul, ca în sqlite3
        else:
            self._keys = None

    def _wrap(self, vals):
        return Row(self._keys, self._idx, vals)

    def fetchone(self):
        if self._keys is None:
            return None
        if self._rows is not None:
            return self._wrap(self._rows.pop(0)) if self._rows else None
        r = self._cur.fetchone()
        return self._wrap(r) if r is not None else None

    def fetchall(self):
        if self._keys is None:
            return []
        if self._rows is not None:
            rows, self._rows = self._rows, []
        else:
            rows = self._cur.fetchall()
        return [self._wrap(r) for r in rows]

    def __iter__(self):
        return iter(self.fetchall())


STATS = {"n": 0, "t": 0.0}   # interogări și timp DB în cererea curentă (pentru jurnalul de viteză)


class PgConnection:
    """Interfața folosită de aplicație din sqlite3.Connection: execute, executemany, commit, rollback, close."""

    def __init__(self, url):
        self._url = url
        self._fresh = False
        self._open()

    def _open(self):
        self._conn = psycopg.connect(self._url, cursor_factory=psycopg.ClientCursor, connect_timeout=15,
                                     prepare_threshold=None)
        ad = self._conn.adapters
        ad.register_loader("numeric", FloatLoader)
        ad.register_dumper(bool, _BoolDumper)
        for t in (__import__("datetime").date, __import__("datetime").datetime):
            ad.register_dumper(t, _TextDumper)

    @property
    def usable(self):
        return not (self._conn.closed or self._conn.broken)

    def reuse(self):
        """Conexiunea rămâne deschisă între cereri (fără un nou handshake TLS la Neon la fiecare pagină)."""
        self._fresh = True

    def release(self):
        try:
            self._conn.rollback()
        except Exception:  # noqa: BLE001
            pass

    def execute(self, sql, args=()):
        args = tuple(args) if args else ()
        pg_sql, _table, returning = translate(sql, bool(args))
        t0 = time.perf_counter()
        try:
            return self._execute(pg_sql, args, returning)
        finally:
            STATS["n"] += 1
            STATS["t"] += time.perf_counter() - t0

    def _execute(self, pg_sql, args, returning):
        try:
            cur = self._conn.cursor()
            cur.execute(pg_sql, args or None)
        except psycopg.OperationalError:
            if not self._fresh:
                raise
            # conexiunea păstrată a fost închisă de server între timp: una nouă și încă o dată
            self.close()
            self._open()
            cur = self._conn.cursor()
            cur.execute(pg_sql, args or None)
        self._fresh = False
        lastrowid = None
        if returning:
            r = cur.fetchone()
            lastrowid = r[0] if r else None
            return PgCursor(cur, lastrowid, rows=[])
        return PgCursor(cur)

    def executemany(self, sql, seq):
        last = None
        for args in seq:
            last = self.execute(sql, args)
        return last

    def executescript(self, script):
        with self._conn.cursor() as cur:
            cur.execute(script)

    def commit(self):
        t0 = time.perf_counter()
        self._conn.commit()
        STATS["n"] += 1
        STATS["t"] += time.perf_counter() - t0

    def rollback(self):
        self._conn.rollback()

    def close(self):
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    def columns(self, table):
        cur = self._conn.cursor()
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s",
                    (table,))
        return {r[0] for r in cur.fetchall()}

    def lock(self):
        """Un singur server face inițializarea bazei de date odată (celelalte așteaptă cel mult 15 s).
        Lacăt de tranzacție (nu de sesiune): se eliberează singur la commit/rollback, deci nu poate rămâne agățat
        pe o conexiune din pool-ul Neon (lacătul vechi de sesiune bloca serverele noi 5 minute)."""
        try:
            self._conn.execute("SET LOCAL lock_timeout = '15s'")
            self._conn.execute("SELECT pg_advisory_xact_lock(424243)")
        except psycopg.errors.LockNotAvailable:
            self._conn.rollback()      # alt server inițializează chiar acum: continuăm (migrările sunt idempotente)

    def unlock(self):
        try:
            self._conn.commit()
        except Exception:  # noqa: BLE001
            self._conn.rollback()


# ------------------------------------------------------------------ SQLite (local)
class SqliteConnection(sqlite3.Connection):
    def execute(self, *a, **k):
        STATS["n"] += 1
        return super().execute(*a, **k)

    def columns(self, table):
        return {r[1] for r in self.execute(f"PRAGMA table_info({table})")}

    def lock(self):
        pass

    def unlock(self):
        pass


def connect(sqlite_path):
    if IS_PG:
        return PgConnection(DATABASE_URL)
    os.makedirs(os.path.dirname(sqlite_path), exist_ok=True)
    conn = sqlite3.connect(sqlite_path, factory=SqliteConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


PG_FUNCTIONS = """
CREATE OR REPLACE FUNCTION sqlite_date(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT substr(t, 1, 10) $$;
"""
