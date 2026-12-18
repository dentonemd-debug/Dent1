// Meniu glisant (telefon)
(() => {
  const hb = document.querySelector('[data-nav-open]');
  if (!hb) return;
  const set = on => { document.body.classList.toggle('nav-open', on); hb.setAttribute('aria-expanded', on ? 'true' : 'false'); };
  hb.addEventListener('click', () => set(true));
  document.querySelectorAll('[data-nav-close]').forEach(el => el.addEventListener('click', () => set(false)));
  document.querySelectorAll('#sidenav a').forEach(a => a.addEventListener('click', () => set(false)));
  document.addEventListener('keydown', e => { if (e.key === 'Escape') set(false); });
  window.addEventListener('pageshow', () => set(false));
})();

// Rânduri de tabel clicabile
document.querySelectorAll('tr[data-href]').forEach(tr => {
  tr.addEventListener('click', e => { if (!e.target.closest('a,button,form')) location.href = tr.dataset.href; });
});

// Zone drag & drop pentru încărcare + lipire (Ctrl+V) din folderul calculatorului
const dropZones = [...document.querySelectorAll('[data-drop]')];
let activeZone = null;
const addFiles = (zone, files) => {
  const input = zone.querySelector('input[type=file]');
  const dt = new DataTransfer();
  const seen = new Set();
  [...input.files, ...files].forEach(f => {
    const k = f.name + '|' + f.size;
    if (!seen.has(k) && f.size > 0) { seen.add(k); dt.items.add(f); }
  });
  input.files = dt.files;
  input.dispatchEvent(new Event('change'));
  zone.classList.add('over'); setTimeout(() => zone.classList.remove('over'), 400);
};
dropZones.forEach(zone => {
  const input = zone.querySelector('input[type=file]');
  const list = zone.querySelector('.files');
  const show = () => {
    const names = [...input.files].map(f => `${f.name} (${(f.size / 1048576).toFixed(1)} MB)`);
    list.textContent = names.length ? names.join(' · ') : '';
  };
  ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.remove('over'); }));
  zone.addEventListener('drop', e => addFiles(zone, e.dataTransfer.files));
  zone.addEventListener('mouseenter', () => { activeZone = zone; });
  input.addEventListener('change', show);
  if (!zone.querySelector('.paste-hint')) {
    const h = document.createElement('div');
    h.className = 'paste-hint';
    h.textContent = 'sau copiază din folder și lipește cu Ctrl+V';
    list.before(h);
  }
});
if (dropZones.length) document.addEventListener('paste', e => {
  const files = [...(e.clipboardData?.files || [])];
  if (!files.length) return;               // text obișnuit: lipire normală
  e.preventDefault();
  const visible = z => { const r = z.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight && r.height > 0; };
  const zone = (activeZone && visible(activeZone)) ? activeZone : (dropZones.find(visible) || dropZones[0]);
  addFiles(zone, files);
  zone.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
});

// Confirmare înainte de acțiuni ireversibile
document.querySelectorAll('form[data-confirm]').forEach(f => {
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
});

// "Cer corecturi" cere un comentariu
document.querySelectorAll('[data-need-note]').forEach(btn => {
  btn.addEventListener('click', e => {
    const note = btn.form.querySelector('[name=note]');
    if (!note.value.trim()) { e.preventDefault(); note.focus(); note.placeholder = 'Descrie ce trebuie corectat…'; }
  });
});

// Calcul automat preț (admin)
const priceSel = document.querySelector('[data-price-src]');
if (priceSel) {
  const qty = document.querySelector('[data-qty]'), total = document.querySelector('[data-total]');
  const variant = document.querySelector('[data-variant-sel]'), cur = document.querySelector('[data-cur-sel]');
  const recalc = () => {
    const o = priceSel.selectedOptions[0];
    if (!o || !o.value) return;
    const stl = parseFloat(o.dataset.price || '0'), cad = o.dataset.cad === '' ? null : parseFloat(o.dataset.cad);
    const p = variant && variant.value === 'cad' && cad !== null ? cad : stl;
    if (cur && o.dataset.cur) cur.value = o.dataset.cur;
    total.value = (p * (parseInt(qty.value) || 1)).toFixed(2);
  };
  [priceSel, variant].forEach(el => el && el.addEventListener('change', recalc));
  qty.addEventListener('input', recalc);
}

