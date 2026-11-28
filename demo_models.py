"""Generează fișiere demo realiste: arcadă dentară (PLY color), coroane (STL) și un CBCT sintetic (DICOM).

Totul e calculat din formule, fără fișiere externe. Coordonate în mm, axa Z în sus (spre ocluzal).
"""
import io
import math
import struct
import uuid
import zipfile
from datetime import date

import numpy as np

# ---------------------------------------------------------------------------
# Geometria arcadei (mandibulă)
# ---------------------------------------------------------------------------
# (nume, lățime mezio-distală, lățime vestibulo-orală, înălțime coroană, nr. rădăcini, lungime rădăcină)
TEETH = [
    ("1", 5.4, 6.0, 8.6, 1, 12.5),   # incisiv central
    ("2", 5.9, 6.3, 8.8, 1, 13.5),   # incisiv lateral
    ("3", 6.9, 7.6, 10.0, 1, 16.0),  # canin
    ("4", 7.0, 7.8, 8.2, 1, 14.0),   # premolar 1
    ("5", 7.2, 8.2, 7.8, 1, 14.5),   # premolar 2
    ("6", 11.2, 10.4, 7.4, 2, 14.0),  # molar 1
    ("7", 10.6, 10.0, 7.0, 2, 13.0),  # molar 2
]
KIND = {"1": "incisor", "2": "incisor", "3": "canine", "4": "premolar", "5": "premolar", "6": "molar", "7": "molar"}
ARCH_A, ARCH_B = 25.0, 50.0
GAP = 0.25


def arch_point(phi):
    return np.array([ARCH_A * math.sin(phi), -ARCH_B * (1 - math.cos(phi))])


def arch_tangent(phi):
    t = np.array([ARCH_A * math.cos(phi), -ARCH_B * math.sin(phi)])
    return t / np.linalg.norm(t)


def _arc_table(n=4000, phi_max=1.6):
    phis = np.linspace(0, phi_max, n)
    pts = np.stack([ARCH_A * np.sin(phis), -ARCH_B * (1 - np.cos(phis))], 1)
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return phis, np.concatenate([[0], np.cumsum(seg)])


_PHIS, _ARCLEN = _arc_table()


def phi_at(s):
    """Unghiul pe arcadă pentru lungimea de arc s (mm) de la linia mediană; s negativ = partea dreaptă."""
    return math.copysign(float(np.interp(abs(s), _ARCLEN, _PHIS)), s)


def tooth_layout():
    """Poziția, orientarea și dimensiunile celor 14 dinți (FDI 31-37 și 41-47)."""
    out = []
    for side, quadrant in ((1, 3), (-1, 4)):
        s = GAP / 2
        for name, w, d, h, roots, root_len in TEETH:
            center_s = s + w / 2
            phi = phi_at(side * center_s)
            c = arch_point(phi)
            t = arch_tangent(phi) * side  # spre distal
            n = np.array([t[1], -t[0]]) * side  # spre vestibular (exterior)
            if np.dot(n, c - np.array([0, -ARCH_B * 0.6])) < 0:
                n = -n
            out.append(dict(fdi=f"{quadrant}{name}", kind=KIND[name], c=c, t=t, n=n, a=w / 2, b=d / 2, h=h,
                            roots=roots, root_len=root_len))
            s += w + GAP
    return out


# ---------------------------------------------------------------------------
# Forma coroanei
# ---------------------------------------------------------------------------
BASE_Z = -1.5   # coroana pornește puțin sub creasta gingivală
EXP = 2.6       # exponentul superelipsei (formă de dreptunghi rotunjit)


def occlusal(kind, u, v):
    """Relieful ocluzal (mm). u = mezio-distal [-1,1], v = vestibulo-oral [-1,1] (v>0 vestibular)."""
    g = lambda cu, cv, su, sv, amp: amp * np.exp(-(((u - cu) / su) ** 2 + ((v - cv) / sv) ** 2))
    if kind == "incisor":
        return -0.6 * v ** 2
    if kind == "canine":
        return g(0, 0.1, 0.45, 0.6, 1.8) - 0.5 * v ** 2
    if kind == "premolar":
        return g(0, 0.38, 0.5, 0.32, 1.5) + g(0, -0.42, 0.45, 0.3, 0.9) - g(0, 0, 0.7, 0.16, 0.7)
    if kind == "molar":
        return (g(-0.45, 0.42, 0.32, 0.3, 1.4) + g(0.2, 0.45, 0.32, 0.3, 1.3) + g(0.72, 0.3, 0.22, 0.25, 0.8)
                + g(-0.42, -0.42, 0.32, 0.3, 1.5) + g(0.35, -0.42, 0.32, 0.3, 1.4)
                - g(0, 0, 1.2, 0.14, 0.8) - g(-0.1, 0, 0.12, 0.8, 0.5))
    if kind == "prep":
        return 0 * u
    return 0 * u


