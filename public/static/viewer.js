// Viewer 3D pentru STL / PLY / OBJ (three.js): listă cu modele în stânga (nume scurte, grupate pe arcade),
// bifare / pe rând / doar selectat, culori, etichete dinți, vederi rapide, ecran mare, descărcare bifate.
import * as THREE from 'three';
import { TrackballControls } from 'three/addons/controls/TrackballControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';
import { OBJLoader } from 'three/addons/loaders/OBJLoader.js';
import { MTLLoader } from 'three/addons/loaders/MTLLoader.js';

const el = document.getElementById('viewer');
const models = JSON.parse(el.dataset.models || '[]');
const extras = JSON.parse(el.dataset.extras || '[]');   // .mtl + texturi (jpg/png) pentru OBJ color
const many = models.length > 1;

// ---------- nume scurte și grupare ----------
const FDI = /^([1-4][1-8])$/;
function describe(name) {
  let base = name.replace(/\.[^.]+$/, '');
  base = base.replace(/^\d{4}-\d{2}-\d{2}[_-]\d+[_-]\d+[_-]/, '');  // „2026-12-01_00020-001-” / „2026-12-12_100_616-”
  const parts = base.split(/[-_ ]+/);
  const teeth = [];
  while (parts.length && FDI.test(parts[0])) teeth.push(parts.shift());
  let rest = parts.filter(p => !/^cad$/i.test(p)).join(' ').trim();
  let short;
  if (teeth.length) short = teeth.join('-') + (rest ? ' · ' + rest : '');
  else short = name.replace(/\.[^.]+$/, '').replace(/^\d{1,2}[.\-_]\d{1,2}[.\-_]\d{2,4}[\s\-_]*/, '');
  if (short.length > 60) short = short.slice(0, 58) + '…';
  const low = name.toLowerCase();
  let jaw = '';
  if (teeth.length) jaw = (teeth[0][0] === '1' || teeth[0][0] === '2') ? 'sus' : 'jos';
  else if (/upper|maxil|superior|\bsus\b/.test(low)) jaw = 'sus';
  else if (/lower|mandib|inferior|\bjos\b/.test(low)) jaw = 'jos';
  return { short, teeth, jaw, tooth: teeth.length ? +teeth[0] : 999 };
}
const PALETTE = [0xf2c94c, 0x56ccf2, 0xff6b6b, 0x6fcf97, 0xbb6bd9, 0xf2994a, 0x2d9cdb, 0xeb5757, 0x27ae60, 0x9b51e0,
                 0xe0b04a, 0x4fd1c5, 0xf687b3, 0xa3e635, 0x60a5fa, 0xfb923c, 0xc084fc, 0x34d399, 0xfacc15, 0x38bdf8];
const BASE = { scan: 0xe8dccb, design: 0x5fd0c0, default: 0xd8d8d8 };
models.forEach((m, i) => { Object.assign(m, describe(m.name)); m.color = PALETTE[i % PALETTE.length]; m.on = true; });
const GROUPS = [['design', 'DESIGN CAD'], ['sus', 'ARCADA SUPERIOARĂ'], ['jos', 'ARCADA INFERIOARĂ'], ['', 'ALTE FIȘIERE']];
const groupOf = m => (m.kind === 'design' && models.some(x => x.kind !== 'design')) ? 'design' : m.jaw;
const ordered = [...models].sort((a, b) => GROUPS.findIndex(g => g[0] === groupOf(a)) - GROUPS.findIndex(g => g[0] === groupOf(b))
  || a.tooth - b.tooth || a.name.localeCompare(b.name));

// ---------- schelet ----------
el.querySelector('.bar')?.remove(); el.querySelector('.hint')?.remove();
el.classList.add('v3'); if (many) el.classList.add('v3-many');
const h = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const side = many ? h('div', 'v3-side') : null;
const stage = h('div', 'v3-stage');
const bar = h('div', 'v3-bar');
const foot = h('div', 'v3-foot');
const labels = h('div', 'v3-labels');
stage.append(bar, labels, foot);
if (side) el.append(side);
el.append(stage);

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
stage.prepend(renderer.domElement);
const scene = new THREE.Scene();
// cameră ortografică: fără perspectivă (fără efect de „lupă”), liniile paralele rămân paralele —
// se vede corect axul de inserție al barelor și al punților
const camera = new THREE.OrthographicCamera(-50, 50, 50, -50, 0.1, 5000);
let camHalf = 50, camAspect = 1;
function frustum() {
  camera.left = -camHalf * camAspect; camera.right = camHalf * camAspect;
  camera.top = camHalf; camera.bottom = -camHalf; camera.updateProjectionMatrix();
}
// rotire liberă în toate direcțiile (fără blocaj sus / jos, ca în exocad / programele de scanare)
const controls = new TrackballControls(camera, renderer.domElement);
controls.rotateSpeed = 3.2; controls.zoomSpeed = 1.2; controls.panSpeed = 0.9;
controls.staticMoving = false; controls.dynamicDampingFactor = 0.2;
controls.noPan = true;   // lucrarea se rotește mereu în jurul centrului ei (nu fuge în părți)
scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.1));
const key = new THREE.DirectionalLight(0xffffff, 1.4);
camera.add(key); key.position.set(30, 40, 60);
scene.add(camera);
const group = new THREE.Group();
scene.add(group);
const meshes = {};

