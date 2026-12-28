"""Ocuparea platformei de imprimare/sinterizare (disc Ø150 mm): amprenta fiecărui STL văzut de sus
și o așezare automată cât mai compactă, ca să se vadă cât din platformă ocupă tura următoare.

Amprenta = proiecția piesei pe planul XY (așa cum e orientată din CAD), rasterizată la CELL mm.
Așezarea: piesele de la mare la mic, fiecare încercată în ROT rotații, pusă în prima poziție liberă
(de sus în jos, de la stânga la dreapta) găsită prin corelație FFT cu harta ocupată."""
import base64
import re
import struct
import zlib

import numpy as np

CELL = 0.5          # mm pe celulă
ROT = 8             # rotații încercate (la 45°)
MAX_PTS = 600_000


# ---------------------------------------------------------------- citirea STL
def read_tris(path):
    """Triunghiurile (N×3×3) din STL binar sau ASCII."""
    with open(path, "rb") as fh:
        head = fh.read(84)
        rest = fh.read()
    n = struct.unpack("<I", head[80:84])[0] if len(head) >= 84 else 0
    if n and len(rest) == n * 50:
        dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
        return np.frombuffer(rest, dtype=dt, count=n)["v"].astype(np.float64)
    txt = (head + rest).decode("ascii", "ignore")
    nums = re.findall(r"vertex\s+([-+\deE.]+)\s+([-+\deE.]+)\s+([-+\deE.]+)", txt)
    if not nums:
        raise ValueError("fișierul nu pare un STL valid")
    v = np.array(nums, dtype=np.float64)
    return v[: len(v) // 3 * 3].reshape(-1, 3, 3)


def read_points(path):
    """Vârfurile + centrele triunghiurilor (N×3), din STL binar sau ASCII."""
    with open(path, "rb") as fh:
        head = fh.read(84)
        rest = fh.read()
    n = struct.unpack("<I", head[80:84])[0] if len(head) >= 84 else 0
    if n and len(rest) == n * 50:
        dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
        tri = np.frombuffer(rest, dtype=dt, count=n)["v"].astype(np.float64)
    else:
        txt = (head + rest).decode("ascii", "ignore")
        nums = re.findall(r"vertex\s+([-+\deE.]+)\s+([-+\deE.]+)\s+([-+\deE.]+)", txt)
        if not nums:
            raise ValueError("fișierul nu pare un STL valid")
        v = np.array(nums, dtype=np.float64)
        tri = v[: len(v) // 3 * 3].reshape(-1, 3, 3)
    if len(tri) > MAX_PTS:
        tri = tri[:: int(np.ceil(len(tri) / MAX_PTS))]
    pts = np.concatenate([tri.reshape(-1, 3), tri.mean(axis=1)])
    for a, b in ((0, 1), (1, 2), (2, 0)):           # mijlocul laturilor: umple triunghiurile mari
        pts = np.concatenate([pts, (tri[:, a] + tri[:, b]) / 2])
    return pts


# ---------------------------------------------------------------- măști
def _shift_or(m, r):
    """Dilatare cu un pătrat (2r+1)×(2r+1), fără scipy."""
    if r <= 0:
        return m
    h, w = m.shape
    out = np.zeros((h + 2 * r, w + 2 * r), bool)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out[dy:dy + h, dx:dx + w] |= m
    return out


def _erode(m, r):
    if r <= 0:
        return m
    inv = ~np.pad(m, r, constant_values=False)
    return ~_shift_or(inv, r)[2 * r:-2 * r, 2 * r:-2 * r]


def _fill_holes(m):
    """Umple golurile închise (piesele pline văzute de sus), cu flood-fill din margine."""
    h, w = m.shape
    outside = np.zeros((h + 2, w + 2), bool)
    free = ~np.pad(m, 1, constant_values=False)
    outside[0, :] = outside[-1, :] = outside[:, 0] = outside[:, -1] = True
    outside &= free
    while True:
        grown = outside.copy()
        grown[1:, :] |= outside[:-1, :]
        grown[:-1, :] |= outside[1:, :]
        grown[:, 1:] |= outside[:, :-1]
        grown[:, :-1] |= outside[:, 1:]
        grown &= free
        if grown.sum() == outside.sum():
            break
        outside = grown
    return ~outside[1:-1, 1:-1]


def mask_from_xy(xy):
    xy = xy - xy.min(axis=0)
    ij = np.floor(xy / CELL).astype(int)
    w, h = ij[:, 0].max() + 1, ij[:, 1].max() + 1
    m = np.zeros((h, w), bool)
    m[ij[:, 1], ij[:, 0]] = True
    m = _erode(_shift_or(m, 2), 2)                   # închide golurile mici dintre puncte
    m = _fill_holes(m)
    ys, xs = np.nonzero(m)
    return m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def footprint(path):
    """Amprenta piesei: dict cu w, h, b (biți base64), a (mm²)."""
    pts = read_points(path)
    m = mask_from_xy(pts[:, :2])
    return encode(m)


def encode(m):
    return dict(w=int(m.shape[1]), h=int(m.shape[0]), a=round(float(m.sum()) * CELL * CELL, 1),
                b=base64.b64encode(np.packbits(m.ravel())).decode())


def decode(fp):
    bits = np.unpackbits(np.frombuffer(base64.b64decode(fp["b"]), np.uint8))[: fp["w"] * fp["h"]]
    return bits.reshape(fp["h"], fp["w"]).astype(bool)


def blob(area_mm2):
    """Amprentă estimată (fără STL): un oval cu suprafața dată."""
    r = np.sqrt(area_mm2 / np.pi / 0.8)
    a, b = r * 1.12 / CELL, r * 0.72 / CELL
    yy, xx = np.mgrid[-b:b + 1, -a:a + 1]
    return (xx / a) ** 2 + (yy / b) ** 2 <= 1


def rotate(m, deg):
    if deg % 360 == 0:
        return m
    ys, xs = np.nonzero(m)
    t = np.radians(deg)
    x, y = xs * np.cos(t) - ys * np.sin(t), xs * np.sin(t) + ys * np.cos(t)
    return mask_from_xy(np.stack([x, y], 1) * CELL)


# ---------------------------------------------------------------- așezarea
def pack(pieces, diameter=150.0, margin=0.05, gap=2.0, rect=None):
    """pieces: [{id, mask}] → dict(pct, used, usable, placed=[{id,x,y,deg,mask,pad}], left=[id], G). pct include distanța dintre piese.
    rect=(lățime, adâncime) mm: platformă dreptunghiulară (printerele 3D), altfel disc cu diametrul dat."""
    if rect:
        Gw, Gh = int(np.ceil(rect[0] / CELL)), int(np.ceil(rect[1] / CELL))
        mw, mh = int(round(rect[0] * margin / 2 / CELL)), int(round(rect[1] * margin / 2 / CELL))
        occ = np.ones((Gh, Gw), bool)
        occ[mh:Gh - mh, mw:Gw - mw] = False
    else:
        R = diameter / 2 * (1 - margin)
        Gw = Gh = int(np.ceil(2 * R / CELL)) + 1
        yy, xx = np.mgrid[0:Gh, 0:Gw]
        c = (Gh - 1) / 2
        occ = ((xx - c) ** 2 + (yy - c) ** 2) * CELL * CELL > R * R      # în afara zonei utile = ocupat
    G = Gw
    half = max(1, int(round(gap / 2 / CELL)))
    usable = float((~occ).sum()) * CELL * CELL
    order = sorted(pieces, key=lambda p: -p["mask"].sum())
    placed, left, used = [], [], 0.0
    F = np.fft.rfft2
    for p in order:
        best = None
        for k in range(ROT):
            deg = 360 / ROT * k
            body = rotate(p["mask"], deg)
            pad = _shift_or(body, half)                    # piesa + jumătate din distanța dintre piese
            ph, pw = pad.shape
            if ph > Gh or pw > Gw:
                continue
            shape = (Gh + ph, Gw + pw)
            corr = np.fft.irfft2(F(occ.astype(np.float32), shape) * np.conj(F(pad.astype(np.float32), shape)), shape)
            valid = corr[: Gh - ph + 1, : Gw - pw + 1] < 0.5
            if not valid.any():
                continue
            ys, xs = np.nonzero(valid)
            i = int(np.argmin(ys * G + xs))                # cea mai de sus, apoi cea mai din stânga
            cand = (int(ys[i]), int(xs[i]), deg, body, pad)
            if best is None or cand[0] * G + cand[1] < best[0] * G + best[1]:
                best = cand
        if best is None:
            left.append(p["id"])
            continue
        y, x, deg, body, pad = best
        occ[y:y + pad.shape[0], x:x + pad.shape[1]] |= pad
        bh, bw = body.shape
        placed.append(dict(id=p["id"], x=x + half, y=y + half, deg=deg, mask=body, pad=float(pad.sum()) * CELL * CELL))
        used += float(pad.sum()) * CELL * CELL       # ocuparea reală: piesa + distanța față de vecini
    return dict(pct=round(100 * used / usable, 1) if usable else 0, used=round(used), usable=round(usable),
                placed=placed, left=left, G=G, Gh=Gh, rect=bool(rect))


# ---------------------------------------------------------------- imaginea (PNG fără biblioteci)
def png(res, colors, size=None):
    """Harta platformei: discul util, piesele colorate după id (colors: id → (r,g,b))."""
    G = res["G"]
    Gh = res.get("Gh", G)
    img = np.full((Gh, G, 3), 255, np.uint8)
    if res.get("rect"):
        img[:, :] = (241, 239, 234)
        img[:2, :] = img[-2:, :] = (180, 178, 169)
        img[:, :2] = img[:, -2:] = (180, 178, 169)
    else:
        yy, xx = np.mgrid[0:G, 0:G]
        c = (G - 1) / 2
        d2 = (xx - c) ** 2 + (yy - c) ** 2
        rr = (G - 1) / 2
        img[d2 <= rr * rr] = (241, 239, 234)
        ring = np.abs(np.sqrt(d2) - rr) < 1.2
        img[ring] = (180, 178, 169)
    for p in res["placed"]:
        m = p["mask"]
        h, w = m.shape
        y0, x0 = p["y"], p["x"]
        y1, x1 = min(Gh, y0 + h), min(G, x0 + w)
        sub = m[: y1 - y0, : x1 - x0]
        img[y0:y1, x0:x1][sub] = colors.get(p["id"], (127, 119, 221))
        edge = sub & ~_erode(sub, 1)
        img[y0:y1, x0:x1][edge] = tuple(int(v * 0.6) for v in colors.get(p["id"], (127, 119, 221)))
    raw = b"".join(b"\x00" + img[i].tobytes() for i in range(Gh))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", G, Gh, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(data).decode()
