// Interfața în rusă: textele puse de JavaScript după încărcarea paginii (3D, încărcare fișiere, înregistrare vocală)
(() => {
  const D = window.RU || {};
  const P = [
    [/^Se încarcă (\d+)% · (.+)$/, m => `Загрузка ${m[1]}% · ${m[2]}`],
    [/^(.+) \((\d+)\/(\d+)\)$/, m => D[m[1]] ? `${D[m[1]]} (${m[2]}/${m[3]})` : null],
    [/^Nu s-a putut încărca fișierul (.+)\. Verifică internetul și încearcă din nou\.$/, m => `Не удалось загрузить файл ${m[1]}. Проверьте интернет и попробуйте снова.`],
  ];
  const tr = s => {
    const t = s.trim(); if (!t) return null;
    if (D[t]) return s.replace(t, D[t]);
    for (const [rx, fn] of P) { const m = t.match(rx); if (m) { const r = fn(m); if (r) return s.replace(t, r); } }
    return null;
  };
  const skip = n => n.parentElement && n.parentElement.closest('script,style,textarea,pre,.msg,.comment');
  const walk = root => {
    const it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let n; const todo = [];
    while ((n = it.nextNode())) if (!skip(n)) todo.push(n);
    todo.forEach(n => { const r = tr(n.nodeValue); if (r !== null && r !== n.nodeValue) n.nodeValue = r; });
    if (root.querySelectorAll) root.querySelectorAll('[placeholder],[title]').forEach(el => {
      ['placeholder', 'title'].forEach(a => { const v = el.getAttribute(a); const r = v && tr(v); if (r && r !== v) el.setAttribute(a, r); });
    });
  };
  const origAlert = window.alert, origConfirm = window.confirm;
  window.alert = m => origAlert(tr(String(m)) || m);
  window.confirm = m => origConfirm(tr(String(m)) || m);
  walk(document.body);
  new MutationObserver(ms => ms.forEach(m => {
    if (m.type === 'characterData') { const r = tr(m.target.nodeValue); if (r !== null && r !== m.target.nodeValue && !skip(m.target)) m.target.nodeValue = r; }
    m.addedNodes.forEach(n => { if (n.nodeType === 1) walk(n); else if (n.nodeType === 3 && !skip(n)) { const r = tr(n.nodeValue); if (r !== null && r !== n.nodeValue) n.nodeValue = r; } });
  })).observe(document.body, { childList: true, subtree: true, characterData: true });
})();