// ---------- stare ----------
let mode = 'all';          // all = toate bifate · one = doar selectat
let selected = ordered[0]?.id;
let colors = many, transparent = false, showLabels = false, real = true;
let onSync = null;   // telefon: numele piesei selectate pe model

function material(m, vertexColors) {
  return new THREE.MeshStandardMaterial({ color: 0xffffff, vertexColors, roughness: 0.55, metalness: 0.05,
    side: THREE.DoubleSide, transparent: true, opacity: 1 });
}
function paint() {
  models.forEach(m => {
    const o = meshes[m.id]; if (!o) return;
    o.traverse(c => {
      if (!c.isMesh) return;
      (Array.isArray(c.material) ? c.material : [c.material]).forEach(mat => {
      const r = mat.userData.real;           // culorile din scanner (culori pe vârfuri sau textură)
      const useReal = !!r && real;
      if (r) {
        const vc = useReal && r.vc, map = useReal ? r.map : null;
        if (mat.vertexColors !== vc || mat.map !== map) { mat.vertexColors = vc; mat.map = map; mat.needsUpdate = true; }
      }
      if (useReal) mat.color.setHex(0xffffff);
      else mat.color.setHex(colors ? m.color : (BASE[m.kind] || BASE.default));
      mat.opacity = transparent ? 0.55 : 1; mat.depthWrite = !transparent;
      mat.emissive?.setHex(many && m.id === selected && mode === 'all' ? 0x333333 : 0x000000);
      });
    });
    o.visible = mode === 'one' ? m.id === selected : m.on;
  });
  recenter();
  syncList();
}

// centrul de rotație = mijlocul pieselor vizibile; camera se mută la fel, deci imaginea nu sare
let lastSig = '';
function recenter() {
  const sig = Object.entries(meshes).filter(([, o]) => o.visible).map(([k]) => k).join(',');
  if (sig === lastSig) return;
  lastSig = sig;
  const b = box(); if (b.isEmpty()) return;
  const c = b.getCenter(new THREE.Vector3());
  const d = c.clone().sub(controls.target);
  controls.target.copy(c); camera.position.add(d);
  controls.update();
}

function box() {
  const b = new THREE.Box3();
  Object.values(meshes).forEach(o => { if (o.visible) b.expandByObject(o); });
  return b;
}
function view(dir = 'home') {
  const b = box(); if (b.isEmpty()) return;
  const size = b.getSize(new THREE.Vector3()).length(), c = b.getCenter(new THREE.Vector3());
  const v = { home: [0, -0.6, 1.1], top: [0, 0, 1.25], side: [1.25, 0, 0.25], under: [0, 0, -1.25] }[dir];
  controls.target.copy(c); camera.up.set(0, 1, 0);
  camera.position.copy(c).add(new THREE.Vector3(v[0] * size, v[1] * size, v[2] * size));
  camHalf = size * 0.42; camera.zoom = 1;
  camera.near = size / 100; camera.far = size * 20; frustum();
  controls.update();
}