// Formularul de caz nou: arată alegerea STL/CAD doar pentru lucrările care au ambele prețuri
const wtSel = document.querySelector('[data-wt]');
if (wtSel) {
  const box = document.querySelector('[data-variant]');
  const sync = () => { box.hidden = !(wtSel.selectedOptions[0] && wtSel.selectedOptions[0].dataset.cad === '1'); };
  wtSel.addEventListener('change', sync); sync();
}

// Indicator de încărcare la formulare cu fișiere mari
document.querySelectorAll('form[enctype="multipart/form-data"]').forEach(f => {
  f.addEventListener('submit', () => {
    const b = f.querySelector('button.primary');
    if (b) { b.disabled = true; b.textContent = 'Se încarcă…'; }
  });
});

// Tab-uri în cardul „Vizualizare 3D”
document.querySelectorAll('[data-tab]').forEach(btn => {
  btn.addEventListener('click', () => {
    const card = btn.closest('.card');
    card.querySelectorAll('[data-tab]').forEach(b => b.classList.toggle('on', b === btn));
    card.querySelectorAll('[data-pane]').forEach(p => { p.hidden = p.dataset.pane !== btn.dataset.tab; });
    if (btn.dataset.tab === 'dicom') document.getElementById('dicom')?.dispatchEvent(new Event('dicom:show'));
    window.dispatchEvent(new Event('resize'));
  });
});

