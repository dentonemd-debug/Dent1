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
