"""Miniaturi PNG pentru fișierele STL (fără biblioteci grafice): piesa văzută de sus, ușor înclinată, cu lumină,
ca să se recunoască forma în listă. Triunghiurile sunt eșantionate în puncte și desenate cu z-buffer."""
import base64
import struct
import zlib

import numpy as np

import platform_pack

MAX_TRIS = 400_000


def _png(img):
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[i].tobytes() for i in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def render(paths, size=160, bg=(32, 36, 43), color=(236, 231, 218), tilt=-30):
    """Una sau mai multe piese (aceeași lucrare) într-o singură poză. Întoarce bytes PNG."""
    tris = []
    for p in paths:
        try:
            t = platform_pack.read_tris(p)
        except Exception:
            continue
        if len(t) > MAX_TRIS:
            t = t[:: int(np.ceil(len(t) / MAX_TRIS))]
        tris.append(t)
    img = np.zeros((size, size, 3), np.uint8)
    img[:] = bg
    if not tris:
        return _png(img)
    T = np.concatenate(tris)
    c = (T.reshape(-1, 3).min(0) + T.reshape(-1, 3).max(0)) / 2
    a = np.radians(tilt)
    R = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    T = (T - c) @ R.T
    P = T.reshape(-1, 3)
    span = max(np.ptp(P[:, 0]), np.ptp(P[:, 1])) or 1
    scale = size * 0.86 / span
    # lumina: normala fiecărui triunghi (pe ambele fețe), dinspre stânga-sus-față
    nrm = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
    L = np.array([-0.4, 0.5, 0.77]); L /= np.linalg.norm(L)
    lam = np.abs(nrm @ L)
    spec = np.abs(nrm[:, 2]) ** 18 * 0.25
    # eșantionare: destule puncte cât latura cea mai mare să fie sub 0.7 px
    edge = np.max(np.linalg.norm(T[:, [1, 2, 0], :2] - T[:, :, :2], axis=2), axis=1) * scale
    k = int(np.clip(np.ceil(np.percentile(edge, 98) / 0.7), 1, 12))
    bc = np.array([(i, j, k - i - j) for i in range(k + 1) for j in range(k + 1 - i)], float) / k
    pts = np.einsum("bk,nkd->nbd", bc, T).reshape(-1, 3)
    sh = np.repeat(0.22 + 0.7 * lam + spec, len(bc))
    x = ((pts[:, 0] - P[:, 0].min()) * scale + (size - np.ptp(P[:, 0]) * scale) / 2).astype(int)
    y = ((P[:, 1].max() - pts[:, 1]) * scale + (size - np.ptp(P[:, 1]) * scale) / 2).astype(int)
    ok = (x >= 0) & (x < size) & (y >= 0) & (y < size)
    x, y, z, sh = x[ok], y[ok], pts[ok, 2], sh[ok]
    order = np.argsort(z)                            # cele mai apropiate (z mare) se scriu ultimele
    buf = np.full(size * size, -1.0)
    buf[y[order] * size + x[order]] = sh[order]
    buf = buf.reshape(size, size)
    have = buf >= 0
    col = np.clip(np.array(color)[None, None, :] * np.clip(buf, 0, 1.15)[..., None], 0, 255).astype(np.uint8)
    img[have] = col[have]
    return _png(img)


def data_uri(png_bytes):
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode()