def crown_height(kind, h, rho, u, v):
    """Înălțimea suprafeței coroanei (z) într-un punct al amprentei (rho = distanța relativă de la centru)."""
    rho = np.clip(rho, 0, 1)
    prof = (1 - rho ** 5) ** 0.45
    top = h - (1.6 if kind != "prep" else 0.8)
    return BASE_Z + (top - BASE_Z) * prof + occlusal(kind, u, v) * prof ** 3


def crown_mesh(tooth, kind=None, scale=1.0, h=None, nr=16, nt=48, cap=False):
    """Plasa triunghiulară a unei coroane. Întoarce (vârfuri, fețe)."""
    kind = kind or tooth["kind"]
    a, b = tooth["a"] * scale, tooth["b"] * scale
    h = h or tooth["h"]
    verts = [(tooth["c"][0], tooth["c"][1], float(crown_height(kind, h, 0.0, 0.0, 0.0)))]
    for i in range(1, nr + 1):
        rho = (i / nr) ** 0.8
        for j in range(nt):
            th = 2 * math.pi * j / nt
            ct, st = math.cos(th), math.sin(th)
            lu = math.copysign(abs(ct) ** (2 / EXP), ct) * rho
            lv = math.copysign(abs(st) ** (2 / EXP), st) * rho
            z = float(crown_height(kind, h, rho, lu, lv))
            p = tooth["c"] + tooth["t"] * (lu * a) + tooth["n"] * (lv * b)
            verts.append((p[0], p[1], z))
    faces = []
    for j in range(nt):
        faces.append((0, 1 + j, 1 + (j + 1) % nt))
    for i in range(nr - 1):
        r0, r1 = 1 + i * nt, 1 + (i + 1) * nt
        for j in range(nt):
            j2 = (j + 1) % nt
            faces += [(r0 + j, r1 + j, r1 + j2), (r0 + j, r1 + j2, r0 + j2)]
    if cap:  # fundul coroanei (suprafața de așezare)
        ci = len(verts)
        verts.append((tooth["c"][0], tooth["c"][1], BASE_Z + 0.6))
        last = 1 + (nr - 1) * nt
        for j in range(nt):
            faces.append((ci, last + (j + 1) % nt, last + j))
    return verts, faces


# ---------------------------------------------------------------------------
# Gingia + soclul modelului
# ---------------------------------------------------------------------------
GUM_PROFILE = [(-7.5, -15), (-7.5, -6.6), (-7.5, -5), (-7.0, -2), (-5.8, -0.2), (-4.0, 0.9), (-1.5, 1.4), (1.5, 1.4),
               (4.0, 0.9), (5.8, -0.2), (7.0, -2), (7.5, -5), (7.5, -6.6), (7.5, -15)]


def gum_mesh(layout, steps=260):
    last = max(abs(phi_at(s)) for s in (np.sum([t[1] + GAP for t in TEETH]) + 3,))
    phis = np.linspace(-last, last, steps)
    verts, faces = [], []
    npf = len(GUM_PROFILE)
    for phi in phis:
        c = arch_point(phi)
        t = arch_tangent(phi)
        n = np.array([t[1], -t[0]])
        if np.dot(n, c - np.array([0, -ARCH_B * 0.6])) < 0:
            n = -n
        for off, z in GUM_PROFILE:
            p = c + n * off
            verts.append((p[0], p[1], z))
    for i in range(steps - 1):
        for k in range(npf):  # profilul e închis (include baza)
            k2 = (k + 1) % npf
            a, b2 = i * npf + k, i * npf + k2
            c2, d = (i + 1) * npf + k, (i + 1) * npf + k2
            faces += [(a, c2, d), (a, d, b2)]
    for end, flip in ((0, False), (steps - 1, True)):  # capace la capete
        ci = len(verts)
        ring = [end * npf + k for k in range(npf)]
        cx = sum(verts[r][0] for r in ring) / npf
        cy = sum(verts[r][1] for r in ring) / npf
        cz = sum(verts[r][2] for r in ring) / npf
        verts.append((cx, cy, cz))
        for k in range(npf):
            f = (ci, ring[k], ring[(k + 1) % npf])
            faces.append(f[::-1] if flip else f)
    return verts, faces


