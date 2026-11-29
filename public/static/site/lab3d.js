// 1LAB · arcadă dentară 3D pentru site (WebGL simplu, fără biblioteci).
// Efect: linia de scanare trece peste arcadă; în urma ei apare lucrarea finită, înainte rămâne designul CAD (wireframe).
// Utilizare: <canvas data-lab3d data-src="/static/site/arch.bin"></canvas>
//            opțional data-still="1" (fără animație), data-view="close" (cadru apropiat).
(function () {
  'use strict';

  const VS = `
attribute vec3 a_pos; attribute vec3 a_nor; attribute float a_id; attribute vec3 a_bar;
uniform mat4 u_mvp; uniform mat4 u_model; uniform float u_scale;
varying vec3 v_nor; varying vec3 v_wp; varying vec3 v_bar; varying float v_id; varying vec3 v_mp;
void main(){
  vec3 p = a_pos * u_scale;
  v_mp = p;
  v_wp = (u_model * vec4(p,1.0)).xyz;
  v_nor = mat3(u_model) * a_nor;
  v_bar = a_bar; v_id = a_id;
  gl_Position = u_mvp * vec4(p,1.0);
}`;

  const FS = `
#extension GL_OES_standard_derivatives : enable
precision highp float;
varying vec3 v_nor; varying vec3 v_wp; varying vec3 v_bar; varying float v_id; varying vec3 v_mp;
uniform float u_sweep; uniform float u_wire; uniform vec3 u_eye; uniform float u_glow;
float edge(){ vec3 d = fwidth(v_bar); vec3 a = smoothstep(vec3(0.0), d*1.3, v_bar); return 1.0 - min(min(a.x,a.y),a.z); }
void main(){
  vec3 n = normalize(v_nor);
  vec3 V = normalize(u_eye - v_wp);
  if (dot(n, V) < 0.0) n = -n;
  bool tooth = v_id > 0.5;
  // materiale: zirconiu (dinți) și gingie/model grafit
  vec3 base = tooth ? vec3(0.95,0.93,0.89) : vec3(0.20,0.21,0.235);
  vec3 L1 = normalize(vec3(0.5,-0.6,0.9)), L2 = normalize(vec3(-0.7,0.4,0.5));
  float d1 = max(dot(n,L1),0.0), d2 = max(dot(n,L2),0.0);
  vec3 H = normalize(L1 + V);
  float spec = pow(max(dot(n,H),0.0), tooth ? 60.0 : 24.0) * (tooth ? 0.55 : 0.25);
  float fres = pow(1.0 - max(dot(n,V),0.0), 3.0);
  vec3 col = base * (0.22 + 0.78*d1 + 0.25*d2) + spec + fres * (tooth ? vec3(0.35,0.36,0.4) : vec3(0.05,0.055,0.065));
  if (tooth) col += vec3(0.03,0.02,0.0) * (1.0 - d1); // ușoară translucență caldă
  // linia de scanare de-a lungul arcadei (x în spațiul modelului)
  float x = -v_mp.x; // stânga ecranului → dreapta
  float solid = smoothstep(u_sweep + 0.6, u_sweep - 0.6, x);
  solid = max(solid, 1.0 - u_wire);
  float e = edge();
  vec3 wireCol = tooth ? vec3(0.95,0.42,0.11) : vec3(0.45,0.48,0.52);
  float wireA = e * (tooth ? 0.85 : 0.35);
  float glow = exp(-pow((x - u_sweep)/1.4, 2.0)) * u_glow * u_wire;
  vec3 c = mix(wireCol, col, solid);
  float a = mix(wireA, 1.0, solid);
  c += vec3(1.0,0.45,0.12) * glow * 1.6;
  a = max(a, glow * 0.9);
  if (a < 0.02) discard;
  // tonemapping simplu
  c = c / (c + vec3(0.85)) * 1.6;
  gl_FragColor = vec4(pow(c, vec3(0.92)), a);
}`;

  function persp(fov, asp, n, f) {
    const t = 1 / Math.tan(fov / 2), nf = 1 / (n - f);
    return [t / asp, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) * nf, -1, 0, 0, 2 * f * n * nf, 0];
  }
  function mul(a, b) {
    const o = new Array(16);
    for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
      let s = 0; for (let k = 0; k < 4; k++) s += a[k * 4 + j] * b[i * 4 + k]; o[i * 4 + j] = s;
    }
    return o;
  }
  function lookAt(e, c, u) {
    let z = [e[0] - c[0], e[1] - c[1], e[2] - c[2]]; let l = Math.hypot(...z); z = z.map(v => v / l);
    let x = [u[1] * z[2] - u[2] * z[1], u[2] * z[0] - u[0] * z[2], u[0] * z[1] - u[1] * z[0]]; l = Math.hypot(...x); x = x.map(v => v / l);
    const y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]];
    return [x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
      -(x[0] * e[0] + x[1] * e[1] + x[2] * e[2]), -(y[0] * e[0] + y[1] * e[1] + y[2] * e[2]), -(z[0] * e[0] + z[1] * e[1] + z[2] * e[2]), 1];
  }
  function rotZ(a) { const c = Math.cos(a), s = Math.sin(a); return [c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]; }

  // Cadre (camera) — distanță, elevație, țintă
  const VIEWS = {
    hero: { dist: 128, elev: 0.72, target: [0, -2, -3], fov: 0.5 },
    close: { dist: 74, elev: 0.55, target: [20, -14, 0], fov: 0.5 },
    top: { dist: 120, elev: 1.35, target: [0, 0, 0], fov: 0.5 },
  };

  function lerp(a, b, t) { return a + (b - a) * t; }
  function ease(t) { return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2; }

  // Animația implicită (buclă de 12 s): scanare → finit → revenire la design
  function story(t) {
    const T = t % 12;
    let sweep, wire = 1;
    if (T < 5.5) sweep = lerp(-40, 40, ease(T / 5.5));
    else if (T < 10.5) sweep = 40;
    else { sweep = 40; wire = 1; }
    const back = T >= 10.5 ? ease((T - 10.5) / 1.5) : 0; // designul revine treptat
    return { sweep: back > 0 ? lerp(40, -40, back) : sweep, wire, glow: T < 5.6 ? 1 : Math.max(0, 1 - (T - 5.6) * 2), rot: Math.sin(t * 0.25) * 0.32 };
  }

  async function init(canvas) {
    const gl = canvas.getContext('webgl', { antialias: true, alpha: true, premultipliedAlpha: false });
    if (!gl || !gl.getExtension('OES_standard_derivatives')) { canvas.classList.add('lab3d-fail'); return null; }
    const buf = await (await fetch(canvas.dataset.src)).arrayBuffer();
    const dv = new DataView(buf); const nTri = dv.getUint32(0, true), scale = dv.getFloat32(4, true);
    const nV = nTri * 3, data = new Uint8Array(buf, 8, nV * 10);
    const bar = new Uint8Array(nV * 3);
    for (let i = 0; i < nV; i++) bar[i * 3 + (i % 3)] = 1;

    const sh = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    const pr = gl.createProgram(); gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(pr); gl.useProgram(pr);
    const vb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, vb); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    const loc = n => gl.getAttribLocation(pr, n);
    gl.enableVertexAttribArray(loc('a_pos')); gl.vertexAttribPointer(loc('a_pos'), 3, gl.SHORT, false, 10, 0);
    gl.enableVertexAttribArray(loc('a_nor')); gl.vertexAttribPointer(loc('a_nor'), 3, gl.BYTE, true, 10, 6);
    gl.enableVertexAttribArray(loc('a_id')); gl.vertexAttribPointer(loc('a_id'), 1, gl.UNSIGNED_BYTE, false, 10, 9);
    const bb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, bb); gl.bufferData(gl.ARRAY_BUFFER, bar, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(loc('a_bar')); gl.vertexAttribPointer(loc('a_bar'), 3, gl.UNSIGNED_BYTE, false, 3, 0);
    const U = n => gl.getUniformLocation(pr, n);
    gl.uniform1f(U('u_scale'), scale);
    gl.enable(gl.DEPTH_TEST); gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

    let view = VIEWS[canvas.dataset.view] || VIEWS.hero;
    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      }
      gl.viewport(0, 0, canvas.width, canvas.height);
    }
    // s: {sweep, wire, glow, rot, view?, dist?, elev?, target?}
    function render(s) {
      resize();
      const v = Object.assign({}, view, s.view || {});
      const asp = canvas.width / Math.max(1, canvas.height);
      const dist = v.dist * Math.min(2.2, Math.max(1, 1.5 / asp)); // încape și pe ecrane înguste
      const eye = [v.target[0], v.target[1] + dist * Math.cos(v.elev), v.target[2] + dist * Math.sin(v.elev)];
      const model = rotZ(s.rot);
      const vp = mul(persp(v.fov, asp, 1, 1000), lookAt(eye, v.target, [0, 0, 1]));
      gl.uniformMatrix4fv(U('u_mvp'), false, new Float32Array(mul(vp, model)));
      gl.uniformMatrix4fv(U('u_model'), false, new Float32Array(model));
      gl.uniform3fv(U('u_eye'), eye);
      gl.uniform1f(U('u_sweep'), s.sweep); gl.uniform1f(U('u_wire'), s.wire); gl.uniform1f(U('u_glow'), s.glow);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES, 0, nV);
    }
    return { render, setView: n => { view = VIEWS[n] || view; } };
  }

  async function boot() {
    for (const c of document.querySelectorAll('canvas[data-lab3d]')) {
      let r;
      try { r = await init(c); } catch (e) { console.warn('lab3d', e); c.classList.add('lab3d-fail'); continue; }
      if (!r) continue;
      c.lab3d = r; c.classList.add('lab3d-ready');
      const still = c.dataset.still === '1' || matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (still || c.dataset.manual === '1') { if (!c.dataset.manual) r.render({ sweep: 40, wire: 0, glow: 0, rot: -0.35 }); continue; }
      let visible = true, t0 = performance.now(), off = 0, last = 0;
      new IntersectionObserver(es => { visible = es[0].isIntersecting; if (visible) t0 = performance.now() - last * 1000; }).observe(c);
      const loop = now => {
        if (visible) { last = (now - t0) / 1000; r.render(story(last + off)); }
        requestAnimationFrame(loop);
      };
      requestAnimationFrame(loop);
    }
  }
  window.LAB3D = { story };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
})();