// ---------- bara de sus ----------
function btn(label, on, fn, cls = '') {
  const b = h('button', cls + (on ? ' on' : ''), label); b.type = 'button';
  b.addEventListener('click', () => fn(b)); bar.append(b); return b;
}
function seg(opts, cur, fn) {
  const s = h('span', 'v3-seg');
  opts.forEach(([k, l]) => { const b = h('button', k === cur ? 'on' : '', l); b.type = 'button';
    b.onclick = () => { s.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b)); fn(k); }; s.append(b); });
  bar.append(s); return s;
}
let modeSeg;
if (many) modeSeg = seg([['all', 'Toate bifate'], ['one', 'Doar selectat']], mode, k => { mode = k; paint(); view(); });
btn('Transparență', false, b => { transparent = !transparent; b.classList.toggle('on', transparent); paint(); });
if (many) btn('Culori', colors, b => { colors = !colors; b.classList.toggle('on', colors); paint(); });
const realBtn = btn('Culori reale', true, b => { real = !real; b.classList.toggle('on', real); paint(); });
realBtn.hidden = true; realBtn.title = 'Culorile din programul de scanare (PLY / OBJ color)';
btn('Etichete dinți', false, b => { showLabels = !showLabels; b.classList.toggle('on', showLabels); labels.hidden = !showLabels; });
const viewSeg = seg([['top', 'Sus'], ['side', 'Lateral'], ['under', 'Dedesubt']], '', k => view(k));
btn('Centrează', false, () => view());
const fsBtn = btn('⤢ Ecran mare', false, b => {
  const on = el.classList.toggle('v3-full'); b.classList.toggle('on', on); document.body.classList.toggle('v3-lock', on); resize();
});
labels.hidden = true;

// ---------- lista din stânga ----------
const rows = {};
let search;
if (side) {
  const top = h('div', 'v3-top');
  search = h('input'); search.placeholder = 'Caută: 14, inlay…';
  const all = h('button', '', '✓ Toate'); all.type = 'button';
  all.onclick = () => { const any = models.some(m => !m.on); models.forEach(m => m.on = any); mode = 'all'; setMode(); paint(); };
  top.append(search, all);
  const list = h('div', 'v3-list');
  const dl = h('button', 'v3-dlb', '⬇ Descarcă bifate (.zip)'); dl.type = 'button'; dl.onclick = () => downloadChecked(dl);
  side.append(top, list, dl);
  GROUPS.forEach(([g, title]) => {
    const ms = ordered.filter(m => groupOf(m) === g);
    if (!ms.length) return;
    const showHead = new Set(ordered.map(groupOf)).size > 1;
    const head = h('div', 'v3-grp', `<span>${title} · ${ms.length}</span><input type="checkbox" checked title="Arată / ascunde tot grupul">`);
    head.hidden = !showHead;
    const gcb = head.querySelector('input');
    gcb.onchange = () => { ms.forEach(m => m.on = gcb.checked); mode = 'all'; setMode(); paint(); };
    list.append(head);
    ms.forEach(m => {
      const r = h('div', 'v3-it');
      r.title = m.name;
      r.innerHTML = `<input type="checkbox" checked><span class="dot"></span><span class="nm"></span><small></small>`;
      r.querySelector('.nm').textContent = m.short;
      r.querySelector('small').textContent = m.size ? (m.size / 1048576).toFixed(1) + ' MB' : '';
      r.querySelector('.dot').style.background = '#' + m.color.toString(16).padStart(6, '0');
      r.querySelector('input').onchange = e => { m.on = e.target.checked; if (mode === 'one') { mode = 'all'; setMode(); } paint(); };
      r.addEventListener('click', e => { if (e.target.tagName !== 'INPUT') select(m.id, true); });
      list.append(r); rows[m.id] = { r, m, head: gcb, ms };
    });
  });
  search.oninput = () => {
    const t = search.value.trim().toLowerCase();
    Object.values(rows).forEach(({ r, m }) => { r.hidden = !!t && !(m.short + ' ' + m.name).toLowerCase().includes(t); });
  };
}
function setMode() { modeSeg?.querySelectorAll('button').forEach((b, i) => b.classList.toggle('on', (i === 0) === (mode === 'all'))); }
function syncList() {
  Object.values(rows).forEach(({ r, m, head, ms }) => {
    r.querySelector('input').checked = m.on;
    r.classList.toggle('sel', m.id === selected);
    r.querySelector('.dot').style.opacity = colors ? 1 : 0.25;
    head.checked = ms.every(x => x.on); head.indeterminate = !head.checked && ms.some(x => x.on);
  });
  const i = ordered.findIndex(m => m.id === selected);
  const dlb = side?.querySelector('.v3-dlb'); if (dlb && !dlb.disabled) dlb.textContent = `⬇ Descarcă bifate (${models.filter(m => m.on).length}) · .zip`;
  if (pos) pos.textContent = `${i + 1} / ${ordered.length}`;
  onSync?.();
}
function select(id, fromList) {
  selected = id; paint();
  if (mode === 'one') view();
  if (!fromList) rows[id]?.r.scrollIntoView({ block: 'nearest' });
}

