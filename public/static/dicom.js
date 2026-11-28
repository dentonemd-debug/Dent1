// Vizualizator CBCT / DICOM: axial, coronal, sagital + 3D (os sau MIP). Fără biblioteci externe.
(() => {
  const root = document.getElementById('dicom');
  if (!root) return;
  const urls = JSON.parse(root.dataset.files || '[]');
  const statusEl = root.querySelector('[data-status]');
  const status = (t, err) => { statusEl.textContent = t; statusEl.classList.toggle('overdue', !!err); };

  // ------------------------------------------------------------------ ZIP
  async function unzip(buf) {
    const dv = new DataView(buf);
    let eocd = -1;
    for (let i = buf.byteLength - 22; i >= Math.max(0, buf.byteLength - 70000); i--) {
      if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
    }
    if (eocd < 0) throw new Error('Arhivă ZIP invalidă');
    const count = dv.getUint16(eocd + 10, true);
    let p = dv.getUint32(eocd + 16, true);
    const out = [];
    for (let k = 0; k < count; k++) {
      if (dv.getUint32(p, true) !== 0x02014b50) break;
      const method = dv.getUint16(p + 10, true);
      const csize = dv.getUint32(p + 20, true);
      const nlen = dv.getUint16(p + 28, true), xlen = dv.getUint16(p + 30, true), clen = dv.getUint16(p + 32, true);
      const lho = dv.getUint32(p + 42, true);
      const name = new TextDecoder().decode(new Uint8Array(buf, p + 46, nlen));
      p += 46 + nlen + xlen + clen;
      if (name.endsWith('/')) continue;
      const dataStart = lho + 30 + dv.getUint16(lho + 26, true) + dv.getUint16(lho + 28, true);
      const raw = new Uint8Array(buf, dataStart, csize);
      if (method === 0) out.push({ name, data: raw.slice().buffer });
      else if (method === 8) {
        const ds = new Blob([raw]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
        out.push({ name, data: await new Response(ds).arrayBuffer() });
      }
    }
    return out;
  }

  // ------------------------------------------------------------------ DICOM
  const TS_IMPLICIT = '1.2.840.10008.1.2', TS_EXPLICIT = '1.2.840.10008.1.2.1';
  const LONG_VR = new Set(['OB', 'OD', 'OF', 'OL', 'OW', 'SQ', 'UC', 'UN', 'UR', 'UT', 'OV']);
  const WANT = {
    0x00020010: 'ts', 0x00280010: 'rows', 0x00280011: 'cols', 0x00280100: 'bits', 0x00280103: 'signed',
    0x00281052: 'intercept', 0x00281053: 'slope', 0x00280030: 'spacing', 0x00180050: 'thick',
    0x00180088: 'between', 0x00200032: 'pos', 0x00200037: 'orient', 0x00200013: 'inst', 0x00280008: 'frames',
    0x0020000e: 'series', 0x00280002: 'spp', 0x00281050: 'wc', 0x00281051: 'ww', 0x0008103e: 'desc',
  };

  function parseDicom(buf) {
    const dv = new DataView(buf);
    const u8 = new Uint8Array(buf);
    let p = 0;
    if (buf.byteLength > 132 && String.fromCharCode(...u8.subarray(128, 132)) === 'DICM') p = 132;
    const info = {};
    let explicit = true;
    const str = (o, l) => new TextDecoder('latin1').decode(u8.subarray(o, o + l)).replace(/[\0 ]+$/, '').trim();
    function readElement(isExplicit) {
      const group = dv.getUint16(p, true), elem = dv.getUint16(p + 2, true);
      const tag = ((group << 16) | elem) >>> 0;
      let vr = null, len;
      if (group === 0xfffe) { len = dv.getUint32(p + 4, true); p += 8; return { tag, vr: 'ITEM', len }; }
      if (isExplicit) {
        vr = String.fromCharCode(u8[p + 4], u8[p + 5]);
        if (LONG_VR.has(vr)) { len = dv.getUint32(p + 8, true); p += 12; }
        else { len = dv.getUint16(p + 6, true); p += 8; }
      } else { len = dv.getUint32(p + 4, true); p += 8; }
      return { tag, vr, len };
    }
    function skipUndefined(isExplicit) {
      // sare peste o secvență cu lungime nedefinită (inclusiv itemi imbricați)
      while (p < buf.byteLength - 8) {
        const e = readElement(isExplicit);
        if (e.tag === 0xfffee0dd) return;             // sfârșit secvență
        if (e.tag === 0xfffee00d) continue;           // sfârșit item
        if (e.tag === 0xfffee000) { if (e.len === 0xffffffff) continue; p += e.len; continue; }
        if (e.len === 0xffffffff) skipUndefined(isExplicit); else p += e.len;
      }
    }
    while (p < buf.byteLength - 8) {
      const group = dv.getUint16(p, true);
      const isExp = group === 0x0002 ? true : explicit;
      const e = readElement(isExp);
      if (e.tag === 0x7fe00010) {
        if (e.len === 0xffffffff) throw new Error('compressed');
        info.pixelOffset = p; info.pixelLength = e.len; break;
      }
      if (e.len === 0xffffffff) { skipUndefined(isExp); continue; }
      const key = WANT[e.tag];
      if (key) {
        const vr = e.vr || ({ rows: 'US', cols: 'US', bits: 'US', signed: 'US', spp: 'US' })[key] || 'DS';
        if (vr === 'US') info[key] = dv.getUint16(p, true);
        else info[key] = str(p, e.len);
        if (key === 'ts') {
          if (info.ts === TS_IMPLICIT) explicit = false;
          else if (info.ts === TS_EXPLICIT) explicit = true;
          else throw new Error('compressed');
        }
      }
      p += e.len;
      if (group === 0x0002 && p < buf.byteLength && dv.getUint16(p, true) !== 0x0002 && !info.ts) explicit = true;
    }
    if (info.pixelOffset === undefined || !info.rows) return null;
    const num = s => (s || '').split('\\').map(Number);
    return {
      rows: info.rows, cols: info.cols, bits: info.bits || 16, signed: info.signed === 1,
      slope: parseFloat(info.slope) || 1, intercept: parseFloat(info.intercept) || 0,
      spacing: info.spacing ? num(info.spacing) : [1, 1], thick: parseFloat(info.between || info.thick) || 0,
      pos: info.pos ? num(info.pos) : null, orient: info.orient ? num(info.orient) : null,
      inst: parseInt(info.inst) || 0, frames: parseInt(info.frames) || 1, series: info.series || 'x',
      wc: parseFloat(info.wc), ww: parseFloat(info.ww), desc: info.desc || '',
      buf, offset: info.pixelOffset, spp: info.spp || 1,
    };
  }

  function framePixels(d, f) {
    const n = d.rows * d.cols, bytes = d.bits / 8, off = d.offset + f * n * bytes;
    if (d.bits === 16) {
      const a = new Uint8Array(d.buf, off, n * 2).slice().buffer;
      return d.signed ? new Int16Array(a) : new Uint16Array(a);
    }
    return new Uint8Array(d.buf, off, n);
  }

  // ------------------------------------------------------------------ Volum
  function buildVolume(slices) {
    const d0 = slices[0];
    let normal = [0, 0, 1];
    if (d0.orient && d0.orient.length === 6) {
      const [a, b, c, x, y, z] = d0.orient;
      normal = [b * z - c * y, c * x - a * z, a * y - b * x];
      if (normal[2] < 0) normal = normal.map(v => -v);  // felia 0 = inferior
    }
    const proj = d => d.pos ? d.pos[0] * normal[0] + d.pos[1] * normal[1] + d.pos[2] * normal[2] : d.inst;
    let frames = [];
    if (slices.length === 1 && d0.frames > 1) {
      for (let f = 0; f < d0.frames; f++) frames.push({ d: d0, f, z: f });
    } else {
      slices.sort((a, b) => proj(a) - proj(b));
      frames = slices.map(d => ({ d, f: 0, z: proj(d) }));
    }
    let nx = d0.cols, ny = d0.rows, nz = frames.length;
    let dz = d0.thick || d0.spacing[0];
    if (frames.length > 1 && slices.length > 1) {
      const diffs = frames.slice(1).map((fr, i) => Math.abs(fr.z - frames[i].z)).filter(v => v > 1e-4).sort((a, b) => a - b);
      if (diffs.length) dz = diffs[diffs.length >> 1];
    }
    // reducere rezoluție pentru volume foarte mari
    let step = 1;
    while ((nx / step) * (ny / step) * nz > 70e6) step++;
    const sx = Math.floor(nx / step), sy = Math.floor(ny / step);
    const vol = new Int16Array(sx * sy * nz);
    frames.forEach((fr, k) => {
      const px = framePixels(fr.d, fr.f), m = fr.d.slope, b = fr.d.intercept;
      const base = k * sx * sy;
      for (let y = 0; y < sy; y++) for (let x = 0; x < sx; x++) {
        vol[base + y * sx + x] = Math.max(-32768, Math.min(32767, px[(y * step) * nx + x * step] * m + b));
      }
    });
    return { vol, nx: sx, ny: sy, nz, sx: d0.spacing[1] * step, sy: d0.spacing[0] * step, sz: dz, d0 };
  }

  // ------------------------------------------------------------------ Afișare
  const V = { vol: null, ix: 0, iy: 0, iz: 0, wl: 1000, ww: 4000, mode: 'os', yaw: -0.5, pitch: 0.35 };
  const views = {};
  const PRESETS = { os: [700, 2600], dinti: [1300, 4000], moale: [40, 450] };

  function lut(v) {
    const lo = V.wl - V.ww / 2;
    const t = (v - lo) / V.ww;
    return t <= 0 ? 0 : t >= 1 ? 255 : (t * 255) | 0;
  }

  function setupView(name, w, h, physW, physH) {
    const wrap = root.querySelector(`[data-view="${name}"]`);
    const canvas = wrap.querySelector('canvas');
    const off = document.createElement('canvas');
    off.width = w; off.height = h;
    views[name] = { wrap, canvas, off, ctx: off.getContext('2d'), img: off.getContext('2d').createImageData(w, h), physW, physH, rect: null };
  }

  function fitRect(view) {
    const cw = view.canvas.width, ch = view.canvas.height;
    const s = Math.min(cw / view.physW, ch / view.physH);
    const w = view.physW * s, h = view.physH * s;
    return { x: (cw - w) / 2, y: (ch - h) / 2, w, h };
  }

  function present(view, cross) {
    const c = view.canvas, dpr = window.devicePixelRatio || 1;
    const W = Math.round(view.wrap.clientWidth * dpr), H = Math.round(view.wrap.clientHeight * dpr);
    if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    const g = c.getContext('2d');
    g.fillStyle = '#000'; g.fillRect(0, 0, W, H);
    view.ctx.putImageData(view.img, 0, 0);
    const r = view.rect = fitRect(view);
    g.imageSmoothingEnabled = true;
    g.drawImage(view.off, r.x, r.y, r.w, r.h);
    if (cross) {
      g.strokeStyle = 'rgba(95,208,192,.65)'; g.lineWidth = dpr;
      const [fx, fy] = cross;
      g.beginPath();
      g.moveTo(r.x + fx * r.w, r.y); g.lineTo(r.x + fx * r.w, r.y + r.h);
      g.moveTo(r.x, r.y + fy * r.h); g.lineTo(r.x + r.w, r.y + fy * r.h);
      g.stroke();
    }
  }

  function drawAxial() {
    const { vol, nx, ny } = V.vol, v = views.axial, d = v.img.data, base = V.iz * nx * ny;
    for (let i = 0, n = nx * ny; i < n; i++) { const g = lut(vol[base + i]); d[i * 4] = d[i * 4 + 1] = d[i * 4 + 2] = g; d[i * 4 + 3] = 255; }
    present(v, [(V.ix + .5) / nx, (V.iy + .5) / ny]);
    label('axial', `Axial ${V.iz + 1}/${V.vol.nz}`);
  }
  function drawCoronal() {
    const { vol, nx, ny, nz } = V.vol, v = views.coronal, d = v.img.data;
    for (let z = 0; z < nz; z++) for (let x = 0; x < nx; x++) {
      const g = lut(vol[z * nx * ny + V.iy * nx + x]), o = ((nz - 1 - z) * nx + x) * 4;
      d[o] = d[o + 1] = d[o + 2] = g; d[o + 3] = 255;
    }
    present(v, [(V.ix + .5) / nx, (nz - 1 - V.iz + .5) / nz]);
    label('coronal', `Coronal ${V.iy + 1}/${ny}`);
  }
  function drawSagittal() {
    const { vol, nx, ny, nz } = V.vol, v = views.sagittal, d = v.img.data;
    for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) {
      const g = lut(vol[z * nx * ny + y * nx + V.ix]), o = ((nz - 1 - z) * ny + y) * 4;
      d[o] = d[o + 1] = d[o + 2] = g; d[o + 3] = 255;
    }
    present(v, [(V.iy + .5) / ny, (nz - 1 - V.iz + .5) / nz]);
    label('sagittal', `Sagital ${V.ix + 1}/${nx}`);
  }
  function label(name, t) { views[name].wrap.querySelector('.lbl').textContent = t; }

  // ---- 3D: volum redus + randare prin proiecție (os = suprafață umbrită, MIP = intensitate maximă)
  let small = null;
  function buildSmall() {
    const { vol, nx, ny, nz, sx, sy, sz } = V.vol;
    const f = Math.max(1, Math.ceil(Math.max(nx, ny, nz) / 128));
    const mx = Math.floor(nx / f), my = Math.floor(ny / f), mz = Math.floor(nz / f);
    const s = new Int16Array(mx * my * mz);
    for (let z = 0; z < mz; z++) for (let y = 0; y < my; y++) for (let x = 0; x < mx; x++) {
      let m = -32768;
      for (let dz = 0; dz < f; dz++) for (let dy = 0; dy < f; dy++) for (let dx = 0; dx < f; dx++) {
        const v = vol[(z * f + dz) * nx * ny + (y * f + dy) * nx + x * f + dx]; if (v > m) m = v;
      }
      s[z * mx * my + y * mx + x] = m;
    }
    const scale = [sx * f, sy * f, sz * f];
    const mn = Math.min(...scale);
    small = { s, mx, my, mz, k: scale.map(v => v / mn) };
    const size = Math.ceil(Math.hypot(mx * small.k[0], my * small.k[1], mz * small.k[2])) + 2;
    setupView('3d', size, size, size, size);
  }

  function draw3D() {
    if (!small) return;
    const { s, mx, my, mz, k } = small, v = views['3d'], N = v.off.width, d = v.img.data;
    const cy = Math.cos(V.yaw), sy = Math.sin(V.yaw), cp = Math.cos(V.pitch), sp = Math.sin(V.pitch);
    const depth = new Float32Array(N * N).fill(-1e9), maxv = new Float32Array(N * N).fill(-32768);
    const thr = V.wl - V.ww * 0.15, cx = mx / 2, cyy = my / 2, cz = mz / 2, h = N / 2;
    const surf = V.mode === 'os';
    for (let z = 0; z < mz; z++) {
      const Z = (z - cz) * k[2];
      for (let y = 0; y < my; y++) {
        const Y = (cyy - y) * k[1];  // rândurile DICOM merg spre posterior
        const row = z * mx * my + y * mx;
        for (let x = 0; x < mx; x++) {
          const val = s[row + x];
          if (surf ? val < thr : val < -200) continue;
          const X = (x - cx) * k[0];
          const xr = X * cy - Y * sy, yr = X * sy + Y * cy;           // rotire în jurul axei verticale
          const u = (xr + h) | 0;
          const vv = (h - (Z * cp - yr * sp)) | 0;                      // înclinare (privitorul e în fața pacientului)
          const dep = yr * cp + Z * sp;                                 // spre privitor
          const i = vv * N + u;
          if (surf) { if (dep > depth[i]) depth[i] = dep; }
          else if (val > maxv[i]) maxv[i] = val;
        }
      }
    }
    if (surf) {
      for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
        const i = y * N + x, o = i * 4, z0 = depth[i];
        if (z0 < -1e8) { d[o] = d[o + 1] = d[o + 2] = 8; d[o + 3] = 255; continue; }
        const zx = (depth[i + 1] > -1e8 ? depth[i + 1] : z0) - (depth[i - 1] > -1e8 ? depth[i - 1] : z0);
        const zy = (depth[i + N] > -1e8 ? depth[i + N] : z0) - (depth[i - N] > -1e8 ? depth[i - N] : z0);
        const nl = Math.hypot(zx, zy, 2);
        const lam = Math.max(0, (-zx * -0.4 + -zy * -0.5 + 2 * 0.77) / nl);
        const sh = 0.25 + 0.75 * lam;
        d[o] = Math.min(255, 235 * sh); d[o + 1] = Math.min(255, 228 * sh); d[o + 2] = Math.min(255, 210 * sh); d[o + 3] = 255;
      }
    } else {
      for (let i = 0; i < N * N; i++) { const g = maxv[i] > -32768 ? lut(maxv[i]) : 0; d[i * 4] = d[i * 4 + 1] = d[i * 4 + 2] = g; d[i * 4 + 3] = 255; }
    }
    present(v, null);
    label('3d', V.mode === 'os' ? '3D · os/dinți (trage pentru rotire)' : '3D · MIP (trage pentru rotire)');
  }

  let pending = 0;
  function redraw(which = 'all') {
    if (pending) return;
    pending = requestAnimationFrame(() => {
      pending = 0;
      drawAxial(); drawCoronal(); drawSagittal();
      if (which === 'all' || which === '3d') draw3D();
    });
  }

  // ------------------------------------------------------------------ Interacțiune
  function bind() {
    const clampAll = () => {
      V.ix = Math.max(0, Math.min(V.vol.nx - 1, V.ix)); V.iy = Math.max(0, Math.min(V.vol.ny - 1, V.iy)); V.iz = Math.max(0, Math.min(V.vol.nz - 1, V.iz));
    };
    const toFrac = (view, e) => {
      const r = view.rect, b = view.canvas.getBoundingClientRect(), dpr = view.canvas.width / b.width;
      return [((e.clientX - b.left) * dpr - r.x) / r.w, ((e.clientY - b.top) * dpr - r.y) / r.h];
    };
    const pick = { axial: (fx, fy) => { V.ix = fx * V.vol.nx | 0; V.iy = fy * V.vol.ny | 0; },
      coronal: (fx, fy) => { V.ix = fx * V.vol.nx | 0; V.iz = V.vol.nz - 1 - (fy * V.vol.nz | 0); },
      sagittal: (fx, fy) => { V.iy = fx * V.vol.ny | 0; V.iz = V.vol.nz - 1 - (fy * V.vol.nz | 0); } };
    const wheel = { axial: s => V.iz += s, coronal: s => V.iy += s, sagittal: s => V.ix += s };

    for (const name of ['axial', 'coronal', 'sagittal']) {
      const view = views[name];
      let drag = null;
      view.canvas.addEventListener('wheel', e => { e.preventDefault(); wheel[name](e.deltaY > 0 ? 1 : -1); clampAll(); redraw('2d'); }, { passive: false });
      view.canvas.addEventListener('contextmenu', e => e.preventDefault());
      view.canvas.addEventListener('pointerdown', e => {
        view.canvas.setPointerCapture(e.pointerId);
        drag = { wl: e.button === 2 || e.shiftKey, x: e.clientX, y: e.clientY, wl0: V.wl, ww0: V.ww };
        if (!drag.wl) { const [fx, fy] = toFrac(view, e); pick[name](fx, fy); clampAll(); redraw('2d'); }
      });
      view.canvas.addEventListener('pointermove', e => {
        if (!drag) return;
        if (drag.wl) { V.ww = Math.max(50, drag.ww0 + (e.clientX - drag.x) * 8); V.wl = drag.wl0 + (e.clientY - drag.y) * 6; redraw('2d'); }
        else { const [fx, fy] = toFrac(view, e); pick[name](Math.min(.999, Math.max(0, fx)), Math.min(.999, Math.max(0, fy))); clampAll(); redraw('2d'); }
      });
      view.canvas.addEventListener('pointerup', () => { if (drag && drag.wl) redraw('3d'); drag = null; });
    }
    const v3 = views['3d'];
    let rot = null;
    v3.canvas.addEventListener('pointerdown', e => { v3.canvas.setPointerCapture(e.pointerId); rot = { x: e.clientX, y: e.clientY, yaw: V.yaw, pitch: V.pitch }; });
    v3.canvas.addEventListener('pointermove', e => {
      if (!rot) return;
      V.yaw = rot.yaw + (e.clientX - rot.x) * 0.01;
      V.pitch = Math.max(-1.4, Math.min(1.4, rot.pitch + (e.clientY - rot.y) * 0.01));
      if (!pending) pending = requestAnimationFrame(() => { pending = 0; draw3D(); });
    });
    v3.canvas.addEventListener('pointerup', () => { rot = null; });

    root.querySelectorAll('[data-preset]').forEach(b => b.addEventListener('click', () => {
      [V.wl, V.ww] = PRESETS[b.dataset.preset];
      root.querySelectorAll('[data-preset]').forEach(x => x.classList.toggle('on', x === b));
      redraw();
    }));
    root.querySelectorAll('[data-mode]').forEach(b => b.addEventListener('click', () => {
      V.mode = b.dataset.mode;
      root.querySelectorAll('[data-mode]').forEach(x => x.classList.toggle('on', x === b));
      draw3D();
    }));
    new ResizeObserver(() => redraw()).observe(root.querySelector('.dgrid'));
  }

  // ------------------------------------------------------------------ Pornire
  async function start() {
    try {
      status('Se descarcă fișierele DICOM…');
      const parsed = [];
      let compressed = 0;
      for (const url of urls) {
        const buf = await (await fetch(url, { credentials: 'same-origin' })).arrayBuffer();
        const head = new Uint8Array(buf, 0, 4);
        const items = head[0] === 0x50 && head[1] === 0x4b ? await unzip(buf) : [{ name: url, data: buf }];
        for (const it of items) {
          try { const d = parseDicom(it.data); if (d && d.spp === 1) parsed.push(d); }
          catch (e) { if (e.message === 'compressed') compressed++; }
        }
      }
      if (!parsed.length) {
        status(compressed ? 'Fișierele DICOM sunt comprimate (JPEG/JPEG2000). Exportă CBCT-ul necomprimat sau descarcă-l pentru programul tău.' : 'Nu am găsit imagini DICOM în fișiere.', true);
        return;
      }
      const bySeries = {};
      parsed.forEach(d => (bySeries[d.series] = bySeries[d.series] || []).push(d));
      const series = Object.values(bySeries).sort((a, b) => b.length - a.length)[0];
      status(`Se construiește volumul (${series.length} imagini)…`);
      await new Promise(r => setTimeout(r, 20));
      V.vol = buildVolume(series);
      const { nx, ny, nz, sx, sy, sz, d0 } = V.vol;
      V.ix = nx >> 1; V.iy = ny >> 1; V.iz = Math.round(nz * 0.7);
      if (d0.wc && d0.ww) { V.wl = d0.wc; V.ww = d0.ww; }
      setupView('axial', nx, ny, nx * sx, ny * sy);
      setupView('coronal', nx, nz, nx * sx, nz * sz);
      setupView('sagittal', ny, nz, ny * sy, nz * sz);
      buildSmall();
      bind();
      root.querySelector('.dgrid').hidden = false;
      status(`${d0.desc ? d0.desc + ' · ' : ''}${nx}×${ny}×${nz} voxeli · ${sx.toFixed(2)}×${sy.toFixed(2)}×${sz.toFixed(2)} mm${compressed ? ` · ${compressed} imagini comprimate ignorate` : ''}`);
      redraw();
    } catch (e) {
      console.error(e);
      status('Nu am putut deschide CBCT-ul: ' + e.message, true);
    }
  }

  // încărcăm doar când tab-ul CBCT e deschis (fișierele pot fi mari)
  let started = false;
  const go = () => { if (!started) { started = true; start(); } };
  root.addEventListener('dicom:show', go);
  if (!root.closest('[hidden]')) go();
})();
