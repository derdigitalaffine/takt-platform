(() => {
  'use strict';
  function updateClock() {
    const now = new Date();
    const label = new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Berlin' }).format(now);
    const date = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Berlin' }).format(now);
    document.querySelectorAll('[data-sg-time]').forEach(el => { el.textContent = label; });
    document.querySelectorAll('[data-sg-date]').forEach(el => { el.textContent = date; });
  }
  // Match German spelling variants and independent terms, regardless of order.
  function normalize(value) {
    return value.toLocaleLowerCase('de-DE').replace(/ä/g, 'ae').replace(/ö/g, 'oe')
      .replace(/ü/g, 'ue').replace(/ß/g, 'ss').normalize('NFD').replace(/[\u0300-\u036f]/g, '');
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
    filters.forEach(reset => reset());
    document.querySelectorAll('.sd-route-details[open]').forEach(el => { el.open = false; });
  }, 5000);

  document.querySelectorAll('[data-sg-search]').forEach(input => {
    const section = input.closest('section');
    if (!section) return;
    const entries = [...section.querySelectorAll('[data-sg-entry]')];
    const index = entries.map(entry => normalize(entry.textContent));
    const status = document.createElement('p');
    status.className = 'sd-search-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    input.parentElement.insertAdjacentElement('afterend', status);
    function filter() {
      const query = normalize(input.value).trim().split(/\s+/).filter(Boolean);
      let count = 0;
      entries.forEach((entry, i) => {
        const match = query.every(term => index[i].includes(term));
        entry.hidden = !match;
        if (match) count++;
      });
      status.textContent = query.length ? (count ? count + ' Treffer' : 'Keine Treffer – bitte Suchbegriff ändern') : '';
    }
    input.addEventListener('input', filter);
    input.addEventListener('keydown', event => { if (event.key === 'Escape') { input.value = ''; filter(); } });
    filters.push(() => { if (input.value) { input.value = ''; filter(); } });
  });
  // Compare only the server-rendered projection; exclude continuously ticking fields.
  function projection(doc) {
    const stage = doc.querySelector('.sd-stage');
    if (!stage) return null;
    const clone = stage.cloneNode(true);
    clone.querySelectorAll('.sd-search-status').forEach(el => el.remove());
    clone.querySelectorAll('[data-sg-time], [data-sg-date]').forEach(el => { el.textContent = ''; });
    clone.querySelectorAll('[data-sg-special-until]').forEach(el => { el.dataset.sgSpecialUntil = ''; });
    return [doc.body.className, doc.body.getAttribute('style'), doc.title, clone.outerHTML].join('\n');
  }
  const initialProjection = projection(document);
  updateClock();
  setInterval(updateClock, 15000);
  // A kiosk must not pass stale room occupancy or special-operation directions
  // off as current after losing the connection. Probe a same-origin, verified
  // display document before reloading; never cache protected display content.
  const special = document.querySelector('[data-sg-special-until]');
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
        if (nextProjection !== initialProjection || !staleOverlay.hidden || special?.hidden) {
          window.location.reload();
        } else if (special) {
          // A fresh time limit alone must not restart the rotation.
          special.dataset.sgSpecialUntil = incoming.querySelector('[data-sg-special-until]').dataset.sgSpecialUntil;
        }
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
  // Keep the server-rendered, non-JS fallback intact until we can measure
  // the actual display. Build each page without splitting floors or cards.
  const directory = document.querySelector('.sd-target-pages');
  const stage = directory?.closest('.sd-stage');
  const pageCount = stage?.querySelector('[data-sg-page-count]');
  const counterOnlyFooter = pageCount?.closest('[data-sg-pagination-only]');
  const groups = new Map();
  let pages = [];
  let activePage = 0;
  let pageTimer;
  let resizeTimer;
  const rowsIn = page => page.querySelector('.sd-target-rows, .sd-targets');
  directory?.querySelectorAll('[data-sg-target-page]').forEach(page => {
    const key = page.dataset.sgTargetGroup ?? page;
    const list = rowsIn(page);
    if (!list) return;
    if (!groups.has(key)) {
      const frame = page.cloneNode(false);
      const heading = page.querySelector('.sd-floor-bar, .sd-scope-line');
      if (heading) frame.append(heading.cloneNode(true));
      const table = page.querySelector('.sd-target-table');
      if (table) {
        const tableFrame = table.cloneNode(true);
        rowsIn(tableFrame).replaceChildren();
        frame.append(tableFrame);
      } else {
        frame.append(list.cloneNode(false));
      }
      groups.set(key, { frame, cards: [] });
    }
    groups.get(key).cards.push(...list.children);
  });

  function showDirectoryPage(index) {
    activePage = index;
    pages.forEach((page, i) => { page.hidden = i !== index; });
    const rotating = pages.length > 1;
    pageCount.hidden = !rotating;
    if (counterOnlyFooter) counterOnlyFooter.hidden = !rotating;
    pageCount.textContent = rotating ? 'Seite ' + (index + 1) + ' / ' + pages.length : '';
  }

  function fitDirectory() {
    if (!stage || !pageCount || !groups.size) return;
    clearInterval(pageTimer);
    const previousCard = pages[activePage]?.querySelector('.sd-target');
    pages = [];
    directory.replaceChildren();
    stage.classList.add('sd-passive-fit');
    // 1px tolerance for fractional kiosk scale factors.
    const fits = () => stage.getBoundingClientRect().height <= window.innerHeight + 1;
    const addPage = frame => {
      const page = frame.cloneNode(true);
      directory.append(page);
      pages.push(page);
      return page;
    };
    // If everything fits without a page number, don't force a slideshow
    // just because reserving its footer would take up another line.
    pageCount.hidden = true;
    if (counterOnlyFooter) counterOnlyFooter.hidden = true;
    const onlyGroup = groups.size === 1 ? groups.values().next().value : null;
    if (onlyGroup && onlyGroup.cards.length <= 6) {
      rowsIn(addPage(onlyGroup.frame)).append(...onlyGroup.cards);
      if (fits()) {
        showDirectoryPage(0);
        return;
      }
      directory.replaceChildren();
      pages = [];
    }
    // Reserve the fixed footer before sizing each rotating page.
    if (counterOnlyFooter) counterOnlyFooter.hidden = false;
    pageCount.hidden = false;
    pageCount.textContent = 'Seite 1 / 1';
    for (const { frame, cards } of groups.values()) {
      let page = addPage(frame);
      let list = rowsIn(page);
      for (const card of cards) {
        list.append(card);
        if (list.children.length > 1 && (!fits() || list.children.length > 6)) {
          card.remove();
          page.hidden = true;
          page = addPage(frame);
          list = rowsIn(page);
          list.append(card);
        }
      }
      page.hidden = true;
    }
    const previousIndex = previousCard ? pages.findIndex(page => page.contains(previousCard)) : -1;
    showDirectoryPage(Math.max(0, previousIndex));
    // Discrete cuts, no animation, and no interaction required from visitors.
    if (pages.length > 1) {
      pageTimer = setInterval(() => showDirectoryPage((activePage + 1) % pages.length), 15000);
    }
  }

  if (groups.size) {
    fitDirectory();
    window.addEventListener('load', fitDirectory, { once: true });
    window.addEventListener('resize', () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(fitDirectory, 120);
    }, { passive: true });
    document.fonts?.ready.then(fitDirectory);
  }
  if (special) {
    const fallback = document.querySelector('[data-sg-expired]');
    function hideExpired() {
      if (special.hidden || Date.now() < Date.parse(special.dataset.sgSpecialUntil)) return;
      special.hidden = true;
      if (fallback) fallback.hidden = false;
      fitDirectory();
    }
    hideExpired();
    setInterval(hideExpired, 1000);
  }
})();