// Fișa de comandă: mai multe lucrări pe același pacient, fiecare cu dinții și culoarea ei
const order = document.querySelector('[data-order]');
if (order) {
  const COLORS = JSON.parse(order.dataset.colors);
  const hidden = order.querySelector('[data-items]'), list = order.querySelector('[data-item-list]');
  const tpl = order.querySelector('[data-item-tpl]');
  const btns = [...order.querySelectorAll('[data-odo] button')];
  const ORDER = btns.map(b => b.dataset.t);
  let items = [], active = 0;
  try { items = JSON.parse(hidden.value || '[]'); } catch (e) { items = []; }
  if (!items.length) items = [{ work_type_id: '', variant: 'cad', qty: 1, teeth: [] }];

  const NOODO = !!order.querySelector('[data-no-odo]');   // 1LAB CAM: fără schemă dentară, doar cantitatea
  const render = () => {
    list.innerHTML = '';
    items.forEach((it, i) => {
      const el = tpl.content.firstElementChild.cloneNode(true);
      const color = COLORS[i % COLORS.length];
      el.style.setProperty('--c', color);
      el.classList.toggle('on', i === active);
      const sel = el.querySelector('[data-f=work_type_id]'), vr = el.querySelector('[data-f=variant]'), qt = el.querySelector('[data-f=qty]');
      sel.value = it.work_type_id; vr.value = it.variant || 'cad';
      const o = sel.selectedOptions[0];
      vr.hidden = !(o && o.dataset.cad === '1');
      const auto = o && ['element', 'dinte'].includes(o.dataset.unit) && it.teeth.length;
      if (auto) it.qty = it.teeth.length;
      qt.value = it.qty || 1; qt.readOnly = !!auto; qt.title = auto ? 'Calculată după dinții marcați' : 'Cantitate';
      const plat = o && /platform/i.test(o.dataset.unit || '');
      el.querySelector('.item-unit').textContent = plat ? 'platforme' : (NOODO && o && o.value ? (o.dataset.unit || '') : '');
      if (NOODO) el.querySelector('.item-teeth').hidden = true;
      if (plat) qt.title = 'Câte platforme (implanturi) are bara';
      const tt = ORDER.filter(t => it.teeth.includes(t));
      el.querySelector('.item-teeth').textContent = tt.length ? 'Dinți: ' + tt.join(', ') : (i === active ? 'Atinge dinții pe schemă ↓' : 'Fără dinți marcați');
      el.querySelector('.item-del').hidden = items.length === 1;
      el.addEventListener('click', e => { if (active !== i && !e.target.closest('select,input,.item-del')) { active = i; render(); } });
      sel.addEventListener('focus', () => { if (active !== i) { active = i; paint(); markActive(); } });
      sel.addEventListener('change', () => { it.work_type_id = sel.value; active = i; render(); });
      vr.addEventListener('change', () => { it.variant = vr.value; save(); });
      qt.addEventListener('input', () => { it.qty = parseInt(qt.value) || 1; save(); });
      el.querySelector('.item-del').addEventListener('click', () => { items.splice(i, 1); active = Math.max(0, Math.min(active, items.length - 1)); render(); });
      list.appendChild(el);
    });
    paint(); save();
    if (window.renderShades) window.renderShades();
  };
  const markActive = () => [...list.children].forEach((el, i) => el.classList.toggle('on', i === active));
  const connIn = order.querySelector('[data-conns]'), cxs = [...order.querySelectorAll('[data-cx]')];
  const conns = new Set((connIn.value || '').split(',').map(s => s.trim()).filter(Boolean));
  const marked = t => items.some(it => it.teeth.includes(t));
  const paint = () => {
    btns.forEach(b => {
      // un dinte poate avea mai multe lucrări (ex. abutment + coroană): culorile lor, în dungi
      const ix = items.map((it, i) => it.teeth.includes(b.dataset.t) ? i : -1).filter(i => i >= 0);
      const cs = ix.map(i => COLORS[i % COLORS.length]);
      b.style.background = !cs.length ? '' : cs.length === 1 ? cs[0]
        : 'linear-gradient(135deg,' + cs.map((c, k) => c + ' ' + (k * 100 / cs.length) + '% ' + ((k + 1) * 100 / cs.length) + '%').join(',') + ')';
      b.style.borderColor = ix.includes(active) ? COLORS[active % COLORS.length] : (cs[0] || '');
      b.style.color = cs.length ? '#fff' : '';
      b.title = ix.length > 1 ? ix.length + ' lucrări pe dintele ' + b.dataset.t : '';
    });
    cxs.forEach(c => {
      const [a, b] = c.dataset.cx.split('-'), ok = marked(a) && marked(b);
      c.classList.toggle('na', !ok); c.classList.toggle('on', ok && conns.has(c.dataset.cx));
    });
    try { renderBars(); } catch (e) {}
  };
  cxs.forEach(c => c.addEventListener('click', () => {
    if (c.classList.contains('na')) return;
    conns.has(c.dataset.cx) ? conns.delete(c.dataset.cx) : conns.add(c.dataset.cx); paint(); save();
  }));
  // Bare de unire: una pentru fiecare grup de dinți marcați alăturați („Unește 15–25”)
  const odoEl = order.querySelector('[data-odo]'), rowsEl = odoEl.querySelectorAll('.odo-row');
  const tracks = ['up', 'down'].map((k, i) => {
    const tr = document.createElement('div'); tr.className = 'cbar-track ' + k;
    i === 0 ? odoEl.insertBefore(tr, rowsEl[0]) : odoEl.appendChild(tr); return tr;
  });
  rowsEl[0].classList.add('r-up'); rowsEl[1].classList.add('r-down');
  const ROWS2 = [ORDER.slice(0, 16), ORDER.slice(16)];
  const btnOf = t => btns[ORDER.indexOf(t)];
  const renderBars = () => {
    ROWS2.forEach((r, ri) => {
      const tr = tracks[ri]; tr.innerHTML = '';
      const runs = []; let run = [];
      r.forEach(t => { if (marked(t)) run.push(t); else { if (run.length > 1) runs.push(run); run = []; } });
      if (run.length > 1) runs.push(run);
      tr.classList.toggle('empty', !runs.length);
      runs.forEach(rn => {
        const keys = rn.slice(1).map((t, i) => rn[i] + '-' + t), n = keys.filter(k => conns.has(k)).length;
        const st = n === keys.length ? 'on' : n ? 'part' : 'off', lbl = rn[0] + '–' + rn[rn.length - 1];
        const b = document.createElement('button'); b.type = 'button'; b.className = 'cbar ' + st;
        const a = btnOf(rn[0]), z = btnOf(rn[rn.length - 1]);
        b.style.left = (a.offsetLeft - tr.offsetLeft) + 'px'; b.style.width = (z.offsetLeft + z.offsetWidth - a.offsetLeft) + 'px';
        const short = rn.length < 8;
        b.textContent = st === 'on' ? (short ? '✓ Unite ' + lbl : '✓ Unite ' + lbl + ' · apasă pentru a separa')
          : st === 'part' ? (short ? 'Parțial unite ' + lbl : 'Parțial unite ' + lbl + ' · apasă pentru a uni tot') : 'Unește ' + lbl;
        b.title = st === 'on' ? 'Separă coroanele ' + lbl : 'Unește coroanele ' + lbl;
        b.addEventListener('click', () => { keys.forEach(k => st === 'on' ? conns.delete(k) : conns.add(k)); paint(); save(); });
        tr.appendChild(b);
      });
    });
  };
  window.addEventListener('resize', () => renderBars());
  const save = () => {
    hidden.value = JSON.stringify(items.map(it => ({ ...it, teeth: ORDER.filter(t => it.teeth.includes(t)) })));
    connIn.value = [...conns].filter(k => k.split('-').every(marked)).join(', ');
  };
  // Dinții se marchează doar pentru lucrarea selectată; un dinte poate fi și la altă lucrare (ex. abutment + coroană pe 13)
  const assign = (ts, add) => {
    const it = items[active];
    ts.forEach(t => {
      if (add) { if (!it.teeth.includes(t)) it.teeth.push(t); } else it.teeth = it.teeth.filter(x => x !== t);
    });
    render();
  };
  const ROWS = [ORDER.slice(0, 16), ORDER.slice(16)];
  let anchor = null;
  btns.forEach(b => b.addEventListener('click', e => {
    const t = b.dataset.t, row = ROWS.find(r => r.includes(t));
    if (e.shiftKey && anchor && row.includes(anchor) && anchor !== t) {
      const [i, j] = [row.indexOf(anchor), row.indexOf(t)].sort((x, y) => x - y);
      assign(row.slice(i, j + 1), true);   // Shift + clic: toți dinții dintre cei doi
    } else {
      assign([t], !items[active].teeth.includes(t));
    }
    anchor = t;
  }));
  order.querySelectorAll('[data-arch]').forEach(a => a.addEventListener('click', () => {
    const up = ORDER.filter(t => '12'.includes(t[0])), down = ORDER.filter(t => '34'.includes(t[0]));
    if (a.dataset.arch === 'none') { items[active].teeth = []; render(); }
    else assign(a.dataset.arch === 'up' ? up : down, true);
  }));
  order.querySelector('[data-add-item]').addEventListener('click', () => {
    items.push({ work_type_id: '', variant: 'cad', qty: 1, teeth: [] }); active = items.length - 1; render();
    list.lastElementChild.querySelector('select').focus();
  });
  order.addEventListener('submit', e => {
    if (!items.some(it => it.work_type_id)) { e.preventDefault(); alert('Alege cel puțin un tip de lucrare.'); return; }
    const curs = new Set(items.filter(it => it.work_type_id).map(it => order.querySelector(`[data-item-list] option[value="${it.work_type_id}"]`)?.dataset.cur));
    if (curs.size > 1) { e.preventDefault(); alert('Lucrările dintr-un caz trebuie să fie în aceeași monedă (MDL sau EUR). Fă un caz separat pentru celelalte.'); }
  });
  render();

  const other = order.querySelector('[data-shade-custom]');
  const shadeSync = () => { other.hidden = !order.querySelector('[data-shade-other]').checked; };
  order.querySelectorAll('[name=shade]').forEach(r => r.addEventListener('change', shadeSync)); shadeSync();

  // Culoare: una generală pentru toți dinții; la nevoie, altă culoare pe dinții selectați
  const tsIn = order.querySelector('[data-tooth-shades]'), tsBox = order.querySelector('[data-shade-teeth]');
  const map = order.querySelector('[data-shade-map]'), pick = order.querySelector('[data-shade-pick]');
  const pickCustom = order.querySelector('[data-pick-custom]'), sum = order.querySelector('[data-shade-sum]');
  let tshades = {}; try { tshades = JSON.parse(tsIn.value || '{}'); } catch (e) { tshades = {}; }
  let picked = new Set(), lastPick = null;
  const general = () => {
    const r = order.querySelector('[name=shade]:checked');
    if (!r || !r.value) return '';
    return r.value === '__other' ? other.value.trim() : r.value;
  };
  const allMarked = () => ORDER.filter(marked);
  const isUp = t => '12'.includes(t[0]);
  const itemOf = t => items.findIndex(it => it.teeth.includes(t));
  const shadeSave = () => {
    const keep = {}; allMarked().forEach(t => { if (tshades[t] && tshades[t] !== general()) keep[t] = tshades[t]; });
    tsIn.value = Object.keys(keep).length ? JSON.stringify(keep) : '';
    return keep;
  };
  const summary = keep => {
    const g = general(), ts = allMarked(), by = {};
    ts.forEach(t => { if (keep[t]) (by[keep[t]] = by[keep[t]] || []).push(t); });
    const rest = ts.filter(t => !keep[t]);
    if (!Object.keys(by).length) return g ? `Toți dinții: <b>${g}</b>` : '';
    const parts = rest.length ? [`<b>${g || '—'}</b>: ${rest.join(', ')}`] : [];
    Object.entries(by).forEach(([sh, l]) => parts.push(`<b>${sh}</b>: ${l.join(', ')}`));
    return parts.join(' &nbsp;·&nbsp; ');
  };
  window.renderShades = () => {
    const ts = allMarked();
    picked = new Set([...picked].filter(t => ts.includes(t)));
    tsBox.innerHTML = '';
    map.classList.toggle('empty', !ts.length);
    if (!ts.length) tsBox.innerHTML = '<span class="muted small">Dinții marcați la pasul 2 apar aici.</span>';
    let lastRow = null;
    ts.forEach(t => {
      const row = isUp(t) ? 'up' : 'down';
      if (lastRow && row !== lastRow) tsBox.appendChild(Object.assign(document.createElement('div'), { className: 'shade-break' }));
      lastRow = row;
      const b = document.createElement('button'); b.type = 'button';
      const own = tshades[t] && tshades[t] !== general() ? tshades[t] : '';
      b.className = 'shade-t' + (own ? ' own' : '') + (picked.has(t) ? ' sel' : '');
      b.style.setProperty('--c', COLORS[itemOf(t) % COLORS.length]);
      b.innerHTML = `<b>${t}</b><span>${own || general() || '—'}</span>`;
      b.addEventListener('click', e => {
        if (e.shiftKey && lastPick && isUp(lastPick) === isUp(t)) {
          const r = ts.filter(x => isUp(x) === isUp(t)), i = r.indexOf(lastPick), j = r.indexOf(t);
          r.slice(Math.min(i, j), Math.max(i, j) + 1).forEach(x => picked.add(x));
        } else picked.has(t) ? picked.delete(t) : picked.add(t);
        lastPick = t; renderShades();
      });
      tsBox.appendChild(b);
    });
    pick.hidden = !picked.size;
    order.querySelector('[data-pick-label]').textContent = picked.size === 1 ? 'Dintele ' + [...picked][0] : 'Dinții ' + ts.filter(t => picked.has(t)).join(', ');
    order.querySelector('[data-shade-hint]').textContent = picked.size ? 'Poți selecta mai mulți (Shift = interval).' : 'Un dinte are altă culoare? Apasă pe el.';
    order.querySelector('[data-shade-quick]').hidden = !ts.length;
    const si = order.querySelector('[data-sel-items]'); si.innerHTML = '';
    if (items.filter(it => it.teeth.length).length > 1) items.forEach((it, i) => {
      if (!it.teeth.length) return;
      const o = order.querySelector(`[data-item-tpl]`).content.querySelector(`[data-f=work_type_id] option[value="${it.work_type_id}"]`);
      const a = document.createElement('button'); a.type = 'button'; a.className = 'btn link sel-item';
      a.style.setProperty('--c', COLORS[i % COLORS.length]);
      a.textContent = (o && it.work_type_id ? o.textContent.split('—')[0].trim() : 'lucrarea ' + (i + 1));
      a.addEventListener('click', () => { picked = new Set(it.teeth); renderShades(); });
      si.append(si.childNodes.length ? ' · ' : ' · pe lucrare: ', a);
    });
    const keep = shadeSave(); sum.innerHTML = summary(keep);
    order.querySelector('[data-shade-reset]').hidden = !Object.keys(keep).length;
  };
  const applyPick = sh => {
    picked.forEach(t => { if (sh && sh !== general()) tshades[t] = sh; else delete tshades[t]; });
    picked = new Set(); pickCustom.value = ''; renderShades();
  };
  order.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', () => applyPick(b.dataset.pick)));
  pickCustom.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); if (pickCustom.value.trim()) applyPick(pickCustom.value.trim()); } });
  pickCustom.addEventListener('change', () => { if (pickCustom.value.trim()) applyPick(pickCustom.value.trim()); });
  order.querySelector('[data-pick-cancel]').addEventListener('click', () => { picked = new Set(); renderShades(); });
  order.querySelectorAll('[data-sel]').forEach(a => a.addEventListener('click', () => {
    if (a.dataset.sel === 'reset') { tshades = {}; picked = new Set(); renderShades(); return; }
    picked = new Set(allMarked().filter(t => (a.dataset.sel === 'up') === isUp(t))); renderShades();
  }));
  order.querySelectorAll('[name=shade]').forEach(r => r.addEventListener('change', renderShades));
  other.addEventListener('input', renderShades);
  renderShades();

  // Urgență: cere termen și arată câmpul de motiv
  const urg = order.querySelector('[data-urgent]'), urgBox = order.querySelector('[data-urgent-box]'), due = order.querySelector('[data-due]');
  const urgSync = () => { urgBox.hidden = !urg.checked; due.required = urg.checked; };
  order.querySelectorAll('[name=urgent]').forEach(r => r.addEventListener('change', urgSync)); urgSync();

  const impT = order.querySelector('[data-implant-toggle]'), imp = order.querySelector('[data-implant]');
  const impSync = () => { imp.hidden = !impT.checked; };
  impT.addEventListener('change', impSync); impSync();
  const sys = order.querySelector('[data-imp-sys]'), sysO = order.querySelector('[data-imp-other]');
  const sysSync = () => { sysO.hidden = sys.value !== '__other'; if (!sysO.hidden) sysO.focus(); };
  sys.addEventListener('change', sysSync); sysO.hidden = sys.value !== '__other';
}