// ---------- jos: indicații + pe rând ----------
foot.append(h('span', 'v3-hint', 'Rotește: click stânga · Zoom: rotița · Centrează = vedere inițială' + (many ? ' · Click pe model = îl alegi în listă' : '')));
let pos = null;
const status = h('span', 'v3-status');
foot.append(status);
if (many) {
  const nav = h('span', 'v3-nav');
  const prev = h('button', '', '◀'), next = h('button', '', '▶'); prev.type = next.type = 'button';
  pos = h('b');
  nav.append(prev, h('span', 'muted', 'pe rând'), pos, next);
  const step = d => {
    const vis = ordered.filter(m => !rows[m.id]?.r.hidden);
    const i = vis.findIndex(m => m.id === selected);
    const n = vis[(i + d + vis.length) % vis.length]; if (!n) return;
    mode = 'one'; setMode(); select(n.id); view();
  };
  prev.onclick = () => step(-1); next.onclick = () => step(1);
  foot.append(nav);
}

// ---------- click pe model ----------
const ray = new THREE.Raycaster(), mouse = new THREE.Vector2();
let down = null;
renderer.domElement.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener('pointerup', e => {
  if (!many || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
  const r = renderer.domElement.getBoundingClientRect();
  mouse.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(Object.values(meshes).filter(o => o.visible), true)[0];
  if (!hit) return;
  const id = Object.keys(meshes).find(k => { let p = hit.object; while (p) { if (p === meshes[k]) return true; p = p.parent; } return false; });
  if (id) select(+id);
});

// ---------- etichete dinți ----------
const tags = {};
function drawLabels() {
  if (!showLabels) return;
  const w = renderer.domElement.clientWidth, hh = renderer.domElement.clientHeight;
  models.forEach(m => {
    const o = meshes[m.id];
    let t = tags[m.id];
    if (!o || !o.visible) { if (t) t.hidden = true; return; }
    if (!t) { t = tags[m.id] = h('span', 'v3-tag', m.teeth.length ? m.teeth.join('-') : m.short); labels.append(t); }
    const c = new THREE.Box3().setFromObject(o).getCenter(new THREE.Vector3()).project(camera);
    t.hidden = c.z > 1;
    t.style.transform = `translate(${(c.x + 1) / 2 * w}px, ${(1 - c.y) / 2 * hh}px) translate(-50%, -140%)`;
  });
}

// ---------- încărcare ----------
function tagReal(o) {
  let any = false;
  o.traverse(c => {
    if (!c.isMesh) return;
    (Array.isArray(c.material) ? c.material : [c.material]).forEach(mat => {
      const vc = !!c.geometry.getAttribute('color'), map = mat.map || null;
      if (vc || map) { mat.userData.real = { vc, map }; any = true; }
    });
  });
  return any;
}
const base = n => n.split(/[\\/]/).pop().toLowerCase();
function objMaterials(m) {
  // .mtl cu același nume ca .obj (sau singurul .mtl din caz); texturile se caută după numele fișierului
  const stem = m.name.replace(/\.[^.]+$/, '').toLowerCase();
  const mtls = extras.filter(x => /\.mtl$/i.test(x.name));
  const mtl = mtls.find(x => x.name.replace(/\.[^.]+$/, '').toLowerCase() === stem) || (mtls.length === 1 ? mtls[0] : null);
  if (!mtl) return Promise.resolve(null);
  const mgr = new THREE.LoadingManager();
  mgr.setURLModifier(u => { const hit = extras.find(x => base(x.name) === base(decodeURIComponent(u))); return hit ? hit.url : u; });
  return fetch(mtl.url, { credentials: 'same-origin' }).then(r => r.text()).then(txt => {
    const mats = new MTLLoader(mgr).parse(txt, ''); mats.preload(); return mats;
  }).catch(() => null);
}
function load(m, prog) {
  const ext = m.name.split('.').pop().toLowerCase();
  return new Promise((resolve, reject) => {
    if (ext === 'stl') new STLLoader().load(m.url, g => { g.computeVertexNormals(); resolve(new THREE.Mesh(g, material(m, !!g.hasColors))); }, prog, reject);
    else if (ext === 'ply') new PLYLoader().load(m.url, g => { g.computeVertexNormals(); resolve(new THREE.Mesh(g, material(m, !!g.getAttribute('color')))); }, prog, reject);
    else if (ext === 'obj') objMaterials(m).then(mats => {
      const L = new OBJLoader(); if (mats) L.setMaterials(mats);
      L.load(m.url, o => {
        o.traverse(c => {
          if (!c.isMesh) return;
          const old = Array.isArray(c.material) ? c.material[0] : c.material;
          const mat = material(m, !!c.geometry.getAttribute('color'));
          if (mats && old && old.map) mat.map = old.map;
          c.material = mat;
        });
        resolve(o);
      }, undefined, reject);
    });
    else reject(new Error('format necunoscut'));
  });
}
(async () => {
  // mai multe fișiere se descarcă în paralel (câte 4), fiecare apare pe ecran imediat ce a sosit
  let done = 0, fitted = false, next = 0;
  const got = {};
  const show = () => {
    const mb = Object.values(got).reduce((a, b) => a + b, 0) / 1048576;
    status.textContent = `Se încarcă ${Math.min(done + 1, ordered.length)} / ${ordered.length}…` + (mb >= 0.5 ? ` ${mb.toFixed(1)} MB` : '');
  };
  show();
  async function worker() {
    while (next < ordered.length) {
      const m = ordered[next++];
      try {
        const o = await load(m, e => { got[m.id] = e.loaded || 0; show(); });
        if (tagReal(o)) { m.hasColor = true; realBtn.hidden = false; }
        group.add(o); meshes[m.id] = o; paint();
        if (!fitted) { view(); fitted = true; }
      } catch (e) {
        const r = rows[m.id]?.r; if (r) { r.classList.add('err'); r.querySelector('small').textContent = '⚠ nu se poate deschide'; }
      }
      done++; show();
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, ordered.length) }, worker));
  status.textContent = '';
  paint(); view();
})();