# ---------------------------------------------------------------------------
# Scriere fișiere
# ---------------------------------------------------------------------------
def write_ply(path, parts):
    """parts = [(vârfuri, fețe, (r,g,b))]"""
    verts, cols, faces = [], [], []
    for v, f, col in parts:
        off = len(verts)
        verts += v
        cols += col if isinstance(col, list) else [col] * len(v)
        faces += [(a + off, b + off, c + off) for a, b, c in f]
    with open(path, "wb") as fh:
        fh.write((f"ply\nformat binary_little_endian 1.0\ncomment 1lab.md demo\nelement vertex {len(verts)}\n"
                  "property float x\nproperty float y\nproperty float z\n"
                  "property uchar red\nproperty uchar green\nproperty uchar blue\n"
                  f"element face {len(faces)}\nproperty list uchar int vertex_indices\nend_header\n").encode())
        for (x, y, z), (r, g, b) in zip(verts, cols):
            fh.write(struct.pack("<3f3B", x, y, z, r, g, b))
        for a, b, c in faces:
            fh.write(struct.pack("<B3i", 3, a, b, c))


def write_stl(path, parts):
    tris = []
    for v, f in parts:
        tris += [(v[a], v[b], v[c]) for a, b, c in f]
    with open(path, "wb") as fh:
        fh.write(b"1lab.md demo crowns".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for p0, p1, p2 in tris:
            e1 = np.subtract(p1, p0)
            e2 = np.subtract(p2, p0)
            nn = np.cross(e1, e2)
            ln = np.linalg.norm(nn) or 1
            fh.write(struct.pack("<3f", *(nn / ln)))
            for p in (p0, p1, p2):
                fh.write(struct.pack("<3f", *p))
            fh.write(b"\0\0")


GUM_COLOR, TOOTH_COLOR, PREP_COLOR = (214, 118, 124), (244, 238, 222), (226, 214, 190)
BASE_COLOR = (226, 226, 220)  # soclul de gips


def make_scan(path, prepared=()):
    """Scanare intraorală a arcadei inferioare. Dinții din `prepared` sunt șlefuiți (bonturi)."""
    layout = tooth_layout()
    gv, gf = gum_mesh(layout)
    parts = [(gv, gf, [GUM_COLOR if z > -6 else BASE_COLOR for _, _, z in gv])]
    for t in layout:
        if t["fdi"] in prepared:
            parts.append((*crown_mesh(t, kind="prep", scale=0.72, h=4.6), PREP_COLOR))
        else:
            parts.append((*crown_mesh(t), TOOTH_COLOR))
    write_ply(path, parts)


def make_crowns(path, fdis):
    layout = {t["fdi"]: t for t in tooth_layout()}
    write_stl(path, [crown_mesh(layout[f], cap=True) for f in fdis])


# ---------------------------------------------------------------------------
# CBCT sintetic (DICOM)
# ---------------------------------------------------------------------------
def cbct_volume(nx=128, ny=112, nz=84, sp=0.5, seed=7):
    """Volum HU (int16) al mandibulei cu dinți, os cortical/spongios, canal mandibular și țesut moale."""
    rng = np.random.default_rng(seed)
    x0, y0, z0 = -32.0, -50.0, -31.0
    xs = x0 + sp * np.arange(nx)
    ys = y0 + sp * np.arange(ny)
    zs = z0 + sp * np.arange(nz)
    X, Y = np.meshgrid(xs, ys)  # (ny, nx)

    # distanța față de curba arcadei
    phis = np.linspace(-1.45, 1.45, 900)
    cx, cy = ARCH_A * np.sin(phis), -ARCH_B * (1 - np.cos(phis))
    d2 = (X[..., None] - cx) ** 2 + (Y[..., None] - cy) ** 2
    k = d2.argmin(-1)
    dist = np.sqrt(d2.min(-1))
    inside = (X ** 2 / ARCH_A ** 2 + ((Y + ARCH_B) / ARCH_B) ** 2) < 1  # spre limbă
    nsigned = np.where(inside, -dist, dist)  # >0 vestibular
    phi_k = phis[k]

    Z = zs[:, None, None]
    vol = np.full((nz, ny, nx), -1000.0, dtype=np.float32)

    # țesut moale (buze, obraji, limbă, planșeu)
    soft = (X ** 2 / 36 ** 2 + ((Y + 22) / 34) ** 2) < 1
    vol[(Z < 13) & soft[None]] = 40.0

    # mandibula: elipsă în secțiune (vestibulo-oral × vertical), mai înaltă anterior
    zc, hz = -15.5, 13.3
    hw = 6.4 + 1.2 * (np.abs(phi_k) / 1.45)[None]
    r = (nsigned[None] / hw) ** 2 + ((Z - zc) / hz) ** 2
    span = (np.abs(phi_k) < 1.42)[None]
    bone = (r < 1) & span
    vol[bone] = 380.0
    vol[bone & (r > 0.72)] = 1350.0  # corticala

    # canalul mandibular (zona molarilor și premolarilor)
    canal = ((nsigned[None] ** 2 + (Z + 17.5) ** 2) < 1.4 ** 2) & (np.abs(phi_k) > 0.55)[None] & span
    vol[canal] = 60.0

    # dinții: coroane (smalț + dentină) și rădăcini (dentină + pulpă)
    for t in tooth_layout():
        u = ((X - t["c"][0]) * t["t"][0] + (Y - t["c"][1]) * t["t"][1]) / t["a"]
        v = ((X - t["c"][0]) * t["n"][0] + (Y - t["c"][1]) * t["n"][1]) / t["b"]
        rho = (np.abs(u) ** EXP + np.abs(v) ** EXP) ** (1 / EXP)
        foot = rho < 1
        ztop = np.where(foot, crown_height(t["kind"], t["h"], rho, u, v), -99)[None]
        crown = foot[None] & (Z > BASE_Z) & (Z < ztop)
        vol[crown] = 1900.0
        enamel = crown & (Z > -0.2) & ((rho > 0.8)[None] | (Z > ztop - 1.4))
        vol[enamel] = 2900.0
        pulp_c = foot[None] & (rho < 0.32)[None] & (Z > BASE_Z) & (Z < ztop - 3.2)
        vol[pulp_c] = 250.0
        # rădăcini (con)
        root_offsets = [0.0] if t["roots"] == 1 else [-0.48, 0.48]
        for off in root_offsets:
            ru = (u - off) * t["a"]
            rv = v * t["b"]
            depth = np.clip((BASE_Z - Z) / t["root_len"], 0, 1)
            rad_u = (t["a"] * (0.55 if t["roots"] == 1 else 0.32)) * (1 - depth) + 0.4
            rad_v = (t["b"] * 0.55) * (1 - depth) + 0.4
            rr = (ru[None] / rad_u) ** 2 + (rv[None] / rad_v) ** 2
            root = (Z <= BASE_Z) & (Z > BASE_Z - t["root_len"]) & (rr < 1)
            vol[root] = 1800.0
            vol[root & (rr < 0.09)] = 250.0
            pdl = ((Z <= BASE_Z) & (Z > BASE_Z - t["root_len"] - 0.6) & (rr >= 1) & (rr < 1.35) & bone
                   & (vol > 300) & (vol < 1500))  # doar în os, nu peste rădăcinile vecinilor
            vol[pdl] = 900.0  # lamina dura

    # netezire ușoară + zgomot (ca la un aparat real)
    sm = vol.copy()
    for ax in range(3):
        sm += np.roll(vol, 1, ax) + np.roll(vol, -1, ax)
    vol = sm / 7.0
    vol += rng.normal(0, 35, vol.shape).astype(np.float32)
    meta = dict(nx=nx, ny=ny, nz=nz, sp=sp, origin=(x0, y0, z0))
    return np.clip(vol, -1024, 3071).astype(np.int16), meta


def _el(group, elem, vr, value):
    """Element DICOM explicit VR little endian."""
    if isinstance(value, str):
        raw = value.encode("ascii")
        if len(raw) % 2:
            raw += b"\0" if vr == "UI" else b" "
    else:
        raw = value
    if vr in ("OB", "OW", "OF", "SQ", "UT", "UN"):
        return struct.pack("<HH2sHI", group, elem, vr.encode(), 0, len(raw)) + raw
    return struct.pack("<HH2sH", group, elem, vr.encode(), len(raw)) + raw


def _uid():
    return "2.25." + str(uuid.uuid4().int)


def dicom_slice(pixels, meta, index, study_uid, series_uid, patient_id):
    nz = meta["nz"]
    x0, y0, z0 = meta["origin"]
    sp = meta["sp"]
    rows, cols = pixels.shape
    sop_uid = _uid()
    sop_class = "1.2.840.10008.5.1.4.1.1.2"  # CT Image Storage
    ts = "1.2.840.10008.1.2.1"  # Explicit VR Little Endian
    us = lambda v: struct.pack("<H", v)
    ds = lambda *v: "\\".join(f"{x:.4f}".rstrip("0").rstrip(".") for x in v)
    today = date.today().strftime("%Y%m%d")
    body = b"".join([
        _el(0x0008, 0x0008, "CS", "ORIGINAL\\PRIMARY\\AXIAL"),
        _el(0x0008, 0x0016, "UI", sop_class),
        _el(0x0008, 0x0018, "UI", sop_uid),
        _el(0x0008, 0x0020, "DA", today),
        _el(0x0008, 0x0060, "CS", "CT"),
        _el(0x0008, 0x0070, "LO", "1lab.md demo"),
        _el(0x0008, 0x103E, "LO", "CBCT mandibula (demo)"),
        _el(0x0010, 0x0010, "PN", "DEMO^PACIENT"),
        _el(0x0010, 0x0020, "LO", patient_id),
        _el(0x0018, 0x0050, "DS", ds(sp)),
        _el(0x0018, 0x0088, "DS", ds(sp)),
        _el(0x0020, 0x000D, "UI", study_uid),
        _el(0x0020, 0x000E, "UI", series_uid),
        _el(0x0020, 0x0011, "IS", "1"),
        _el(0x0020, 0x0013, "IS", str(index + 1)),
        _el(0x0020, 0x0032, "DS", ds(x0, -(y0 + sp * (rows - 1)), z0 + sp * index)),  # LPS: +Y = posterior
        _el(0x0020, 0x0037, "DS", "1\\0\\0\\0\\1\\0"),
        _el(0x0028, 0x0002, "US", us(1)),
        _el(0x0028, 0x0004, "CS", "MONOCHROME2"),
        _el(0x0028, 0x0010, "US", us(rows)),
        _el(0x0028, 0x0011, "US", us(cols)),
        _el(0x0028, 0x0030, "DS", ds(sp, sp)),
        _el(0x0028, 0x0100, "US", us(16)),
        _el(0x0028, 0x0101, "US", us(16)),
        _el(0x0028, 0x0102, "US", us(15)),
        _el(0x0028, 0x0103, "US", us(1)),
        _el(0x0028, 0x1050, "DS", "1000"),
        _el(0x0028, 0x1051, "DS", "4000"),
        _el(0x0028, 0x1052, "DS", "0"),
        _el(0x0028, 0x1053, "DS", "1"),
        _el(0x7FE0, 0x0010, "OW", pixels.astype("<i2").tobytes()),
    ])
    meta_body = b"".join([
        _el(0x0002, 0x0001, "OB", b"\x00\x01"),
        _el(0x0002, 0x0002, "UI", sop_class),
        _el(0x0002, 0x0003, "UI", sop_uid),
        _el(0x0002, 0x0010, "UI", ts),
        _el(0x0002, 0x0012, "UI", "2.25.1"),
    ])
    group_len = _el(0x0002, 0x0000, "UL", struct.pack("<I", len(meta_body)))
    return b"\0" * 128 + b"DICM" + group_len + meta_body + body


def make_cbct_zip(path, patient_id="P-0412"):
    vol, meta = cbct_volume()
    study, series = _uid(), _uid()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(meta["nz"]):
            # rândul 0 = anterior (în LPS rândurile cresc spre posterior)
            sl = vol[i][::-1, :]
            z.writestr(f"CBCT/IM{i + 1:04d}.dcm", dicom_slice(sl, meta, i, study, series, patient_id))