// Câmpurile de dată / oră: calendarul (sau lista de ore) se deschide la click oriunde în câmp, nu doar pe iconiță.
document.addEventListener('click', e => {
  const i = e.target.closest && e.target.closest('input[type=date], input[type=time], input[type=datetime-local]');
  if (!i || i.disabled || i.readOnly || typeof i.showPicker !== 'function') return;
  try { i.showPicker(); } catch (_) { /* unele browsere permit doar la iconiță */ }
});

// Mesaje vocale: înregistrare cu microfonul, ascultare, apoi fișierul pleacă odată cu formularul.
document.querySelectorAll('[data-voice]').forEach(box => {
  const $ = s => box.querySelector(s);
  const start = $('[data-voice-start]'), live = $('[data-voice-live]'), done = $('[data-voice-done]');
  const stopB = $('[data-voice-stop]'), del = $('[data-voice-del]'), audio = $('[data-voice-audio]');
  const time = $('[data-voice-time]'), file = $('[data-voice-file]'), err = $('[data-voice-err]');
  const MAX = 5 * 60;  // maxim 5 minute
  let rec = null, chunks = [], t0 = 0, tick = null, stream = null;
  const show = (el, on) => { el.hidden = !on; };
  const fmt = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  const fail = m => { err.textContent = m; show(err, true); show(start, true); show(live, false); };
  if (!navigator.mediaDevices || !window.MediaRecorder) { start.disabled = true; start.title = 'Browserul nu permite înregistrarea'; }
  start.addEventListener('click', async () => {
    show(err, false);
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { return fail('Nu am acces la microfon. Permite microfonul pentru 1lab.md din setările browserului.'); }
    const types = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/webm'];
    const type = types.find(t => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t)) || '';
    rec = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
    chunks = [];
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    rec.onstop = () => {
      clearInterval(tick); stream.getTracks().forEach(t => t.stop());
      const mime = (rec.mimeType || 'audio/webm').split(';')[0];
      const ext = mime.includes('mp4') ? 'm4a' : mime.includes('ogg') ? 'ogg' : 'webm';
      const blob = new Blob(chunks, { type: mime });
      const f = new File([blob], 'mesaj-vocal.' + ext, { type: mime });
      const dt = new DataTransfer(); dt.items.add(f); file.files = dt.files;
      audio.src = URL.createObjectURL(blob);
      show(live, false); show(done, true);
      const ta = box.closest('form') && box.closest('form').querySelector('textarea[name=body]');
      if (ta) ta.required = false;
    };
    rec.start(1000); t0 = Date.now();
    show(start, false); show(live, true); time.textContent = '0:00';
    tick = setInterval(() => { const s = (Date.now() - t0) / 1000; time.textContent = fmt(s); if (s >= MAX) rec.stop(); }, 250);
  });
  stopB.addEventListener('click', () => rec && rec.state !== 'inactive' && rec.stop());
  del.addEventListener('click', () => {
    file.value = ''; audio.removeAttribute('src'); show(done, false); show(start, true);
  });
});

