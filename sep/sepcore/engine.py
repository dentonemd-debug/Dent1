"""Compartmented engine for the "separare de tip blender simpla" split (same rules as split.py).
Stages (each fits a 4 GB / 2 vCPU serverless function):
  analyze  : orientation, implants, global 2D maps, tile plan          -> ctx.npz
  tile K   : 3D split of one slab of the arch (with overlap)            -> tile_K.npz (mesh pieces)
  assemble : stitch slabs, exact booleans, outputs                      -> bara_titan_auto.stl, zr_auto.stl
usage:
  python3 -I engine.py analyze wax.stl OUT [--tiles 4]
  python3 -I engine.py tile OUT K
  python3 -I engine.py assemble OUT
"""
import sys, os, pickle, time, resource, gc
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse, subprocess, numpy as np, trimesh
from scipy import ndimage
from scipy.spatial import cKDTree
from skimage import measure
MODE = sys.argv[1]
ap = argparse.ArgumentParser()
ap.add_argument('mode')
if MODE == 'analyze':
    ap.add_argument('wax'); ap.add_argument('out')
    ap.add_argument('--tiles', type=int, default=4)
    ap.add_argument('--margin', type=float, default=8.0)
elif MODE == 'tile':
    ap.add_argument('out'); ap.add_argument('k', type=int)
else:
    ap.add_argument('out')
ap.add_argument('--cap', type=float, default=1.5)
ap.add_argument('--mlab', type=float, default=2.15)
ap.add_argument('--moth', type=float, default=1.1)
ap.add_argument('--gap', type=float, default=0.10)
ap.add_argument('--h', type=float, default=0.1)
ap.add_argument('--ppal', type=float, default=0.8, help='bar may protrude palatally beyond wax by this much')
ap.add_argument('--pin', type=float, default=1.1, help='min zr palatal over bar (upper part)')
ap.add_argument('--bot', type=float, default=0.0, help='height above tissue where palatal protrusion is allowed')
ap.add_argument('--no_shell', dest='shell', action='store_false', help='do NOT add zirconia outside the wax (default: add it where Ti would be exposed/thin)')
ap.add_argument('--zmin', type=float, default=1.2, help='min zirconia over the bar (real wax surface)')
ap.add_argument('--pmargin', type=float, default=0.2)
ap.add_argument('--cone_wall', type=float, default=0.3, help='titanium wall where the cone ends at the screw channel')
ap.add_argument('--cone_slope', type=float, default=0.37, help='radius decrease per mm of the connection cone')
ap.add_argument('--zmin_ling', type=float, default=0.9, help='min zirconia on the lingual side')
ap.add_argument('--tube_wall', type=float, default=0.2)
ap.add_argument('--crest_off', type=float, default=-0.3, help='buccal margin relative to ridge crest (+ = lingual of crest)')
ap.add_argument('--mz', type=float, default=1.0, help='height of the tissue zone where the buccal margin rule applies')
ap.add_argument('--zmin_buc', type=float, default=-0.2, help='zirconia layer on the buccal flank down to the gingiva')
ap.add_argument('--taper', type=float, default=5.0, help='taper of the bar walls (deg per wall) relative to the insertion axis')
ap.add_argument('--ins_max', type=float, default=0.0, help='max tilt searched for the insertion axis')
ap.add_argument('--base_buc', type=float, default=1.5, help='bar base inset from the buccal outline')
ap.add_argument('--base_ling', type=float, default=0.8, help='bar base inset from the lingual outline')
ap.add_argument('--base_h', type=float, default=1.5)
ap.add_argument('--gap_free', type=float, default=0.01)
ap.add_argument('--chan_raise', type=float, default=1.2)
ap.add_argument('--minw', type=float, default=3.2, help='min width of the titanium base at the tissue')
ap.add_argument('--shell_h', type=float, default=0.9, help='no zirconia added outside the wax this close to the gingiva')
ap.add_argument('--ptery_cut', type=float, default=1.2, help='separation plane this far into the distal of the last tooth')
ap.add_argument('--ptery_sleeve', type=int, default=0)
ap.add_argument('--sleeve_wall', type=float, default=0.6)
ap.add_argument('--collar', type=float, default=0.5, help='height of the untapered collar at the margin')
ap.add_argument('--lip', type=float, default=0.3, help='fine titanium lip at the margin (outward offset)')
ap.add_argument('--lip_h', type=float, default=0.52)
ap.add_argument('--mocc', type=float, default=1.5, help='min zr over bar from occlusal-facing surfaces')
ap.add_argument('--smooth', type=float, default=0.8)
ap.add_argument('--flip', action='store_true', help='force flip occlusal/tissue')
ap.add_argument('--frame', default=None, help='optional 4x4 .npy transform wax->work frame (occlusal +z)')
ap.add_argument('--gum', default=None, help='optional gingiva STL (same coordinates as the wax-up) to place the separation limit')
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)
log = lambda *x: print(*x, flush=True)
mem = lambda tag='': log('   [mem %.2f GB] %s' % (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, tag))
CTX = os.path.join(a.out, 'ctx.pkl')
if MODE != 'analyze':                      # all parameters come from the analysis stage
    ctx = pickle.load(open(CTX, 'rb'))
    for k_, v_ in ctx['args'].items(): setattr(a, k_, v_)
VOX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vox')
if os.path.exists(VOX) and not os.access(VOX, os.X_OK):      # bundled read-only / without the exec bit -> copy to /tmp
    import shutil as _sh
    _t = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'vox_sep'); _sh.copyfile(VOX, _t); os.chmod(_t, 0o755); VOX = _t
