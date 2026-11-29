"""Generează asset-urile 3D pentru site (arcada procedurală din demo_models): public/static/site/arch.bin.

Format (little-endian): uint32 nTri, float32 scale, apoi pentru fiecare vârf (3*nTri):
int16 x,y,z (cuantizat, *scale = mm), int8 nx,ny,nz, uint8 part (0 = gingie, 1..14 = dinți în ordinea arcadei).
"""
import math
import struct
import numpy as np
import demo_models as dm


def build():
    layout = dm.tooth_layout()
    parts = []
    gv, gf = dm.gum_mesh(layout, steps=170)
    parts.append((np.array(gv), np.array(gf), 0))
    # dinții în ordinea arcadei: 37..31, 41..47
    order = sorted(layout, key=lambda t: math.atan2(t["c"][0], -t["c"][1]))
    for i, t in enumerate(order, 1):
        v, f = dm.crown_mesh(t, nr=12, nt=40)
        parts.append((np.array(v), np.array(f), i))
    P, N, ID = [], [], []
    allv = np.concatenate([p[0] for p in parts])
    center = (allv.max(0) + allv.min(0)) / 2
    for v, f, pid in parts:
        v = v - center
        # normale pe vârf (netede)
        vn = np.zeros_like(v)
        tri = v[f]
        fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        for k in range(3):
            np.add.at(vn, f[:, k], fn)
        vn /= np.linalg.norm(vn, axis=1, keepdims=True) + 1e-9
        P.append(v[f].reshape(-1, 3)); N.append(vn[f].reshape(-1, 3)); ID.append(np.full(len(f) * 3, pid, np.uint8))
    P, N, ID = np.concatenate(P), np.concatenate(N), np.concatenate(ID)
    scale = float(np.abs(P).max() / 32000)
    q = np.round(P / scale).astype(np.int16)
    nq = np.round(N * 127).astype(np.int8)
    out = bytearray(struct.pack("<If", len(P) // 3, scale))
    rec = np.zeros(len(P), dtype=[("p", "<i2", 3), ("n", "i1", 3), ("id", "u1")])
    rec["p"], rec["n"], rec["id"] = q, nq, ID
    out += rec.tobytes()
    open("public/static/site/arch.bin", "wb").write(out)
    print("tris", len(P) // 3, "bytes", len(out), "extent mm", P.min(0).round(1), P.max(0).round(1))


if __name__ == "__main__":
    build()
