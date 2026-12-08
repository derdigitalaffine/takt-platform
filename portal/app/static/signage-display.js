(() => {
  'use strict';
  function updateClock() {
    const now = new Date();
    const label = new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Berlin' }).format(now);
    const date = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Berlin' }).format(now);
    document.querySelectorAll('[data-sg-time]').forEach(el => { el.textContent = label; });
    document.querySelectorAll('[data-sg-date]').forEach(el => { el.textContent = date; });
  }
  // Index labels, not route instructions. Support both German spellings
  // (Müller / Mueller) as well as keyboards without umlauts (Muller).
  function normalize(value, transliterate = false) {
    value = value.normalize('NFC').toLocaleLowerCase('de-DE').replace(/ß/g, 'ss');
    if (transliterate) value = value.replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue');
    return value.normalize('NFD').replace(/\p{M}/gu, '')
      .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }
  const filters = [];
  let lastInteraction = Date.now();
  function interact() { lastInteraction = Date.now(); }
  for (const event of ['pointerdown', 'keydown', 'input']) {
    document.addEventListener(event, interact, { passive: true });
  }
  // Visitors should not inherit the previous visitor's search and open routes.
  setInterval(() => {
    if (Date.now() - lastInteraction < 90000) return;
    let changed = false;
    filters.forEach(reset => { if (reset()) changed = true; });
    document.querySelectorAll('.sd-route-details[open]').forEach(el => { el.open = false; changed = true; });
    if (changed) window.scrollTo(0, 0);
  }, 5000);

  document.querySelectorAll('[data-sg-search]').forEach(input => {
    const section = input.closest('section');
    const box = input.closest('.sd-search-box');
    if (!section || !box) return;
    const entries = [...section.querySelectorAll('[data-sg-entry]')];
    const index = entries.map(entry => {
      const labels = [...entry.querySelectorAll('[data-sg-index]')].map(el => el.textContent);
      const room = entry.dataset.sgRoom || '';
      const value = labels.join(' ') + (room ? ' Raum Zimmer ' + room : '');
      return [normalize(value), normalize(value, true), normalize(room).replaceAll(' ', ''),
        normalize(room, true).replaceAll(' ', '')];
    });
    const status = box.querySelector('[data-sg-search-status]');
    const clear = box.querySelector('[data-sg-clear]');
    function filter() {
      const plain = normalize(input.value).split(' ').filter(Boolean);
      const alternate = normalize(input.value, true).split(' ');
      let count = 0;
      entries.forEach((entry, i) => {
        const match = plain.every((term, j) => index[i].some(
          value => value.includes(term) || value.includes(alternate[j])
        ));
        entry.hidden = !match;
        if (match) count++;
      });
      clear.hidden = !input.value;
      status.textContent = plain.length
        ? (count === 0 ? 'Keine Treffer. Versuche es mit einem Namen oder einer Raumnummer.'
          : count === 1 ? '1 Treffer' : count + ' Treffer')
        : '';
    }
    function clearSearch() {
      input.value = '';
      filter();
    }
    input.addEventListener('input', filter);
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape' && input.value) { event.preventDefault(); clearSearch(); }
    });
    clear.addEventListener('click', () => { input.focus(); clearSearch(); });
    filters.push(() => {
      const active = document.activeElement;
      const used = Boolean(input.value) || active === input || active === clear;
      if (active === input || active === clear) active.blur();
      if (input.value) clearSearch();
      return used;
    });
  });
  // Compare only the server-rendered projection; exclude continuously ticking fields.
  function projection(doc) {
    const stage = doc.querySelector('.sd-stage');
    if (!stage) return null;
    const clone = stage.cloneNode(true);
    clone.querySelectorAll('.sd-search-status').forEach(el => el.remove());
    clone.querySelectorAll('[data-sg-time], [data-sg-date]').forEach(el => { el.textContent = ''; });
    return [doc.body.className, doc.body.getAttribute('style'), doc.title, clone.outerHTML].join('\n');
  }
  const initialProjection = projection(document);
  updateClock();
  setInterval(updateClock, 15000);
  // A kiosk must not pass stale room occupancy or special-operation directions
  // off as current after losing the connection. Probe a same-origin, verified
  // display document before reloading; never cache protected display content.
  const refreshSeconds = Number(document.body.dataset.sgAutoRefresh || 0);
  const staleOverlay = document.querySelector('[data-sg-stale]');
  if (refreshSeconds > 0 && staleOverlay) {
    document.body.dataset.sgLastVerified = String(Date.now());
    let checking = false;
    function showStale() {
      staleOverlay.hidden = false;
    }
    async function refresh() {
      if (checking) return;
      checking = true;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 8000);
      try {
        const response = await fetch(window.location.href, {
          cache: 'no-store', credentials: 'same-origin', redirect: 'manual',
          headers: { Accept: 'text/html' }, signal: controller.signal
        });
        if (!response.ok || response.type === 'opaqueredirect'
            || response.headers.get('X-TAKT-Signage') !== 'display') {
          showStale();
          return;
        }
        const incoming = new DOMParser().parseFromString(await response.text(), 'text/html');
        const nextProjection = projection(incoming);
        if (nextProjection === null) { showStale(); return; }
        document.body.dataset.sgLastVerified = String(Date.now());
        // Re-authorize on every probe but only reload when content changes.
        // Stale data is masked until a fresh, authorized response arrives.
        if (nextProjection !== initialProjection || !staleOverlay.hidden) window.location.reload();
      } catch (_) {
        showStale();
      } finally {
        clearTimeout(timeout);
        checking = false;
      }
    }
    const cadence = Math.max(15, Math.min(180, refreshSeconds)) * 1000;
    setInterval(refresh, cadence);
    window.addEventListener('offline', showStale);
    window.addEventListener('online', refresh);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) refresh();
    });
    if (navigator.onLine === false) showStale();
  }
  const pages = Array.from(document.querySelectorAll('[data-sg-target-page]'));
  const pageCount = document.querySelector('[data-sg-page-count]');
  if (pages.length > 1 && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const start = Date.now();
    function showPage() {
      const index = Math.floor((Date.now() - start) / 15000) % pages.length;
      pages.forEach((page, i) => { page.hidden = i !== index; });
      if (pageCount) pageCount.textContent = (index + 1) + ' / ' + pages.length;
    }
    showPage();
    setInterval(showPage, 1000);
  }
  const special = document.querySelector('[data-sg-special-until]');
  if (special) {
    const expiresAt = Date.parse(special.dataset.sgSpecialUntil);
    const fallback = document.querySelector('[data-sg-expired]');
    function hideExpired() {
      if (Date.now() < expiresAt) return;
      special.hidden = true;
      if (fallback) fallback.hidden = false;
    }
    hideExpired();
    setInterval(hideExpired, 1000);
  }
})();