// ---------- descărcare bifate (.zip) ----------
async function downloadChecked(b) {
  const list = models.filter(m => m.on);
  if (!list.length) return;
  if (!window.JSZip) await new Promise((res, rej) => { const s = document.createElement('script'); s.src = '/static/jszip.min.js'; s.onload = res; s.onerror = rej; document.head.append(s); });
  const lbl = b.textContent; b.disabled = true;
  try {
    const zip = new JSZip(), used = {};
    for (let i = 0; i < list.length; i++) {
      b.textContent = `Se pregătește ${i + 1}/${list.length}…`;
      const r = await fetch(list[i].url, { credentials: 'same-origin' });
      let nm = list[i].name; used[nm] = (used[nm] || 0) + 1; if (used[nm] > 1) nm = nm.replace(/(\.[^.]+)?$/, ` (${used[nm]})$1`);
      zip.file(nm, await r.blob());
    }
    b.textContent = 'Se arhivează…';
    const blob = await zip.generateAsync({ type: 'blob' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
    a.download = (document.title.split('·')[0].trim() || 'modele') + ' - modele.zip'; document.body.append(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
  } catch (_) { alert('Nu s-au putut descărca toate fișierele.'); }
  b.disabled = false; b.textContent = lbl;
}

// ---------- dimensiuni + randare ----------
function resize() {
  const w = stage.clientWidth, hh = stage.clientHeight;
  renderer.setSize(w, hh); camAspect = w / hh; frustum(); controls.handleResize?.();
}
new ResizeObserver(resize).observe(stage);
document.addEventListener('keydown', e => { if (e.key === 'Escape' && el.classList.contains('v3-full')) fsBtn.click(); });
// ---------- telefon: modelul sus, butoanele pe un rând sub el, lista întreagă dedesubt ----------
const mq = window.matchMedia('(max-width: 760px)');
const cur = h('div', 'v3-cur'); stage.append(cur);
const fsMini = h('button', 'v3-fsmini', '⤢'); fsMini.type = 'button'; fsMini.title = 'Ecran mare'; fsMini.onclick = () => fsBtn.click();
stage.append(fsMini);
const touchHint = h('div', 'v3-thint', '1 deget rotește · 2 degete zoom'); stage.append(touchHint);
if (side && models.length <= 6) side.querySelector('.v3-top')?.classList.add('v3-few');
function place() {
  if (mq.matches) { el.append(bar); if (side) el.append(side); el.classList.add('v3-mob'); }
  else { stage.prepend(bar); stage.prepend(renderer.domElement); if (side) el.prepend(side); el.classList.remove('v3-mob'); }
  resize();
}
const curName = () => { const m = models.find(x => x.id === selected); cur.textContent = m ? m.short : ''; cur.hidden = !many || !m; };
onSync = curName;
mq.addEventListener ? mq.addEventListener('change', place) : mq.addListener(place);
place(); curName();
resize();
renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); drawLabels(); });
