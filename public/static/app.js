// Rânduri de tabel clicabile
document.querySelectorAll('tr[data-href]').forEach(tr => {
  tr.addEventListener('click', e => { if (!e.target.closest('a,button,form')) location.href = tr.dataset.href; });
});

// Zone drag & drop pentru încărcare
document.querySelectorAll('[data-drop]').forEach(zone => {
  const input = zone.querySelector('input[type=file]');
  const list = zone.querySelector('.files');
  const show = () => {
    const names = [...input.files].map(f => `${f.name} (${(f.size / 1048576).toFixed(1)} MB)`);
    list.textContent = names.length ? names.join(' · ') : '';
  };
  ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.remove('over'); }));
  zone.addEventListener('drop', e => { input.files = e.dataTransfer.files; show(); });
  input.addEventListener('change', show);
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
      const i = items.findIndex(it => it.teeth.includes(b.dataset.t));
      b.style.background = i >= 0 ? COLORS[i % COLORS.length] : ''; b.style.borderColor = i >= 0 ? COLORS[i % COLORS.length] : '';
      b.style.color = i >= 0 ? '#fff' : '';
    });
    cxs.forEach(c => {
      const [a, b] = c.dataset.cx.split('-'), ok = marked(a) && marked(b);
      c.classList.toggle('na', !ok); c.classList.toggle('on', ok && conns.has(c.dataset.cx));
    });
  };
  cxs.forEach(c => c.addEventListener('click', () => {
    if (c.classList.contains('na')) return;
    conns.has(c.dataset.cx) ? conns.delete(c.dataset.cx) : conns.add(c.dataset.cx); paint(); save();
  }));
  order.querySelectorAll('[data-join]').forEach(bt => bt.addEventListener('click', () => {
    cxs.forEach(c => { if (!c.classList.contains('na')) bt.dataset.join === 'all' ? conns.add(c.dataset.cx) : conns.delete(c.dataset.cx); });
    paint(); save();
  }));
  const save = () => {
    hidden.value = JSON.stringify(items.map(it => ({ ...it, teeth: ORDER.filter(t => it.teeth.includes(t)) })));
    connIn.value = [...conns].filter(k => k.split('-').every(marked)).join(', ');
  };
  const assign = (ts, add) => {
    const it = items[active];
    ts.forEach(t => {
      items.forEach(o => { if (o !== it) o.teeth = o.teeth.filter(x => x !== t); });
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

  // Culoare pe fiecare dinte
  const mix = order.querySelector('[data-shade-mix]'), panel = order.querySelector('[data-shade-panel]');
  const tsIn = order.querySelector('[data-tooth-shades]'), tsBox = order.querySelector('[data-shade-teeth]');
  let tshades = {}; try { tshades = JSON.parse(tsIn.value || '{}'); } catch (e) { tshades = {}; }
  const general = () => {
    const r = order.querySelector('[name=shade]:checked');
    if (!r || !r.value) return '';
    return r.value === '__other' ? other.value.trim() : r.value;
  };
  const bCustom = order.querySelector('[data-brush-custom]');
  const curShade = () => {
    if (bCustom.value.trim()) return bCustom.value.trim();
    const r = order.querySelector('[data-brush]:checked'); return r ? r.value : '';
  };
  order.querySelectorAll('[data-brush]').forEach(r => r.addEventListener('change', () => { bCustom.value = ''; }));
  const allMarked = () => ORDER.filter(marked);
  const shadeSave = () => {
    const keep = {}; if (mix.checked) allMarked().forEach(t => { if (tshades[t]) keep[t] = tshades[t]; });
    tsIn.value = Object.keys(keep).length ? JSON.stringify(keep) : '';
  };
  window.renderShades = () => {
    panel.hidden = !mix.checked;
    tsBox.innerHTML = '';
    const ts = allMarked();
    if (!ts.length) tsBox.innerHTML = '<span class="muted small">Marchează întâi dinții la pasul 2.</span>';
    let lastRow = null;
    ts.forEach(t => {
      const row = '12'.includes(t[0]) ? 'up' : 'down';
      if (lastRow && row !== lastRow) tsBox.appendChild(Object.assign(document.createElement('div'), { className: 'shade-break' }));
      lastRow = row;
      const b = document.createElement('button'); b.type = 'button';
      const own = tshades[t];
      b.className = 'shade-t' + (own ? ' own' : '');
      b.innerHTML = `<b>${t}</b><span>${own || general() || '—'}</span>`;
      b.addEventListener('click', () => {
        const sh = curShade(); if (!sh) { alert('Alege întâi o culoare din pensulă.'); return; }
        tshades[t] = tshades[t] === sh ? undefined : sh; if (!tshades[t]) delete tshades[t];
        renderShades(); shadeSave();
      });
      tsBox.appendChild(b);
    });
    shadeSave();
  };
  order.querySelectorAll('[data-shade-arch]').forEach(a => a.addEventListener('click', () => {
    const k = a.dataset.shadeArch;
    if (k === 'none') tshades = {};
    else { const sh = curShade(); if (!sh) { alert('Alege întâi o culoare din pensulă.'); return; }
      allMarked().filter(t => (k === 'up') === '12'.includes(t[0])).forEach(t => { tshades[t] = sh; }); }
    renderShades();
  }));
  mix.addEventListener('change', renderShades);
  order.querySelectorAll('[name=shade]').forEach(r => r.addEventListener('change', renderShades));
  other.addEventListener('input', renderShades);
  renderShades();

  const impT = order.querySelector('[data-implant-toggle]'), imp = order.querySelector('[data-implant]');
  const impSync = () => { imp.hidden = !impT.checked; };
  impT.addEventListener('change', impSync); impSync();
  const sys = order.querySelector('[data-imp-sys]'), sysO = order.querySelector('[data-imp-other]');
  const sysSync = () => { sysO.hidden = sys.value !== '__other'; if (!sysO.hidden) sysO.focus(); };
  sys.addEventListener('change', sysSync); sysO.hidden = sys.value !== '__other';
}
