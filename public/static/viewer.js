// Viewer 3D pentru STL / PLY / OBJ (three.js)
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';
import { OBJLoader } from 'three/addons/loaders/OBJLoader.js';

const el = document.getElementById('viewer');
const models = JSON.parse(el.dataset.models || '[]');
const bar = el.querySelector('.bar');

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
el.appendChild(renderer.domElement);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 5000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.1));
const key = new THREE.DirectionalLight(0xffffff, 1.4);
camera.add(key); key.position.set(30, 40, 60);
scene.add(camera);

// Scanările în culoare os/gingie, designul laboratorului evidențiat
const COLORS = { scan: 0xe8dccb, design: 0x5fd0c0, default: 0xd8d8d8 };
const group = new THREE.Group();
scene.add(group);
const meshes = {};

function material(kind, vertexColors) {
  return new THREE.MeshStandardMaterial({
    color: vertexColors ? 0xffffff : (COLORS[kind] || COLORS.default),
    vertexColors, roughness: 0.55, metalness: 0.05, side: THREE.DoubleSide,
    transparent: true, opacity: 1,
  });
}

function fit() {
  const box = new THREE.Box3();
  Object.values(meshes).forEach(m => { if (m.visible) box.expandByObject(m); });
  if (box.isEmpty()) return;
  const size = box.getSize(new THREE.Vector3()).length();
  const center = box.getCenter(new THREE.Vector3());
  controls.target.copy(center);
  camera.position.copy(center).add(new THREE.Vector3(0, -size * 0.6, size * 1.1));
  camera.near = size / 100; camera.far = size * 20; camera.updateProjectionMatrix();
  controls.update();
}

function addButton(label, onClick, on = true) {
  const b = document.createElement('button');
  b.textContent = label; b.className = on ? 'on' : '';
  b.addEventListener('click', () => onClick(b));
  bar.appendChild(b);
  return b;
}

function load(m) {
  const ext = m.name.split('.').pop().toLowerCase();
  return new Promise((resolve, reject) => {
    const done = obj => resolve(obj);
    if (ext === 'stl') new STLLoader().load(m.url, g => { g.computeVertexNormals(); done(new THREE.Mesh(g, material(m.kind, false))); }, undefined, reject);
    else if (ext === 'ply') new PLYLoader().load(m.url, g => {
      g.computeVertexNormals();
      done(new THREE.Mesh(g, material(m.kind, !!g.getAttribute('color'))));
    }, undefined, reject);
    else if (ext === 'obj') new OBJLoader().load(m.url, o => { o.traverse(c => { if (c.isMesh) c.material = material(m.kind, false); }); done(o); }, undefined, reject);
    else reject(new Error('format necunoscut'));
  });
}

(async () => {
  for (const m of models) {
    const btn = addButton('…' + m.name, () => {}, true);
    try {
      const obj = await load(m);
      group.add(obj); meshes[m.id] = obj;
      btn.textContent = m.name;
      btn.onclick = null;
      btn.addEventListener('click', () => { obj.visible = !obj.visible; btn.className = obj.visible ? 'on' : ''; });
    } catch (e) {
      btn.textContent = '⚠ ' + m.name; btn.title = 'Nu s-a putut încărca';
    }
  }
  fit();
  let transparent = false;
  addButton('Transparență', b => {
    transparent = !transparent; b.className = transparent ? 'on' : '';
    group.traverse(c => { if (c.isMesh) { c.material.opacity = transparent ? 0.55 : 1; c.material.depthWrite = !transparent; } });
  }, false);
  addButton('Centrează', fit, false);
})();

function resize() {
  const w = el.clientWidth, h = el.clientHeight;
  renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(el);
resize();
renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });
