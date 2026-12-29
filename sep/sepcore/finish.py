"""After `engine.py assemble`: CAM cleanup, automatic checks, light preview for the browser, ZIP with the final STLs.
usage: python3 -I finish.py OUT "LABEL"   -> OUT/result.zip, OUT/preview.json, OUT/report.json
"""
import sys, os, json, base64, zipfile, re, pickle, time
import numpy as np, trimesh
from scipy.spatial import cKDTree
od, label = sys.argv[1], sys.argv[2]
t0 = time.time()
ctx = pickle.load(open(os.path.join(od, 'ctx.pkl'), 'rb'))
T = ctx['T']; plats = ctx['plats']; plat_racc = ctx['plat_racc']
safe = re.sub(r'[^0-9A-Za-z._ -]+', '_', label).strip().replace(' ', '_') or 'lucrare'
rep = {'label': label, 'checks': {}}

def clean(m):
    m.merge_vertices(); m.update_faces(m.nondegenerate_faces()); m.remove_unreferenced_vertices()
    trimesh.repair.fix_normals(m); return m
bar = clean(trimesh.load(os.path.join(od, 'bara_titan_auto_work.stl'), process=False))
zr = clean(trimesh.load(os.path.join(od, 'zr_auto_work.stl'), process=False))
wax = trimesh.load(os.path.join(od, '_w.stl'))
for nm, m in (('bar', bar), ('zr', zr)):
    rep[nm] = dict(watertight=bool(m.is_watertight), winding=bool(m.is_winding_consistent),
                   bodies=len(m.split(only_watertight=False)), volume=round(float(m.volume), 1), faces=int(len(m.faces)))
# 1) connections: the wax surface of every platform + internal connection must lie on the bar (exact copy)
S = trimesh.sample.sample_surface_even(wax, 400000)[0]
conn = []
for (c, u, b0, t1, Rp) in plats:
    d = S - c; t = d @ u - b0; rr = np.linalg.norm(d - np.outer(d @ u, u), axis=1)
    Q = S[(rr < 2.35) & (t < 3.2)]
    dd = np.concatenate([trimesh.proximity.closest_point(bar, Q[s:s + 800])[1] for s in range(0, len(Q), 800)]) if len(Q) else np.zeros(1)
    conn.append(round(float(dd.max()), 4))
rep['checks']['connections'] = dict(n=len(conn), ok=int(sum(x < 0.005 for x in conn)), max_dev=conn)
# 2) undercuts on the insertion axis (bar faces under zirconia facing down, tissue surface excluded)
Zt = cKDTree(trimesh.sample.sample_surface_even(zr, 300000)[0]); fc = bar.triangles_center
cov = Zt.query(fc)[0] < 0.25; nz = bar.face_normals[:, 2]; A = bar.area_faces
Wt = cKDTree(S); uc = cov & (nz < -0.05) & (Wt.query(fc)[0] > 0.15)
rep['checks']['undercut_mm2'] = round(float(A[uc].sum()), 2)
# 3) screw channels open through the zirconia (points on the channel axis above the connection are not inside zr)
chan_ok = 0
for i, (c, u, b0, t1, Rp) in enumerate(plats):
    ts = np.arange(t1 + 1.0, t1 + 25, 0.5); P = c + np.outer(ts, u)
    P = P[P[:, 2] < wax.bounds[1, 2] + 0.5]
    chan_ok += int(len(P) == 0 or not zr.contains(P).any())
rep['checks']['channels'] = dict(n=len(plats), open=chan_ok)
rep['ok'] = bool(rep['bar']['watertight'] and rep['zr']['watertight'] and rep['bar']['bodies'] == 1 and rep['zr']['bodies'] == 1
                 and rep['checks']['connections']['ok'] == len(plats) and chan_ok == len(plats))
# 4) ZIP with the final STLs in the original wax-up coordinates
Ti = np.linalg.inv(T)
zp = os.path.join(od, 'result.zip')
with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for nm, m in (('bara_titan', bar), ('zirconiu', zr)):
        o = m.copy(); o.apply_transform(Ti)
        z.writestr(f'{safe}_{nm}_AUTO.stl', o.export(file_type='stl'))
rep['files'] = [f'{safe}_bara_titan_AUTO.stl', f'{safe}_zirconiu_AUTO.stl']
# 5) light preview for the browser (work frame, decimated, int16 at 2 um)
try:
    import fast_simplification as fs
except ImportError:
    fs = None
cen = wax.bounds.mean(0)
def enc(m, target):
    v, f = m.vertices.astype(np.float32), m.faces.astype(np.int64)
    if fs is not None and len(f) > target: v, f = fs.simplify(v, f, target_reduction=1 - target / len(f))
    q = np.round((v - cen) / 0.002).astype(np.int16)
    return {'v': base64.b64encode(q.tobytes()).decode(), 'f': base64.b64encode(np.asarray(f, np.uint32).tobytes()).decode()}
cxy = ctx['cxy']; imps = []
order = sorted(range(len(plats)), key=lambda i: np.arctan2(plats[i][0][0] - cxy[0], -(plats[i][0][1] - cxy[1])))
for k, i in enumerate(order):
    c, u, b0, t1, Rp = plats[i]
    q = c + u * (b0 + 3) - cen; rad = np.r_[c[:2] - cxy, 0]; rad /= np.linalg.norm(rad); nn = np.cross(u, rad); nn /= np.linalg.norm(nn)
    imps.append({'name': str(k + 1), 'p': np.round(q, 3).tolist(), 'n': np.round(nn, 4).tolist(), 'u': np.round(u, 4).tolist()})
json.dump({'scale': 0.002, 'bar': enc(bar, 90000), 'zr': enc(zr, 110000), 'implants': imps, 'ins': [0, 0, 1]},
          open(os.path.join(od, 'preview.json'), 'w'))
rep['seconds'] = round(time.time() - t0, 1)
json.dump(rep, open(os.path.join(od, 'report.json'), 'w'))
print(json.dumps(rep))
