(function () {
  'use strict';
  var root = document.getElementById('resource-widget-builder');
  if (!root) return;
  var code = document.getElementById('widget-code'), open = document.getElementById('widget-open');
  var preview = document.getElementById('widget-preview'), copy = document.getElementById('widget-copy');
  var hint = document.getElementById('widget-hint'), calendar = document.getElementById('widget-calendar');
  function update() {
    var ids = Array.from(root.querySelectorAll('input[name="resource"]:checked')).map(function (el) { return el.value; });
    if (!ids.length || ids.length > 30) {
      code.value = ''; copy.disabled = true; open.classList.add('disabled'); open.removeAttribute('href');
      preview.classList.add('d-none'); preview.removeAttribute('src');
      hint.textContent = ids.length ? 'Bitte höchstens 30 Ressourcen auswählen.' : 'Bitte mindestens eine Ressource auswählen.';
      return;
    }
    var url = new URL('/r-embed/widget', root.dataset.base || window.location.origin);
    url.searchParams.set('resources', ids.join(',')); url.searchParams.set('calendar', calendar.checked ? '1' : '0');
    var frame = document.createElement('iframe'); frame.src = url.href; frame.title = 'Ressource buchen';
    frame.style.width = '100%'; frame.style.height = '720px'; frame.style.border = '0'; frame.loading = 'lazy';
    code.value = frame.outerHTML; open.href = url.href; open.classList.remove('disabled'); copy.disabled = false;
    preview.src = url.href; preview.classList.remove('d-none'); hint.textContent = 'Der Code kann in Ihre Website eingefügt werden.';
  }
  root.addEventListener('change', update);
  copy.addEventListener('click', async function () {
    try { await navigator.clipboard.writeText(code.value); hint.textContent = 'Einbettungscode kopiert.'; }
    catch (_) { code.focus(); code.select(); hint.textContent = 'Bitte den markierten Code kopieren.'; }
  });
  update();
})();