// Filtrul pozelor după etapă (pagina cazului)
document.querySelectorAll('[data-ph-filt]').forEach(bar => {
  const items = [...bar.parentElement.querySelectorAll('.ph-it')];
  bar.querySelectorAll('button').forEach(b => b.addEventListener('click', () => {
    bar.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    items.forEach(it => { it.hidden = !!b.dataset.f && it.dataset.step !== b.dataset.f; });
  }));
});

// Fișiere mari: serverul primește maxim ~4.5 MB pe o cerere, așa că le trimitem în bucăți înainte de formular
(() => {
  const LIMIT = 0, PART = 3 * 1048576;   // toate fișierele trec prin bucăți: progres în % și fără limita de 4.5 MB
  const hex = () => [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
  document.addEventListener('submit', async e => {
    const form = e.target;
    if (e.defaultPrevented || form.dataset.bigDone === '1' || (form.method || '').toLowerCase() !== 'post') return;
    const inputs = [...form.querySelectorAll('input[type=file][name]')].filter(i => i.files && i.files.length && i.name !== 'voice');
    const total = inputs.reduce((s, i) => s + [...i.files].reduce((a, f) => a + f.size, 0), 0);
    if (!inputs.length || total <= LIMIT) return;
    e.preventDefault();
    const tok = form.querySelector('input[name=csrf_token]')?.value || '';
    const btn = e.submitter || form.querySelector('button[type=submit],button:not([type])');
    const label = btn ? btn.textContent : '';
    const setBtn = t => { if (btn) btn.textContent = t; };
    if (btn) btn.disabled = true;
    let sent = 0;
    const show = () => setBtn(`Se încarcă ${Math.round(sent / total * 100)}% · ${(sent / 1048576).toFixed(1)} / ${(total / 1048576).toFixed(1)} MB`);
    // Drumul rapid: browserul pune fișierele direct în stocare (link semnat), câte 3 deodată, fără bucăți prin server.
    // Orice eroare → fișierul respectiv merge pe drumul vechi (bucăți), deci încărcarea nu se pierde.
    async function direct(files) {
      const done = new Map();
      if (!window.BLOB_DIRECT || !files.length) return done;
      const fd = new FormData();
      fd.append('csrf_token', tok);
      fd.append('f', JSON.stringify(files.map(f => ({ name: f.name, size: f.size }))));
      const r = await fetch('/incarcare/semnat', { method: 'POST', body: fd, credentials: 'same-origin' }).catch(() => null);
      const js = r && r.ok ? await r.json().catch(() => null) : null;
      if (!js || !js.ok || !js.files || js.files.length !== files.length) return done;
      const prog = new Map();
      const put = (f, s) => new Promise(res => {
        const x = new XMLHttpRequest();
        x.open('PUT', s.url);
        Object.entries(js.headers || {}).forEach(([k, v]) => x.setRequestHeader(k, v));
        x.upload.onprogress = ev => { prog.set(f, ev.loaded); sent = base + [...prog.values()].reduce((a, b) => a + b, 0); show(); };
        x.onload = () => res(x.status >= 200 && x.status < 300 ? '' : 'HTTP ' + x.status + ' ' + (x.responseText || '').slice(0, 200));
        x.onerror = () => res('rețea / CORS');
        x.ontimeout = () => res('timeout');
        x.send(f);
      });
      const base = sent;
      let next = 0;
      const errs = [];
      await Promise.all(Array.from({ length: Math.min(3, files.length) }, async () => {
        while (next < files.length) {
          const k = next++, f = files[k], s = js.files[k];
          let err = await put(f, s);
          if (err && !/^HTTP 4/.test(err)) err = await put(f, s);   // o a doua încercare la erori de rețea
          if (err) { errs.push(f.name + ': ' + err); prog.set(f, 0); } else { prog.set(f, f.size); done.set(f, s.id); }
        }
      }));
      sent = base + [...prog.values()].reduce((a, b) => a + b, 0);
      if (errs.length) {
        const lf = new FormData(); lf.append('csrf_token', tok); lf.append('m', errs.join(' | '));
        fetch('/incarcare/jurnal', { method: 'POST', body: lf, credentials: 'same-origin' }).catch(() => {});
      }
      return done;
    }
    try {
      for (const input of inputs) {
        const metas = [], direct_ = [];
        const ok = input.name === 'files' ? await direct([...input.files]) : new Map();
        for (const [f, id] of ok) direct_.push({ id, name: f.name, size: f.size });
        if (direct_.length) {
          const hd = document.createElement('input');
          hd.type = 'hidden'; hd.name = input.name + '__direct'; hd.value = JSON.stringify(direct_);
          form.append(hd);
        }
        for (const f of input.files) {
          if (ok.has(f)) continue;
          const t = hex(), n = Math.max(1, Math.ceil(f.size / PART));
          for (let i = 0; i < n; i++) {
            const fd = new FormData();
            fd.append('csrf_token', tok); fd.append('t', t); fd.append('i', i);
            fd.append('b', f.slice(i * PART, (i + 1) * PART), 'part');
            let ok = false, why = '';
            for (let tries = 0; tries < 3 && !ok; tries++) {
              const r = await fetch('/incarcare/bucata', { method: 'POST', body: fd, credentials: 'same-origin' }).catch(() => null);
              ok = !!(r && r.ok);
              if (!ok) { why = r ? ((await r.json().catch(() => ({}))).err || ('eroare ' + r.status)) : 'fără conexiune'; await new Promise(res => setTimeout(res, 800)); }
            }
            if (!ok) throw new Error(f.name + ' (' + why + ')');
            sent += Math.min(PART, f.size - i * PART);
            show();
          }
          metas.push({ t, n, name: f.name, size: f.size });
        }
        const hid = document.createElement('input');
        hid.type = 'hidden'; hid.name = input.name + '__big'; hid.value = JSON.stringify(metas);
        form.append(hid);
        input.value = '';
        input.disabled = true;   // fișierele nu mai pleacă a doua oară
      }
      setBtn('Se salvează…');
      form.dataset.bigDone = '1';
      if (btn) btn.disabled = false;
      form.requestSubmit ? form.requestSubmit(btn && btn.form === form ? btn : undefined) : form.submit();
    } catch (err) {
      alert('Nu s-a putut încărca fișierul ' + err.message + '. Verifică internetul și încearcă din nou.');
      if (btn) { btn.disabled = false; btn.textContent = label; }
    }
  });
})();

// Numele pacientului: prima literă din fiecare cuvânt cu majusculă („andrei anton” → „Andrei Anton”)
document.querySelectorAll('[data-namecase]').forEach(i => i.addEventListener('blur', () => {
  i.value = i.value.trim().replace(/(^|[\s-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase());
}));

// Telefon: tabelele de administrare devin carduri (eticheta coloanei lângă fiecare valoare);
// tabelele foarte late se derulează orizontal, cu un semn că mai sunt coloane.
(() => {
  document.querySelectorAll('table.m-cards').forEach(t => {
    const hs = [...t.querySelectorAll('thead th')].map(th => th.innerText.trim());
    t.querySelectorAll('tbody tr').forEach(tr => {
      let i = 0, titled = false;
      [...tr.children].forEach(td => {
        const span = +td.getAttribute('colspan') || 1;
        const h = span === 1 ? hs[i] : '';
        if (h && !td.hasAttribute('data-l')) {
          const plain = !td.querySelector('input:not([type=hidden]),select,textarea,button');
          if (!titled && plain) { td.classList.add('m-title'); titled = true; }
          else { td.setAttribute('data-l', h); }
          const w = document.createElement('div'); w.className = 'mc-v';
          while (td.firstChild) w.appendChild(td.firstChild);
          td.appendChild(w);
        }
        i += span;
      });
    });
  });
  const mq = matchMedia('(max-width:700px)');
  document.querySelectorAll('table.m-scroll').forEach(t => {
    const wrap = document.createElement('div'); wrap.className = 'm-scrollwrap';
    t.parentNode.insertBefore(wrap, t); wrap.appendChild(t);
    const hint = document.createElement('div'); hint.className = 'm-scrollhint'; hint.textContent = '↔ Trage tabelul spre stânga ca să vezi toate coloanele';
    wrap.parentNode.insertBefore(hint, wrap);
    const upd = () => { hint.hidden = !(mq.matches && wrap.scrollWidth > wrap.clientWidth + 4); };
    upd(); addEventListener('resize', upd);
    wrap.addEventListener('scroll', () => wrap.classList.toggle('scrolled', wrap.scrollLeft > 4), { passive: true });
  });
})();

// Un formular trimis nu se mai trimite a doua oară dacă se apasă iar butonul cât încă se încarcă pagina
// (internet lent → clicuri repetate → comenzi dublate).
(() => {
  document.addEventListener('submit', e => {
    const f = e.target;
    if (!(f instanceof HTMLFormElement) || (f.getAttribute('method') || 'get').toLowerCase() !== 'post' || f.hasAttribute('data-multi') || f.target) return;
    if (f.dataset.sent === '1') { e.preventDefault(); e.stopImmediatePropagation(); return; }
    setTimeout(() => {
      if (e.defaultPrevented) return;            // altcineva (confirmare, încărcare pe bucăți) a oprit trimiterea
      f.dataset.sent = '1';
      f.querySelectorAll('button[type=submit],button:not([type]),input[type=submit]').forEach(b => b.classList.add('busy'));
      setTimeout(() => { delete f.dataset.sent; f.querySelectorAll('.busy').forEach(b => b.classList.remove('busy')); }, 30000);
    }, 0);
  }, true);
  addEventListener('pageshow', () => document.querySelectorAll('form[data-sent]').forEach(f => { delete f.dataset.sent; f.querySelectorAll('.busy').forEach(b => b.classList.remove('busy')); }));
})();