if not os.path.exists(VOX):
    VOX = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'vox_sep')
    if not os.path.exists(VOX):
        subprocess.run(['gcc', '-O3', '-o', VOX, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vox.c'), '-lm'], check=True)

def axd(P2, zz, c, u):   # distance of the slice points to the implant axis (above the platform)
    d = np.concatenate([P2 - c[:2], np.full(P2.shape[:2] + (1,), zz - c[2])], -1)
    t = d @ u; q = d - t[..., None] * u
    return np.where(t > -1.0, np.sqrt((q ** 2).sum(-1)), 1e9)
def prot_profile(i, extra_r=0.0, extra_t=0.0):
    c, u, b0, t1, Rp = plats[i]
    R = Rp + a.pmargin + extra_r; ra = plat_racc[i]
    ptop = max(plat_top[i], b0 + 0.5)
    rend = ra + a.cone_wall + extra_r
    tend = ptop + (R - rend) / a.cone_slope
    tend = max(tend, t1 + 0.6)
    if u[2] < np.cos(np.radians(20)):
        tend = max(t1 + 0.6, ptop + 0.5)
    return np.array([[0, b0 - 1.0 - extra_t], [R, b0 - 1.0 - extra_t], [R, ptop], [rend, tend + extra_t], [0, tend + extra_t]])
def in_plat(q, extra=0.5, up=0.5):
    m = np.zeros(len(q), bool)
    for i_, (c, u, b0, t1, Rp) in enumerate(plats):
        d = q - c; t = d @ u; r = np.linalg.norm(d - np.outer(t, u), axis=1)
        m |= (r < Rp + extra) & (t > b0 - 0.5) & (t < min(t1, plat_top[i_] + 0.3))
    return m
def sdf(M):
    o = ndimage.distance_transform_edt(~M).astype(np.float32)
    o -= ndimage.distance_transform_edt(M).astype(np.float32)
    return o * h

if MODE == 'analyze':
    t0_ = time.time()
    wax0 = trimesh.load(a.wax)
    assert wax0.is_watertight, 'wax-up must be watertight'

    # ---------------- 1. orientation: occlusal = +z, palate centre on +y side --------------
    def hole_axes(m, zs):
        pts = []
        for z in zs:
            s = m.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
            if s is None: continue
            for e in s.discrete:
                c = e[:, :2].mean(0); r = np.linalg.norm(e[:, :2] - c, axis=1)
                if 0.9 < r.mean() < 1.5 and r.std() < 0.1: pts.append([c[0], c[1], z])
        pts = np.array(pts)
        if len(pts) == 0: return []
        lab = -np.ones(len(pts), int); k = 0
        for i in range(len(pts)):
            if lab[i] < 0:
                lab[(np.linalg.norm(pts[:, :2] - pts[i, :2], axis=1) < 2.5) & (lab < 0)] = k; k += 1
        axes = []
        for j in range(k):
            P = pts[lab == j]
            if len(P) < 6: continue
            c = P.mean(0); u = np.linalg.svd(P - c)[2][0]; u *= np.sign(u[2]) or 1
            axes.append((c, u, P[:, 2].min(), P[:, 2].max()))
        return axes

    if a.frame:
        T = np.load(a.frame)
    else:
        V = wax0.vertices - wax0.centroid
        w, vec = np.linalg.eigh(np.cov(V.T))
        R = vec[:, [2, 1, 0]].T                       # largest->x, smallest->z
        if np.linalg.det(R) < 0: R[1] *= -1
        T = np.eye(4); T[:3, :3] = R; T[:3, 3] = -R @ wax0.centroid
        m = wax0.copy(); m.apply_transform(T)
        ax = hole_axes(m, np.arange(m.bounds[0, 2] + 0.3, m.bounds[1, 2] - 0.3, 0.3))
        if len(ax) >= 2:                              # align z to mean screw axis
            u = np.mean([x[1] for x in ax], 0); u /= np.linalg.norm(u)
            Rz = trimesh.geometry.align_vectors(u, [0, 0, 1]); T = Rz @ T
            m = wax0.copy(); m.apply_transform(T)
        # sign: the screw channel is a plain cylinder on the occlusal side and has the screw seat /
        # interface cone on the tissue side -> its radius varies near the tissue end
        from orient import tissue_is_bottom
        ax = hole_axes(m, np.arange(m.bounds[0, 2] + 0.3, m.bounds[1, 2] - 0.3, 0.25))
        fs_ = [(lambda z, c=c, u=u: c[:2] + u[:2] * (z - c[2]) / u[2]) for (c, u, _, _) in ax]
        ok, votes = tissue_is_bottom(m, fs_)
        log('orientation votes (tissue at bottom):', votes)
        if not ok:
            F = trimesh.transformations.rotation_matrix(np.pi, [1, 0, 0]); T = F @ T
            m = wax0.copy(); m.apply_transform(T)
        # arch opening: anterior teeth at -y
        xy = m.vertices[:, :2]; xm = np.abs(xy[:, 0] - xy[:, 0].mean()) < 3
        if xy[xm, 1].mean() > xy[:, 1].mean():
            F = trimesh.transformations.rotation_matrix(np.pi, [0, 0, 1]); T = F @ T
        # level the occlusal plane (fit to cusp tips per angular sector)
        for _ in range(2):
            m = wax0.copy(); m.apply_transform(T)
            c0 = m.vertices[:, :2].mean(0) + [0, 4]
            an = np.degrees(np.arctan2(m.vertices[:, 1] - c0[1], m.vertices[:, 0] - c0[0]))
            tp = np.array([m.vertices[sel][np.argmax(m.vertices[sel][:, 2])] for s_ in np.arange(-180, 180, 6) if (sel := np.abs(an - s_) < 3).sum() > 50])
            Aq = np.c_[tp[:, :2], np.ones(len(tp))]; q = np.linalg.lstsq(Aq, tp[:, 2], rcond=None)[0]
            r_ = tp[:, 2] - Aq @ q; k_ = r_ > np.percentile(r_, 30); q = np.linalg.lstsq(Aq[k_], tp[k_, 2], rcond=None)[0]
            nz = np.array([-q[0], -q[1], 1.0]); nz /= np.linalg.norm(nz)
            T = trimesh.geometry.align_vectors(nz, [0, 0, 1]) @ T
    if a.flip: T = trimesh.transformations.rotation_matrix(np.pi, [1, 0, 0]) @ T
    log('frame:\n', np.round(T, 4))
    wax = wax0.copy(); wax.apply_transform(T)
    def ring_axes(m):
        # implant platforms = flat annular faces (exact planes in the exocad library parts); axis = -normal.
        # Works for any implant tilt (straight, tilted, pterygoid).
        out = []
        for i in np.argsort(-m.facets_area)[:600]:
            if not (2.0 < m.facets_area[i] < 30): continue
            f = m.facets[i]; nrm = m.facets_normal[i]
            if nrm[2] > 0.2: continue                       # must face the tissue side
            v = m.vertices[np.unique(m.faces[f])]
            c = (m.triangles_center[f] * m.area_faces[f][:, None]).sum(0) / m.area_faces[f].sum()
            d = v - c; d -= np.outer(d @ nrm, nrm); r = np.linalg.norm(d, axis=1)
            if r.min() > 0.8 and 1.8 < r.max() < 3.2 and r.max() - r.min() > 0.3:
                if all(np.linalg.norm(c - o[0]) > 3 for o in out):
                    u = -nrm; out.append((c, u, c[2], c[2]))
        return out
    axes = ring_axes(wax)
    if len(axes) < 2: axes = hole_axes(wax, np.arange(wax.bounds[0, 2] + 0.3, wax.bounds[1, 2] - 0.3, 0.25))
    log('implants found:', len(axes), ' tilts (deg):', [int(round(np.degrees(np.arccos(min(1, x[1][2]))))) for x in axes])
    # ---- implant platforms: walk up each channel axis from below; the platform is the part where the wax
    #      section around the axis is a small ring (radius ~2.5); it ends where it merges into the body
    plats = []; plat_racc = []; plat_top = []
    for (c, u, z0, z1) in axes:
        tmin = (wax.bounds[0, 2] - c[2]) / u[2] - 0.5
        rings = []; top = None; bot = None
        for t in np.arange(tmin, tmin + 12, 0.2):
            o = c + u * t
            sct = wax.section(plane_origin=o, plane_normal=u)
            if sct is None:
                if bot is not None: break
                continue
            rmax = None
            for e in sct.discrete:
                d = np.linalg.norm(e - o, axis=1)
                if np.linalg.norm(e.mean(0) - o) < 1.0 and d.max() < 4.0 and d.min() > 1.6:
                    rmax = max(rmax or 0, d.max())
            if rmax is None:
                if bot is not None: top = t; break
                continue
            if bot is None: bot = t
            rings.append(rmax)
        if bot is None or top is None or len(rings) < 3:
            log('  channel at', np.round(c, 1), ': no platform found'); continue
        Rp = float(np.median(rings))
        # internal connection: inner cavity radius differs from the plain access channel up to the screw seat
        prof = []
        for t in np.arange(bot, bot + 7.0, 0.1):
            o = c + u * t; sct = wax.section(plane_origin=o, plane_normal=u)
            if sct is None: continue
            rin = [np.linalg.norm(e - o, axis=1).max() for e in sct.discrete
                   if np.linalg.norm(e.mean(0) - o) < 1.0 and np.linalg.norm(e - o, axis=1).max() < 2.3]
            if rin: prof.append((t, max(rin)))
        prof = np.array(prof); racc = np.median(prof[prof[:, 0] > bot + 4.0, 1]) if (prof[:, 0] > bot + 4.0).any() else 1.25
        # connection top = where the cavity first settles to the plain access channel for >= 1.5 mm
        okr = np.abs(prof[:, 1] - racc) <= 0.08; cend = None
        for j_ in range(len(prof)):
            if okr[j_]:
                win = (prof[:, 0] >= prof[j_, 0]) & (prof[:, 0] <= prof[j_, 0] + 1.5)
                if okr[win].all() and prof[win, 0].max() >= prof[j_, 0] + 1.3: cend = prof[j_, 0]; break
        dev = prof[~okr, 0]
        ctop = (cend if cend is not None else (dev.max() if len(dev) else top)) + 0.5
        ctop = max(ctop, top)
        log('    internal connection up to %.2f mm from platform base (protected to +0.5)' % (ctop - 0.5 - bot))
        plats.append((c, u, bot, ctop, Rp)); plat_racc.append(float(racc)); plat_top.append(float(top))
        log('  platform at', np.round(c[:2], 1), 'radius %.2f height %.2f' % (Rp, top - bot))
    if len(plats) < len(axes): log('WARNING: not every channel has a detected platform')

    # ---- full voxel grid: only the 2D maps are computed on it (cheap); 3D work happens per tile
    h = a.h; pad = 3.0
    lo = wax.bounds[0] - pad; hi = wax.bounds[1] + pad
    lo[2] = wax.bounds[0][2] - 1.5
    hi[2] = wax.bounds[1][2] - a.cap + a.mlab + 1.0
    n = np.ceil((hi - lo) / h).astype(int)
    tmp = os.path.join(a.out, '_w.stl'); wax.export(tmp)
    raw = os.path.join(a.out, '_in.raw')
    subprocess.run([VOX, tmp, *map(str, lo), str(h), *map(str, n), raw], check=True)
    I = np.fromfile(raw, np.uint8).reshape(n).astype(bool); os.remove(raw)
    log('grid', n, 'inside voxels', I.sum(), 'vol', round(I.sum() * h**3, 1), 'mesh vol', round(wax.volume, 1))
    gx = lo[0] + (np.arange(n[0]) + .5) * h; gy = lo[1] + (np.arange(n[1]) + .5) * h; gz = lo[2] + (np.arange(n[2]) + .5) * h
    fp = I.any(2)
    # palate centre: centroid of arch footprint pushed toward the open side of the U
    cxy = np.array([gx[np.argwhere(fp)[:, 0]].mean(), gy[np.argwhere(fp)[:, 1]].mean() + 4])
    ang = np.degrees(np.arctan2(wax.vertices[:, 1] - cxy[1], wax.vertices[:, 0] - cxy[0]))
    tops = []
    for s_ in np.arange(-180, 180, 6):
        sel = np.abs(ang - s_) < 3
        if sel.sum() > 50:
            v = wax.vertices[sel]; tops.append(v[np.argmax(v[:, 2])])
    tops = np.array(tops)
    A = np.c_[tops[:, :2], np.ones(len(tops))]
    pl = np.linalg.lstsq(A, tops[:, 2], rcond=None)[0]
    res = tops[:, 2] - A @ pl; keep = res > np.percentile(res, 30)
    pl = np.linalg.lstsq(A[keep], tops[keep, 2], rcond=None)[0]
    log('occlusal plane z = %.3f x + %.3f y + %.2f' % tuple(pl))
    capz = lambda x, y: pl[0] * x + pl[1] * y + pl[2] - a.cap
    # tissue height map (lowest wax z per column), extrapolated outward by nearest column
    has = I.any(2); kmin = np.where(has, I.argmax(2), 0)
    _, (ii, jj) = ndimage.distance_transform_edt(~has, return_indices=True)
    tz = gz[kmin[ii, jj]].astype(np.float32)
    footD = ndimage.binary_dilation(fp, iterations=2)
    # buccal margin lower: in the lowest MZ mm above the tissue the bar stays lingual of the ridge crest
    fps = fp
    b2 = np.argwhere(fps & ~ndimage.binary_erosion(fps)); p2 = np.c_[gx[b2[:, 0]], gy[b2[:, 1]]]
    sd2 = ndimage.gaussian_filter((ndimage.distance_transform_edt(~fps) - ndimage.distance_transform_edt(fps)) * h, 1.0 / h)
    g2 = np.stack(np.gradient(sd2), -1)[tuple(b2.T)]; g2 /= np.linalg.norm(g2, axis=1, keepdims=True) + 1e-9
    rd = p2 - cxy; rd /= np.linalg.norm(rd, axis=1, keepdims=True) + 1e-9
    vest2 = (g2 * rd).sum(1) >= 0
    M2 = np.ones(fp.shape, bool); M2[tuple(b2[vest2].T)] = False; Dv2 = ndimage.distance_transform_edt(M2) * h
    M2 = np.ones(fp.shape, bool); M2[tuple(b2[~vest2].T)] = False; Dg2 = ndimage.distance_transform_edt(M2) * h
    ang2 = np.degrees(np.arctan2(gy[None, :] - cxy[1], gx[:, None] - cxy[0]))
    bins = np.arange(-180, 181, 2.0); dcs = np.full(len(bins), np.nan)
    for i_, b_ in enumerate(bins):
        sel = fps & (np.abs(ang2 - b_) < 1.5)
        if sel.sum() < 20: continue
        tzs = tz[sel]; dcs[i_] = Dv2[sel][tzs <= tzs.min() + 0.25].max() + a.crest_off
    ok_ = ~np.isnan(dcs); dcs = np.interp(bins, bins[ok_], dcs[ok_])
    dcs = np.convolve(np.pad(dcs, 3, mode='edge'), np.ones(7) / 7, 'valid')
    tzone = gz[None, None, :] <= tz[:, :, None] + a.mz
    # tissue-contact surface (columns whose lowest wax surface is flatter than ~45 deg): margin measured from ITS buccal edge
    tzs_ = ndimage.gaussian_filter(tz, 1.0)
    gtx, gty = np.gradient(tzs_, h)
    fts = fp & (np.hypot(gtx, gty) < 1.0)
    fts = ndimage.binary_opening(fts, iterations=2)
    fts = ndimage.binary_closing(np.pad(fts, 12), iterations=12)[12:-12, 12:-12] & fp   # bridge steep spots along the ridge
    lab2, nl2 = ndimage.label(fts)
    if nl2 > 1:
        sz2 = ndimage.sum(fts, lab2, range(1, nl2 + 1)); fts = np.isin(lab2, 1 + np.where(sz2 >= 0.05 * sz2.max())[0])
    fts = ndimage.binary_fill_holes(fts); del lab2
    np.save(os.path.join(a.out, 'fts.npy'), np.stack([fts, fp]))
    b3 = np.argwhere(fts & ~ndimage.binary_erosion(fts)); p3 = np.c_[gx[b3[:, 0]], gy[b3[:, 1]]]
    sd3 = ndimage.gaussian_filter((ndimage.distance_transform_edt(~fts) - ndimage.distance_transform_edt(fts)) * h, 1.0 / h)
    g3 = np.stack(np.gradient(sd3), -1)[tuple(b3.T)]; g3 /= np.linalg.norm(g3, axis=1, keepdims=True) + 1e-9
    rd3 = p3 - cxy; rd3 /= np.linalg.norm(rd3, axis=1, keepdims=True) + 1e-9
    vest3 = (g3 * rd3).sum(1) >= 0
    M3 = np.ones(fp.shape, bool); M3[tuple(b3[vest3].T)] = False; Dv3 = ndimage.distance_transform_edt(M3) * h
    M3 = np.ones(fp.shape, bool); M3[tuple(b3[~vest3].T)] = False; Dg3 = ndimage.distance_transform_edt(M3) * h
    Dv3 = np.where(fts, Dv3, -Dv3)
    inset3 = np.clip(np.minimum(a.base_buc, Dv3 + Dg3 - a.minw), 0, None)
    inset3 = ndimage.gaussian_filter(inset3, 1.5 / h)
    for (c, u, b0, t1, Rp) in plats:   # platforms themselves stay titanium
        pc = c + u * t1; inset3[((gx[:, None] - pc[0]) ** 2 + (gy[None, :] - pc[1]) ** 2) < (Rp - 0.2) ** 2] = -9
    log('buccal margin inset from tissue-surface edge: median %.2f mm' % np.median(inset3[fts & (inset3 > -1)]))
    # continuous titanium foot along the band: the bar always reaches the tissue (no zirconia ring around the bar)
    Foot = fts & (Dv3 >= np.maximum(inset3, 0)) & (Dg2 >= a.base_ling)
    # the bar ends at the terminal implants: no titanium base distal of them
    aa_ = lambda x, y: np.degrees(np.arctan2(x - cxy[0], -(y - cxy[1])))
    pa_ = []
    for (c, u, b0, t1, Rp) in plats:
        pa_.append(aa_(c[0], c[1]))
    AAg = aa_(gx[:, None], gy[None, :])
    endcap = (AAg >= min(pa_)) & (AAg <= max(pa_))
    for (c, u, b0, t1, Rp) in plats:
        endcap |= ((gx[:, None] - c[0]) ** 2 + (gy[None, :] - c[1]) ** 2) < (Rp + 1.2) ** 2
    Foot &= endcap
    # smooth gingiva height for the margin details: knobs of the platforms removed (filled from around),
    # sub-voxel smooth so the shoulder is a clean line and not voxel steps
    knob = np.zeros(fp.shape, bool)
    for i_, (c, u, b0, t1, Rp) in enumerate(plats):
        pc = c + u * plat_top[i_]
        knob |= ((gx[:, None] - pc[0]) ** 2 + (gy[None, :] - pc[1]) ** 2) < (Rp + 0.8) ** 2
    good = fp & ~knob
    wts = ndimage.gaussian_filter(good.astype(np.float32), 0.6 / h)
    tzf = ndimage.gaussian_filter(np.where(good, tz, 0).astype(np.float32), 0.6 / h) / np.maximum(wts, 1e-3)
    for _ in range(4):   # fill the knob holes from their surroundings
        wts2 = ndimage.gaussian_filter(good.astype(np.float32), 1.5 / h)
        fill = ndimage.gaussian_filter(np.where(good, tzf, 0).astype(np.float32), 1.5 / h) / np.maximum(wts2, 1e-3)
        tzf = np.where(good, tzf, fill)
    tz_ref = np.where(knob, tzf, np.where(fp, 0.5 * tzf + 0.5 * ndimage.gaussian_filter(tz, 0.25 / h), tz)).astype(np.float32)
    tz_ref = ndimage.gaussian_filter(tz_ref, 0.3 / h)
    exact_planes = []
    for i_p, (c, u, b0, t1, Rp) in enumerate(plats):
        if u[2] >= np.cos(np.radians(20)): continue
        hz = np.array([u[0], u[1], 0.0]); hz /= np.linalg.norm(hz)
        V = wax.vertices; side = np.sign(c[0])
        # wall perpendicular to the arch (not to the implant tilt), so it cuts the last tooth straight across
        dd_ = np.linalg.norm(V[:, :2] - c[:2], axis=1); q_ = V[(dd_ > 4) & (dd_ < 16) & (np.sign(V[:, 0]) == side), :2]
        q_ = q_ - q_.mean(0); tv = np.linalg.eigh(q_.T @ q_)[1][:, 1]
        if tv @ hz[:2] < 0: tv = -tv
        hz = np.array([tv[0], tv[1], 0.0])
        sel = (V[:, 0] * side > abs(c[0]) * 0.3) & (np.abs((V[:, :2] - c[:2]) @ np.array([-hz[1], hz[0]])) < 7)
        sv = (V[sel, :2] - c[:2]) @ hz[:2]; zv = V[sel, 2]
        bins = np.arange(-3, 16, 0.5); zmx = np.array([zv[(sv >= b_) & (sv < b_ + 0.5)].max() if ((sv >= b_) & (sv < b_ + 0.5)).any() else -99 for b_ in bins])
        crown = zmx.max() - 1.5
        s_d7 = bins[np.argmax(zmx >= crown)]                      # distal surface of the last tooth
        pr = prot_profile(i_p); tlo, tend = pr[0, 1], pr[3, 1]
        s_cone = max(((c + u * tt)[:2] - c[:2]) @ hz[:2] + np.interp(tt, pr[:, 1], pr[:, 0]) * np.sqrt(max(0, 1 - (u @ hz) ** 2) + 0) for tt in np.linspace(tlo, tend, 30)) + 0.2
        # the upper wall of the access channel must not be cut by the wall (it would leave a thin zirconia tip)
        vup = np.array([0, 0, 1.0]) - u * u[2]; vup /= np.linalg.norm(vup)
        # the access channel runs up through the arm and opens as a slot; the wall must not cut the thin roof of
        # that slot (it would leave thin zirconia or titanium slivers) -> place it beyond where the channel leaves the wax
        s_tip = -99; seen = False
        ut = u[:2] @ hz[:2]
        for s_ in np.arange(2.0, 16.0, 0.25):
            sec_ = wax.section(plane_origin=c + hz * s_, plane_normal=hz)
            if sec_ is None: continue
            pa_ = c + u * (s_ / ut)
            near_ = [L for L in sec_.discrete if np.linalg.norm(L.mean(0) - pa_) < 2.5 or (np.linalg.norm(L - pa_, axis=1).min() < plat_racc[i_p] + 0.3)]
            if near_: seen = True; s_tip = s_
            elif seen: break
        s_tip += 0.25
        s_pl = max(s_d7 + a.ptery_cut, s_cone)
        log('    channel upper wall ends at %.1f' % s_tip)
        log('  tilted implant %d: separation plane %.1f mm from the platform (distal of last tooth at %.1f, cone needs %.1f)' % (i_p, s_pl, s_d7, s_cone))
        exact_planes.append((c.copy(), hz.copy(), float(s_pl), float(side), i_p))
    # ---- tile plan: slabs along x, each cropped in y to the wax inside the slab (+margin)
    xs = np.linspace(wax.bounds[0, 0], wax.bounds[1, 0], a.tiles + 1)
    cuts = [0] + [int(round((x_ - lo[0]) / h)) for x_ in xs[1:-1]] + [int(n[0])]
    M_ = int(round(a.margin / h)); tiles = []
    V_ = wax.vertices
    for k_ in range(a.tiles):
        c0, c1 = cuts[k_], cuts[k_ + 1]
        i0, i1 = max(0, c0 - M_), min(int(n[0]), c1 + M_)
        x0, x1 = lo[0] + i0 * h, lo[0] + i1 * h
        sel_ = (V_[:, 0] > x0) & (V_[:, 0] < x1)
        y0, y1 = V_[sel_, 1].min() - pad, V_[sel_, 1].max() + pad
        j0, j1 = max(0, int(np.floor((y0 - lo[1]) / h))), min(int(n[1]), int(np.ceil((y1 - lo[1]) / h)))
        tiles.append(dict(i0=i0, i1=i1, j0=j0, j1=j1, c0=c0, c1=c1))
        log('tile %d: core x %d..%d  grid %d x %d x %d (%.0f%% of full)' % (k_, c0, c1, i1 - i0, j1 - j0, n[2], 100 * (i1 - i0) * (j1 - j0) / n[0] / n[1]))
    keep = dict(T=T, axes=axes, plats=plats, plat_racc=plat_racc, plat_top=plat_top, lo=lo, hi=hi, n=n, h=h,
                cxy=cxy, pl=pl, tz=tz, fp=fp, footD=footD, Dg2=Dg2, Dv3=Dv3, inset3=inset3, Foot=Foot, endcap=endcap,
                tz_ref=tz_ref, exact_planes=exact_planes, tiles=tiles, Ipack=np.packbits(I), wax=tmp,
                args={k_: v_ for k_, v_ in vars(a).items() if k_ not in ('mode', 'out', 'wax')})
    pickle.dump(keep, open(CTX, 'wb'))
    np.save(os.path.join(a.out, 'fts.npy'), np.stack([fts, fp]))
    log('analyze done in %.0f s' % (time.time() - t0_)); mem()
    sys.exit(0)

if MODE == 'tile':
    t0_ = time.time()
    for k_ in ('axes', 'plats', 'plat_racc', 'plat_top', 'h', 'cxy', 'pl', 'exact_planes'): globals()[k_] = ctx[k_]
    T = ctx['T']; LO = ctx['lo']; N = ctx['n']; tl = ctx['tiles'][a.k]; NT = len(ctx['tiles'])
    wax = trimesh.load(os.path.join(a.out, '_w.stl'))
    i0, i1, j0, j1 = tl['i0'], tl['i1'], tl['j0'], tl['j1']
    S2 = (slice(i0, i1), slice(j0, j1))
    lo = LO + np.array([i0 * h, j0 * h, 0.0]); n = np.array([i1 - i0, j1 - j0, N[2]])
    hi = lo + n * h
    I = np.unpackbits(ctx['Ipack'])[:N.prod()].reshape(N)[S2].astype(bool).copy()
    tz = ctx['tz'][S2]; fp = ctx['fp'][S2]; footD = ctx['footD'][S2]; Dg2 = ctx['Dg2'][S2]; Dv3 = ctx['Dv3'][S2]
    inset3 = ctx['inset3'][S2]; Foot = ctx['Foot'][S2]; endcap = ctx['endcap'][S2]; tz_ref = ctx['tz_ref'][S2]
    del ctx; gc.collect()
    gx = lo[0] + (np.arange(n[0]) + .5) * h; gy = lo[1] + (np.arange(n[1]) + .5) * h; gz = lo[2] + (np.arange(n[2]) + .5) * h
    log('tile %d/%d grid %s' % (a.k, NT, n)); mem('start')
    capz = lambda x, y: pl[0] * x + pl[1] * y + pl[2] - a.cap
    ftree = cKDTree(wax.triangles_center)
    # ---------------- 3. classify wax surface: labial / palatal / occlusal / tissue ----------------
    # distances are measured from a "closed" wax (embrasures filled, r=CLOSE mm) so the bar is not cut at interproximal grooves
    CLOSE = 1.5
    # treat screw access channels (incl. their flared openings) as solid for all distance rules
    CHW = np.zeros(n, bool)
    P3w = np.stack(np.meshgrid(gx, gy, indexing='ij'), -1)
    for (c, u, z0, z1) in axes:
        for k, zz in enumerate(gz):
            CHW[:, :, k] |= axd(P3w, zz, c, u) < 2.6
    CHW &= ndimage.binary_dilation(I, iterations=8)
    CHc = np.zeros(n, bool)   # screw channel core (channel + thin wall), kept solid when tapering
    for (c, u, z0, z1) in axes:
        if u[2] < np.cos(np.radians(20)): continue      # strongly tilted (e.g. pterygoid): no titanium tube along the channel
        for k, zz in enumerate(gz):
            CHc[:, :, k] |= axd(P3w, zz, c, u) < 1.55
    CHc &= CHW
    dil = ndimage.distance_transform_edt(~(I | CHW)) * h <= CLOSE
    Ic = ~(ndimage.distance_transform_edt(dil) * h <= CLOSE) & dil
    Ic |= I | CHW
    del dil
    B = Ic & ~ndimage.binary_erosion(Ic)
    bi = np.argwhere(B); bp = lo + (bi + .5) * h
    G = np.stack(np.gradient(ndimage.gaussian_filter(Ic.astype(np.float32), 2.0)), -1)[tuple(bi.T)]
    nrm = -G / (np.linalg.norm(G, axis=1, keepdims=True) + 1e-9)
    radial = bp[:, :2] - cxy; radial /= np.linalg.norm(radial, axis=1, keepdims=True) + 1e-9
    hdot = (nrm[:, :2] * radial).sum(1)
    tissue = (nrm[:, 2] < -0.35) | in_plat(bp)
    labial = (~tissue) & (hdot > 0.35)
    palatal = (~tissue) & (hdot < -0.35)
    other = (~tissue) & ~labial & ~palatal
    log('surface voxels: tissue %d labial %d palatal %d occl/other %d' % (tissue.sum(), labial.sum(), palatal.sum(), other.sum()))

    def edt_from(idx):
        M = np.ones(n, bool); M[tuple(idx.T)] = False
        return ndimage.distance_transform_edt(M).astype(np.float32) * h
    Dl = edt_from(bi[labial]); Do = edt_from(bi[other]); Dp = edt_from(bi[palatal])
    Above = gz[None, None, :] >= tz[:, :, None]
    Dp[~Ic & Above] *= -1                            # signed: negative outside the wax (above tissue only)
    # exterior band where the bar may bulge out of the wax (palatal), above tissue level
    band = ndimage.binary_dilation(Ic, iterations=int(round((a.ppal + 0.3) / h))) & ~I & Above
    # exclude screw-channel holes everywhere from bulge/shell regions
    CH = np.zeros(n, bool)
    P3 = np.stack(np.meshgrid(gx, gy, indexing='ij'), -1)
    for (c, u, z0, z1) in axes:
        for k, zz in enumerate(gz):
            CH[:, :, k] |= axd(P3, zz, c, u) < 1.3
    band &= ~CH
    X = gx[:, None, None].astype(np.float32); Y = gy[None, :, None].astype(np.float32); Zg = gz[None, None, :].astype(np.float32)
    foot = footD[:, :, None]
    E0 = (Dl >= a.mlab); del Dl
    E0 &= (Do >= a.mocc); del Do
    # palatal: keep >= PIN mm inside the palatal surface, except in the lowest BOT mm above tissue where the bar may protrude by PPAL
    lowzone = gz[None, None, :] <= tz[:, :, None] + a.bot
    E0 &= np.where(lowzone, Dp >= -a.ppal, Dp >= a.pin); del Dp, lowzone
    # around the screw channels the bar may rise above the cap plane (channel cylinder as high as the bar, not recessed)
    craise = np.zeros(fp.shape, np.float32)
    capH = []
    for (c, u, b0, t1, Rp) in plats:   # height of the cap plane above each platform base, along the implant axis
        pb = c + u * b0; capH.append((float(capz(pb[0], pb[1])) - pb[2]) / u[2])
    capH = np.array(capH); href = np.median(capH)
    for i_, (c, u, b0, t1, Rp) in enumerate(plats):
        rz = min(a.chan_raise, max(0.0, href - capH[i_]))
        if rz <= 0: continue
        zc = float(capz(c[0], c[1])); pc = c[:2] + u[:2] * (zc - c[2]) / u[2]
        dd = np.sqrt((gx[:, None] - pc[0]) ** 2 + (gy[None, :] - pc[1]) ** 2)
        craise = np.maximum(craise, rz * np.clip((4.0 - dd) / 1.5, 0, 1))
    log('cap raise at channels:', np.round(np.clip(href - capH, 0, a.chan_raise), 2))
    E0 &= (Zg <= capz(X, Y) + craise[:, :, None]) & foot
    # only keep the region inside the wax OR below it (the below part just guarantees exact tissue copy)
    below = np.cumsum(I[:, :, ::-1], axis=2)[:, :, ::-1] > 0      # there is wax above this voxel
    E0 &= (Ic | below | band)
    del X, Y, Zg
    # min zirconia vs the REAL wax surface (embrasures included); tissue side, platforms and screw-channel walls excluded
    BI = I & ~ndimage.binary_erosion(I); bj = np.argwhere(BI); bq = lo + (bj + .5) * h
    _, fj = ftree.query(bq); nj = wax.face_normals[fj]
    tis_j = (nj[:, 2] < -0.35) | in_plat(bq)
    for (c, u, z0, z1) in axes:
        d = bq - c; tis_j |= np.linalg.norm(d - np.outer(d @ u, u), axis=1) < 2.6
    rq = bq[:, :2] - cxy; rq /= np.linalg.norm(rq, axis=1, keepdims=True) + 1e-9
    ling_j = (nj[:, :2] * rq).sum(1) < -0.35
    buc_j = (nj[:, :2] * rq).sum(1) > 0.35
    flank_j = buc_j & (nj[:, 2] > -0.85) & ~in_plat(bq)
    for (c, u, z0, z1) in axes:
        d = bq - c; flank_j &= np.linalg.norm(d - np.outer(d @ u, u), axis=1) >= 2.6
    Dbuc = edt_from(bj[flank_j])
    Dreal = edt_from(bj[~tis_j & ~ling_j]); Dling = edt_from(bj[~tis_j & ling_j]); del BI, bj, bq
    E0 &= (Dbuc >= a.zmin_buc + 0.2) | (gz[None, None, :] <= tz[:, :, None] + 0.3); del Dbuc   # zr comes down the buccal flank
    mz_ = gz[None, None, :] <= tz[:, :, None] + 1.0
    Dsurf8 = np.minimum(np.minimum(Dreal, Dling) * 10, 255).astype(np.uint8)   # distance to the visible wax surface (0.1 mm units)
    E0 &= (Dreal >= a.zmin + 0.2) | mz_; del Dreal          # margin zone: zr tapers to the edge
    E0 &= (Dling >= a.zmin_ling + 0.2) | mz_; del Dling, mz_
    tzone = gz[None, None, :] <= tz[:, :, None] + a.mz
    E0 &= ~tzone | (Dv3 >= inset3)[:, :, None]
    E0 &= ~(gz[None, None, :] <= tz[:, :, None] + 2.5) | (Dg2 >= 0.8)[:, :, None]   # lingual: zirconia comes down thin to the tissue
    E0 &= endcap[:, :, None]
    # the bar body always envelops each connection cone with ~1 mm of titanium (no cone standing out of the bar)
    for i_p, (c, u, b0, t1, Rp) in enumerate(plats):
        pr = prot_profile(i_p); tend = pr[3, 1]
        R_ = pr[1, 0] + 1.2
        pts_ = np.array([c + u * tt for tt in (pr[0, 1], tend + 1.0)])
        lo_i = np.clip(np.floor((pts_.min(0) - R_ - lo) / h).astype(int), 0, n - 1)
        hi_i = np.clip(np.ceil((pts_.max(0) + R_ - lo) / h).astype(int) + 1, 0, n)
        sx, sy, sz_ = [lo[k] + (np.arange(lo_i[k], hi_i[k]) + .5) * h for k in range(3)]
        Xs, Ys, Zs = np.meshgrid(sx, sy, sz_, indexing='ij')
        d_ = np.stack([Xs - c[0], Ys - c[1], Zs - c[2]], -1); tt_ = d_ @ u
        rr_ = np.linalg.norm(d_ - tt_[..., None] * u, axis=-1)
        env = (rr_ < np.interp(tt_, pr[1:4, 1], pr[1:4, 0]) + 1.0) & (tt_ < tend + 1.0)
        sl_ = (slice(lo_i[0], hi_i[0]), slice(lo_i[1], hi_i[1]), slice(lo_i[2], hi_i[2]))
        env &= (Dsurf8[sl_] >= int(round((a.zmin_ling + 0.1) * 10)))   # the titanium envelope never comes to the visible surface
        E0[sl_] |= env & (Ic[sl_] | below[sl_])

    dzv = gz[None, None, :] - tz[:, :, None]
    E0 |= Foot[:, :, None] & (dzv <= a.base_h) & (Ic | below)
    del Ic, dzv
    lab_, nl = ndimage.label(E0); sizes = ndimage.sum(E0, lab_, range(1, nl + 1))
    edge_ = set(np.unique(lab_[0])) | set(np.unique(lab_[-1])); edge_.discard(0)
    keep_ = {int(np.argmax(sizes) + 1)} | ({int(x) for x in edge_} if NT > 1 else set())
    E0 = np.isin(lab_, list(keep_)); del lab_
    log('envelope components', nl, 'kept', len(keep_))
    F = ndimage.gaussian_filter(sdf(E0), a.smooth / h)
    del E0
    gm = np.sqrt(sum(g_**2 for g_ in np.gradient(F, h)))
    F2 = F / np.maximum(gm, 0.3); del F, gm                             # smoothed signed distance (sub-voxel smooth)                                   # re-distance after smoothing -> exact offsets
    # ---- path of insertion + taper: no undercuts, walls converge towards the top
    def shear(V, a_, b_, inverse=False, shape=None, nn=None):
        nn = n if nn is None else nn
        if not inverse:
            pad = np.ceil(np.abs([a_, b_]) * nn[2]).astype(int) + 1
            out_shape = (nn[0] + 2 * pad[0], nn[1] + 2 * pad[1], nn[2])
            mat = np.array([[1, 0, a_], [0, 1, b_], [0, 0, 1.]]); off = np.array([-pad[0], -pad[1], 0.])
            return ndimage.affine_transform(V.astype(np.uint8), mat, offset=off, output_shape=out_shape, order=0) > 0, pad
        mat = np.array([[1, 0, -a_], [0, 1, -b_], [0, 0, 1.]]); off = np.array([shape[0], shape[1], 0.])
        return ndimage.affine_transform(V.astype(np.uint8), mat, offset=off, output_shape=tuple(nn), order=0) > 0
    def carve_taper(M, Ii, a_, b_, hh, nn, Ch):
        Ms, pad = shear(M, a_, b_, nn=nn); Is, _ = shear(Ii | Ch, a_, b_, nn=nn); CHs, _ = shear(Ch, a_, b_, nn=nn); M0s = Ms.copy()
        K = Ms.shape[2]; kk_ = np.arange(K)[None, None, :]
        anyM_ = Ms.any(2); kb_ = np.where(anyM_, Ms.argmax(2), K)
        anyI_ = Is.any(2); ki_ = np.where(anyI_, Is.argmax(2), -10)
        valid_ = anyM_ & (kb_ <= ki_ + 3)                     # bar reaches the tissue in this column
        gapM_ = (kk_ >= kb_[:, :, None]) & ~Ms
        fg_ = np.where(gapM_.any(2), gapM_.argmax(2), K); del gapM_
        Ms = valid_[:, :, None] & (kk_ >= kb_[:, :, None]) & (kk_ < fg_[:, :, None])
        tn = np.tan(np.radians(a.taper)) * np.sqrt(1 + a_ ** 2 + b_ ** 2)   # per sheared layer
        run = np.full(Ms.shape[:2], np.inf, np.float32)
        for k in range(K):
            lay = Ms[:, :, k]
            if not lay.any():
                run = np.where(kb_ <= k, -1, run).astype(np.float32); continue
            D = ndimage.distance_transform_edt(ndimage.binary_fill_holes(lay | CHs[:, :, k])).astype(np.float32) * hh
            D = np.where(kb_ > k, np.inf, D)                    # below this column's own base: ignore
            run = np.minimum(run, D + k * hh * tn)
            Ms[:, :, k] = (lay | (CHs[:, :, k] & M0s[:, :, k])) & (run >= (k * hh - a.collar) * tn)
        return shear(Ms, a_, b_, inverse=True, shape=pad, nn=nn)
    Mb = F2 <= 0
    assert a.ins_max == 0, 'tiled engine: insertion axis search not supported (vertical axis only)'
    best = (0, 0.0, 0.0, 0.0, 0.0)
    log('insertion axis: tilt %.0f deg azimuth %.0f deg; taper %.1f deg/wall' % (best[1], best[2], a.taper))
    Mt = carve_taper(Mb, I, best[3], best[4], h, n, CHc)
    log('carve+taper: bar voxels %d -> %d' % (Mb.sum(), Mt.sum()))
    del CHc, CHW
    ins_dir = np.array([best[3], best[4], 1.0]); ins_dir /= np.linalg.norm(ins_dir)
    pass
    F = ndimage.gaussian_filter(sdf(Mt), 0.3 / h); del Mt, Mb
    gm = np.sqrt(sum(g_**2 for g_ in np.gradient(F, h)))
    F2 = F / np.maximum(gm, 0.3); del F, gm
    # smooth union with the protected cones (body and cone become one piece, connection fully enclosed)
    KB = 0.6
    for i_p, (c, u, b0, t1, Rp) in enumerate(plats):
        pr = prot_profile(i_p); tlo, ptop, tend = pr[0, 1], pr[2, 1], pr[3, 1]
        R_ = pr[1, 0] + KB + 1.0
        pts_ = np.array([c + u * tt for tt in (tlo, tend)])
        lo_i = np.clip(np.floor((pts_.min(0) - R_ - lo) / h).astype(int), 0, n - 1)
        hi_i = np.clip(np.ceil((pts_.max(0) + R_ - lo) / h).astype(int) + 1, 0, n)
        sx, sy, sz_ = [lo[k] + (np.arange(lo_i[k], hi_i[k]) + .5) * h for k in range(3)]
        Xs, Ys, Zs = np.meshgrid(sx, sy, sz_, indexing='ij')
        d_ = np.stack([Xs - c[0], Ys - c[1], Zs - c[2]], -1); tt_ = d_ @ u
        rr_ = np.linalg.norm(d_ - tt_[..., None] * u, axis=-1)
        rprof = np.interp(tt_, pr[1:4, 1], pr[1:4, 0])
        cosf = np.where(tt_ > ptop, np.cos(np.arctan(a.cone_slope)), 1.0)
        Fc = np.maximum.reduce([(rr_ - rprof) * cosf, tlo - tt_, tt_ - tend]).astype(np.float32)
        sl_ = (slice(lo_i[0], hi_i[0]), slice(lo_i[1], hi_i[1]), slice(lo_i[2], hi_i[2]))
        Fb = F2[sl_]
        hh = np.clip(0.5 + 0.5 * (Fc - Fb) / KB, 0, 1)
        F2[sl_] = Fc * (1 - hh) + Fb * hh - KB * hh * (1 - hh)    # polynomial smooth-min
        del Xs, Ys, Zs, d_, tt_, rr_, rprof, cosf, Fc, Fb, hh
    # strongly tilted implants (e.g. pterygoid): the protected cone is tilted, so make the titanium around it a
    # vertical block (each column filled from the tissue up to its highest titanium voxel) -> no undercut for the zirconia
    for i_p, (c, u, b0, t1, Rp) in enumerate(plats):
        if u[2] >= np.cos(np.radians(20)): continue
        pr = prot_profile(i_p); tlo, tend = pr[0, 1], pr[3, 1]
        pts_ = np.array([c + u * tt for tt in (tlo, tend)]); R_ = pr[1, 0] + 2.5
        lo_i = np.clip(np.floor((pts_.min(0) - R_ - lo) / h).astype(int), 0, n - 1); lo_i[2] = 0
        hi_i = np.clip(np.ceil((pts_.max(0) + R_ - lo) / h).astype(int) + 1, 0, n); hi_i[2] = n[2]
        sl_ = (slice(lo_i[0], hi_i[0]), slice(lo_i[1], hi_i[1]), slice(lo_i[2], hi_i[2]))
        Ml = F2[sl_] <= 0; Il = I[sl_]
        sx, sy = [lo[k] + (np.arange(lo_i[k], hi_i[k]) + .5) * h for k in range(2)]
        # only columns over the cone footprint
        XX, YY = np.meshgrid(sx, sy, indexing='ij'); foot_ = np.zeros(XX.shape, bool)
        for tt in np.arange(tlo, tend + 0.01, 0.25):
            q = c + u * tt; rq = np.interp(tt, pr[1:4, 1], pr[1:4, 0]) + 1.0
            foot_ |= (XX - q[0]) ** 2 + (YY - q[1]) ** 2 < rq ** 2
        K = Ml.shape[2]; kk = np.arange(K)[None, None, :]
        has = Ml.any(2) & foot_
        ktop = np.where(has, K - 1 - np.argmax(Ml[:, :, ::-1], 2), -1)
        kI = np.where(Il.any(2), np.argmax(Il, 2), K)
        kbot = np.minimum(np.where(has, np.argmax(Ml, 2), K), kI)
        Mf = has[:, :, None] & (kk >= kbot[:, :, None]) & (kk <= ktop[:, :, None])
        add = Mf & ~Ml
        if add.any():
            Fl = ndimage.gaussian_filter(sdf(Ml | Mf), 0.3 / h)
            F2[sl_] = np.minimum(F2[sl_], np.where(Mf, np.minimum(Fl, 0), Fl))
        log('  tilted implant %d: vertical titanium block around the cone (+%d voxels)' % (i_p, add.sum()))
    dz3 = (gz[None, None, :] - tz_ref[:, :, None]).astype(np.float32)
    planes = []
    for (c, hz, s_pl, side, i_p) in exact_planes:
        assert not a.ptery_sleeve, 'tiled engine: ptery_sleeve not supported'
        lo_i = np.clip(np.floor((np.r_[c[:2] - 25, lo[2]] - lo) / h).astype(int), 0, n - 1)
        hi_i = np.clip(np.ceil((np.r_[c[:2] + 25, hi[2]] - lo) / h).astype(int) + 1, 0, n)
        if hi_i[0] <= lo_i[0] or hi_i[1] <= lo_i[1]: continue
        sl_ = (slice(lo_i[0], hi_i[0]), slice(lo_i[1], hi_i[1]), slice(None))
        sx, sy = [lo[k] + (np.arange(lo_i[k], hi_i[k]) + .5) * h for k in range(2)]
        dpl = ((sx[:, None] - c[0]) * hz[0] + (sy[None, :] - c[1]) * hz[1] - s_pl).astype(np.float32)
        same = (sx[:, None] * side > abs(c[0]) * 0.3) & np.ones_like(dpl, bool)
        dpl = np.where(same, dpl, 99.0)
        planes.append((sl_, dpl))
        CH[sl_] |= (dpl < a.zmin + 0.6)[:, :, None]
    lipf = (a.lip * np.clip(1 - (dz3 - 0.12) / (a.lip_h - 0.12), 0, 1)).astype(np.float32)   # fine titanium lip at the margin
    RM = []
    for sl_, dpl in planes:   # no shoulder on the separation wall at the pterygoid arms: plain, clean butt joint
        lipf[sl_] *= np.clip((dpl - 0.6) / 0.6, 0, 1)[:, :, None]
    # ---- mesh only this tile's core slab; surfaces stay open at internal slab borders (stitched in assemble)
    c0l, c1l = tl['c0'] - i0, tl['c1'] - i0
    first, last = a.k == 0, a.k == NT - 1
    def slab(field):   # this tile's core slab of a level-set field (float16, clipped far from the surface)
        return np.clip(field[c0l:c1l], -3.0, 3.0).astype(np.float16)
    out = {}
    mem('before meshes'); out['E'] = slab(F2 - lipf); lipf_keep = lipf
    ramp = np.clip((dz3 - a.lip_h) / 0.25, 0, 1); ramp = ramp * ramp * (3 - 2 * ramp)
    gfield = (lipf_keep + 0.01 + a.gap * ramp).astype(np.float32)
    del lipf_keep, ramp
    out['C'] = slab(F2 - gfield); del gfield
    Sh = (F2 <= a.zmin - 0.05) & (dz3 > a.shell_h) & ~CH   # bar offset by min zirconia (inside the wax it merges with the wax)
    for i_, (c, u, b0, t1, Rp) in enumerate(plats):   # never add zirconia on the emergence neck around a platform (below the shoulder)
        tcap = plat_top[i_] + 0.3
        for k, zz in enumerate(gz):
            d = np.concatenate([P3w - c[:2], np.full(P3w.shape[:2] + (1,), zz - c[2])], -1); t = d @ u
            r = np.sqrt(((d - t[..., None] * u) ** 2).sum(-1))
            Sh[:, :, k] &= ~((r < Rp + 3.0) & (t < tcap) & (t > b0 - 2.0))
    for (c, u, b0, t1, Rp) in plats:   # titanium arms of strongly tilted (pterygoid) implants stay bare titanium
        if u[2] >= np.cos(np.radians(20)): continue
        for k, zz in enumerate(gz):
            Sh[:, :, k] &= ~(axd(P3w, zz, c, u) < 4.5)
    Sh = ndimage.binary_opening(Sh, iterations=2)
    lb, nb = ndimage.label(Sh)
    if nb:
        sz = ndimage.sum(Sh, lb, range(1, nb + 1)); keep_ = 1 + np.where(sz * h**3 >= 0.5)[0]
        if NT > 1:   # sizes are only known globally -> small pieces are removed on the stitched mesh (assemble)
            keep_ = np.arange(1, nb + 1)
        Sh = np.isin(lb, keep_); del lb
    Fsh = ndimage.gaussian_filter(sdf(Sh), 0.45 / h)
    out['S'] = slab(Fsh)
    np.savez_compressed(os.path.join(a.out, 'tile_%d.npz' % a.k), j0=j0, j1=j1, **out)
    log('tile %d done in %.0f s' % (a.k, time.time() - t0_)); mem('end')
    sys.exit(0)

if MODE == 'assemble':
    import manifold3d as mf
    t0_ = time.time()
    for k_ in ('axes', 'plats', 'plat_racc', 'plat_top', 'h', 'exact_planes'): globals()[k_] = ctx[k_]
    T = ctx['T']; wax = trimesh.load(os.path.join(a.out, '_w.stl')); NT = len(ctx['tiles']); RM = []
    LO = ctx['lo']; N = ctx['n']; tiles = ctx['tiles']
    def mc_slab(f, gi, level=0.0):
        """marching cubes on a slab (index space), vertices recomputed exactly from their grid edges"""
        if (f <= level).sum() == 0: return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
        v, fc, _, _ = measure.marching_cubes(f, level, spacing=(1.0, 1.0, 1.0))
        v = v.astype(np.float64); vi = np.rint(v); fr = np.abs(v - vi) > 1e-3
        ax_ = np.argmax(np.abs(v - vi) * fr, 1); has_ = fr.any(1); ar = np.arange(len(v))
        p0 = vi.copy(); p0[ar, ax_] = np.where(has_, np.floor(v[ar, ax_]), vi[ar, ax_])
        p0 = p0.astype(np.int64); p1 = p0.copy(); p1[ar, ax_] += has_.astype(np.int64)
        f0 = f[tuple(p0.T)].astype(np.float64); f1 = f[tuple(p1.T)].astype(np.float64)
        tt = np.where(has_ & (f1 != f0), (level - f0) / np.where(f1 != f0, f1 - f0, 1.0), 0.0)
        v = p0.astype(np.float64); v[ar, ax_] += tt
        return LO + (v + gi + 0.5) * h, fc[:, ::-1]
    def full_y(d_, key):   # place a tile slab into the full y-range (outside its crop: far outside = +3)
        f = np.full((d_[key].shape[0], N[1], N[2]), 3.0, np.float32)
        f[:, int(d_['j0']):int(d_['j1'])] = d_[key]
        return f
    def stitch(key):
        V, F, off = [], [], 0
        for k_ in range(NT):
            f = full_y(np.load(os.path.join(a.out, 'tile_%d.npz' % k_)), key)
            if k_ < NT - 1:   # first layer of the next slab = shared boundary layer (same values for both slabs)
                f = np.concatenate([f, full_y(np.load(os.path.join(a.out, 'tile_%d.npz' % (k_ + 1))), key)[:1]], 0)
            px = (1 if k_ == 0 else 0, 1 if k_ == NT - 1 else 0)
            f = np.pad(f, (px, (1, 1), (1, 1)), constant_values=1.0)
            v_, f_ = mc_slab(f, np.array([tiles[k_]['c0'] - px[0], -1, -1], float))
            V.append(v_); F.append(f_ + off); off += len(v_); del f
        m = trimesh.Trimesh(np.concatenate(V), np.concatenate(F), process=False)
        m.merge_vertices(digits_vertex=6); m.update_faces(m.nondegenerate_faces()); m.update_faces(m.unique_faces()); m.remove_unreferenced_vertices()
        if len(m.faces) and m.volume < 0: m.invert()
        log('  stitched %s: %d faces, watertight %s' % (key, len(m.faces), m.is_watertight))
        if len(m.faces) and not m.is_watertight:
            # valori exact pe nivel (float16) / cusături între felii -> refacem dintr-o bucată, cu nivel ușor decalat
            f = np.concatenate([full_y(np.load(os.path.join(a.out, 'tile_%d.npz' % k_)), key) for k_ in range(NT)], 0)
            f = np.pad(np.nan_to_num(f.astype(np.float32), nan=3.0, posinf=3.0, neginf=-3.0), 1, constant_values=1.0)
            log('  field %s: nan %d' % (key, int(np.isnan(f).sum())))
            v_, f_, _, _ = measure.marching_cubes(f, 0.003, spacing=(1.0, 1.0, 1.0)); del f   # o singură trecere: vârfuri deja comune, fără „merge”
            v_ = LO + (v_.astype(np.float64) + np.array([tiles[0]['c0'] - 1, -1, -1], float) + 0.5) * h
            m2 = trimesh.Trimesh(v_, f_[:, ::-1], process=False)
            if len(m2.faces) and m2.volume < 0: m2.invert()
            log('  re-meshed %s in one piece: %d faces, watertight %s' % (key, len(m2.faces), m2.is_watertight))
            if m2.is_watertight or not m.is_watertight: m = m2
        return m
    Emesh = stitch('E'); Cmesh = stitch('C'); Smesh = stitch('S')
    if len(Smesh.faces):
        parts_ = Smesh.split(only_watertight=False)
        parts_ = [p_ for p_ in parts_ if abs(p_.volume) >= 0.5]
        Smesh = trimesh.util.concatenate(parts_) if parts_ else trimesh.Trimesh()
    if not (a.shell and len(Smesh.faces) and Smesh.volume > 50 * h**3): Smesh = None
    if Smesh is not None:
        trimesh.smoothing.filter_taubin(Smesh, iterations=30)
        log('zirconia added outside the wax: %.1f mm3' % Smesh.volume)
    def _mk(m): return mf.Manifold(mf.Mesh(vert_properties=np.asarray(m.vertices, np.float32), tri_verts=np.asarray(m.faces, np.uint32)))
    def tm(m):
        """Manifold din trimesh; o plasă „aproape închisă” (găuri mici, vârfuri dublate) se repară înainte, nu oprește separarea."""
        try:
            return _mk(m)
        except Exception as e_:                      # noqa: BLE001
            log('   mesh not manifold (%s) -> repair' % e_)
        try:                                         # manifold3d își unește singur vârfurile dublate / marginile apropiate
            M_ = mf.Manifold(mf.Mesh(vert_properties=np.asarray(m.vertices, np.float32), tri_verts=np.asarray(m.faces, np.uint32)).merge())
            if not M_.is_empty():
                log('   repaired by merge'); return M_
        except Exception as e_:                      # noqa: BLE001
            log('   merge failed (%s)' % e_)
        r = m.copy(); r.merge_vertices(); r.update_faces(r.nondegenerate_faces()); r.update_faces(r.unique_faces())
        r.remove_unreferenced_vertices(); trimesh.repair.fill_holes(r); trimesh.repair.fix_normals(r)
        try:
            return _mk(r)
        except Exception:                            # noqa: BLE001
            pass
        parts = [p_ for p_ in r.split(only_watertight=False) if len(p_.faces) > 20]
        out = None
        for p_ in sorted(parts, key=lambda x: -len(x.faces)):
            trimesh.repair.fill_holes(p_)
            try:
                M_ = _mk(p_)
            except Exception:                        # noqa: BLE001
                continue
            out = M_ if out is None else out + M_
        if out is None:
            raise RuntimeError('mesh could not be repaired into a closed solid')
        log('   repaired from %d watertight part(s)' % len(parts))
        return out
    def back(M):
        g = M.to_mesh(); return trimesh.Trimesh(g.vert_properties[:, :3], g.tri_verts, process=True)

    def rev_mesh(i, extra_r=0.0, extra_t=0.0):
        c, u = plats[i][0], plats[i][1]
        m = trimesh.creation.revolve(prot_profile(i, extra_r, extra_t), sections=192)
        if m.volume < 0: m.invert()
        Tm = trimesh.geometry.align_vectors([0, 0, 1], u); Tm[:3, 3] = c; m.apply_transform(Tm); return m
    W = tm(wax)
    for rm_ in RM: W = W - tm(rm_)
    Emf = tm(Emesh); Cmf = tm(Cmesh)

    def wall_box(c, hz, s_pl, side, extra=0.0):
        # box covering everything distal of the separation wall on this side (exact plane, normal = hz)
        L, Wd, H = 40.0, 30.0, 60.0
        bx = trimesh.creation.box(extents=[L, Wd, H])
        ex = np.array([hz[0], hz[1], 0.0]); ey = np.array([-hz[1], hz[0], 0.0]); ez = np.array([0, 0, 1.0])
        Tm = np.eye(4); Tm[:3, 0] = ex; Tm[:3, 1] = ey; Tm[:3, 2] = ez
        Tm[:3, 3] = np.array([c[0], c[1], 0.0]) + ex * (s_pl + extra - L / 2)
        bx.apply_transform(Tm); return tm(bx)
    Ti_extra = [W ^ wall_box(*ep) for ep in [e_[:4] for e_ in exact_planes]]
    Emf_full = Emf
    for t_ in Ti_extra: Emf_full = Emf_full + t_
    bar = back(W ^ Emf_full)
    if Smesh is not None:
        Smf = tm(Smesh)
        for i_a, (c, u, z0, z1) in enumerate(axes):   # keep every screw access channel open through the added zirconia
            cy = trimesh.creation.cylinder(radius=(plat_racc[i_a] if i_a < len(plat_racc) else 1.3), height=60, sections=96)
            Tm = trimesh.geometry.align_vectors([0, 0, 1], u); Tm[:3, 3] = c + u * 30; cy.apply_transform(Tm)
            Smf = Smf - tm(cy)
        Wz = W + Smf
    else:
        Wz = W
    Zcut = Cmf
    for ep in [e_[:4] for e_ in exact_planes]: Zcut = Zcut + wall_box(*ep, extra=a.gap)     # zirconia seat on the wall: exact plane, 0.1 mm gap
    zr = back(Wz - Zcut - (W ^ Emf_full))   # never overlap the titanium (fine lip at the margin)
    for nm, m in [('bar', bar), ('zr', zr)]:
        parts = m.split(only_watertight=False)
        if len(parts) > 1:                          # drop crumbs
            big = max(parts, key=lambda p: p.volume); crumbs = sum(p.volume for p in parts if p is not big)
            log(nm, 'removed', len(parts) - 1, 'small pieces, vol', round(crumbs, 2)); m = big
        if nm == 'bar': bar = m
        else: zr = m
    log('bar vol %.1f  zr vol %.1f  wax vol %.1f' % (bar.volume, zr.volume, wax.volume))
    Ti = np.linalg.inv(T)
    np.save(os.path.join(a.out, 'insertion_axis.npy'), np.array([0, 0, 1.0]))
    np.save(os.path.join(a.out, 'frame.npy'), T)
    np.save(os.path.join(a.out, 'plats.npy'), np.array([dict(c=np.asarray(c), u=np.asarray(u), t0=float(b0), t1=float(t1), Rp=float(Rp)) for (c, u, b0, t1, Rp) in plats], dtype=object), allow_pickle=True)
    for nm, m in [('bara_titan', bar), ('zr', zr)]:
        o = m.copy(); o.apply_transform(Ti); o.export(os.path.join(a.out, f'{nm}_auto.stl'))
        m.export(os.path.join(a.out, f'{nm}_auto_work.stl'))
    log('done')
    log('assemble done in %.0f s' % (time.time() - t0_)); mem()
