// Hauptmenü: Scrollposition über Seitenwechsel halten, Gruppen ein-/ausklappen (gemerkt), Menüsuche (Taste / bzw.
// Strg+K), Pfeiltasten, schmale Leiste nur mit Symbolen. Die Zustände liegen in Cookies, damit der Server das Menü
// gleich richtig ausgibt (kein Flackern beim Laden).
(function () {
  'use strict';
  var nav = document.getElementById('app-nav');
  if (!nav) return;
  var scroller = document.getElementById('nav-scroll');
  var aside = document.querySelector('.app-aside');
  var main = document.getElementById('inhalt');
  var search = document.getElementById('nav-search');
  var results = document.getElementById('nav-results');
  var searchIndex = document.getElementById('nav-search-index');
  var sidebar = document.getElementById('sidebar');
  var mobileToggle = document.getElementById('nav-mobile-toggle');
  var offcanvas = sidebar && window.bootstrap && window.bootstrap.Offcanvas;
  var searchReturnFocus = null;
  var desktop = window.matchMedia('(min-width: 992px)');
  var toggles = Array.from(nav.querySelectorAll('.nav-group-toggle'));
  var YEAR = 365 * 86400;

  function compact() { return desktop.matches && aside && aside.classList.contains('is-rail'); }
  function revealInMenu(element) {
    if (!element || !scroller || !element.getClientRects().length) return;
    var box = element.getBoundingClientRect(), bounds = scroller.getBoundingClientRect();
    if (box.top < bounds.top + 8 || box.bottom > bounds.bottom - 8) {
      scroller.scrollTop += (box.top + box.bottom - bounds.top - bounds.bottom) / 2;
    }
  }

  function setCookie(name, value) {
    document.cookie = name + '=' + encodeURIComponent(value) + '; Max-Age=' + YEAR + '; Path=/; SameSite=Lax' +
      (location.protocol === 'https:' ? '; Secure' : '');
  }
  function store(key, value) { try { sessionStorage.setItem(key, value); } catch (e) { /* privat: egal */ } }

  // --- Scrollposition: beim Verlassen merken, aktiven Eintrag sichtbar halten -------------------------------
  function remember() { if (scroller) store('jsm-nav-scroll', String(scroller.scrollTop)); }
  window.addEventListener('pagehide', remember);
  nav.addEventListener('click', function (e) { if (e.target.closest('a')) remember(); });
  function revealActive() {
    var active = nav.querySelector('.nav-link.active');
    var group = active && active.closest('.nav-group');
    revealInMenu(compact() && group ? group.querySelector('.nav-group-toggle') : active);
  }
  revealActive();

  // --- Gruppen -------------------------------------------------------------------------------------------
  function closedGroups() {
    return Array.prototype.filter.call(nav.querySelectorAll('.nav-group[data-group]'), function (g) {
      return !g.classList.contains('is-open') && !g.classList.contains('nav-favs');
    }).map(function (g) { return g.dataset.group; });
  }
  var saves = Promise.resolve();
  function saveGroups() {
    var closed = closedGroups();
    setCookie('jsm_nav_closed', closed.join(','));
    saves = saves.catch(function () {}).then(function () {
      var body = new FormData(); body.append('csrf', nav.dataset.csrf);
      closed.forEach(function (key) { body.append('closed', key); });
      return fetch('/nav/expand', {method:'POST', body:body, credentials:'same-origin'});
    });
  }
  function syncGroup(btn) {
    var group = btn.closest('.nav-group');
    var panel = document.getElementById(btn.getAttribute('aria-controls'));
    var expanded = !compact() && group.classList.contains('is-open');
    btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    if (panel) panel.inert = !expanded;
  }
  toggles.forEach(function (btn) {
    syncGroup(btn);
    btn.addEventListener('click', function () {
      var group = btn.closest('.nav-group');
      if (compact()) {
        // Open directly to the chosen group without changing the saved
        // width; the next page still honors the preferred compact mode.
        var wasOpen = group.classList.contains('is-open');
        group.classList.add('is-open');
        applyRail(false);
        if (!wasOpen) saveGroups();
        window.dispatchEvent(new Event('resize'));
      } else {
        group.classList.toggle('is-open');
        syncGroup(btn);
        saveGroups();
      }
      revealInMenu(btn);
    });
  });
  desktop.addEventListener('change', function () { toggles.forEach(syncGroup); revealActive(); });
  if (mobileToggle && offcanvas) {
    // The catalog link remains usable when the menu bundle fails to load.
    mobileToggle.setAttribute('role', 'button');
    mobileToggle.setAttribute('aria-label', 'Menü öffnen');
    mobileToggle.setAttribute('aria-controls', 'sidebar');
    mobileToggle.setAttribute('aria-expanded', 'false');
    mobileToggle.dataset.bsToggle = 'offcanvas';
    mobileToggle.dataset.bsTarget = '#sidebar';
    mobileToggle.addEventListener('keydown', function (event) {
      if (event.key === ' ') {
        event.preventDefault();
        if (!event.repeat) mobileToggle.click();
      }
    });
    sidebar.addEventListener('shown.bs.offcanvas', function () {
      mobileToggle.setAttribute('aria-expanded', 'true');
      if (!nav.classList.contains('is-searching')) revealActive();
    });
    sidebar.addEventListener('hidden.bs.offcanvas', function () {
      mobileToggle.setAttribute('aria-expanded', 'false');
      if (searchReturnFocus && !desktop.matches) {
        var target = searchReturnFocus.isConnected && searchReturnFocus.getClientRects().length
          ? searchReturnFocus : mobileToggle;
        target.focus({preventScroll:true});
      }
      searchReturnFocus = null;
    });
  }

  // --- Schmale Leiste ----------------------------------------------------------------------------------
  var railBtn = document.getElementById('nav-rail');
  function applyRail(on) {
    if (aside) aside.classList.toggle('is-rail', on);
    if (main) main.classList.toggle('is-rail', on);
    toggles.forEach(syncGroup);
    nav.querySelectorAll('.nav-link').forEach(function (l) { if (on) l.setAttribute('title', l.dataset.label || ''); else l.removeAttribute('title'); });
    if (railBtn) {
      railBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      railBtn.title = on ? 'Menü ausklappen' : 'Menü einklappen';
      railBtn.setAttribute('aria-label', on ? 'Menü ausklappen' : 'Menü auf Symbole verkleinern');
      railBtn.querySelector('i').className = 'fa-solid ' + (on ? 'fa-angles-right' : 'fa-angles-left');
    }
  }
  if (railBtn) {
    applyRail(aside && aside.classList.contains('is-rail'));
    railBtn.addEventListener('click', function () {
      var on = !(aside && aside.classList.contains('is-rail'));
      applyRail(on);
      setCookie('jsm_nav_rail', on ? '1' : '0');
      window.dispatchEvent(new Event('resize'));   // Karten, Kalender und Tabellen passen ihre Breite an
      revealActive();
    });
  }

  // Search a permission-filtered index rather than rearranging the menu.
  // Search results share one URL each and never toggle the saved groups.
  function norm(value, transliterate) {
    var text = (value || '').normalize('NFC').toLocaleLowerCase('de-DE').replace(/ß/g, 'ss');
    if (transliterate) text = text.replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue');
    return text.normalize('NFD').replace(/\p{M}/gu, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }
  function variants(text) { return [norm(text, false), norm(text, true)]; }
  function words(phrases) {
    return Array.from(new Set(phrases.flatMap(function (phrase) { return phrase.split(' '); }).filter(Boolean)));
  }
  // The markup is already scoped to this page's authorized destinations.
  // Normalize it once on the first actual search, not on every page load.
  var records;
  function getRecords() {
    if (records) return records;
    records = searchIndex ? Array.from(searchIndex.content.querySelectorAll('[data-search-label]'), function (row) {
      var label = variants(row.dataset.searchLabel);
      return {
        row: row, href: row.querySelector('a').getAttribute('href'),
        label: label, labelWords: words(label), trail: words(variants(row.dataset.searchTrail)),
        keywords: words(variants(row.dataset.searchKeywords)), scope: words(variants(row.dataset.searchScope))
      };
    }) : [];
    return records;
  }
  var menuScroll = 0;
  var status = results && results.querySelector('.nav-results-status');
  var announcement = document.getElementById('nav-search-status');
  var resetSearch = results && results.querySelector('.nav-results-reset');
  function clearSearch() {
    search.value = '';
    filter();
    search.focus();
  }
  function report(message) {
    status.textContent = message;
    if (announcement) announcement.textContent = message;
  }
  function filter() {
    var query = variants(search.value);
    var searching = Boolean(query[0]);
    if (!results) return;
    var wasSearching = nav.classList.contains('is-searching');
    if (searching && !wasSearching) menuScroll = scroller.scrollTop;
    nav.classList.toggle('is-searching', searching);
    results.hidden = !searching;
    var list = results.querySelector('ul');
    if (!searching) {
      list.replaceChildren();
      report('');
      resetSearch.hidden = true;
      if (wasSearching) scroller.scrollTop = menuScroll;
      return;
    }
    var terms = query[0].split(' ');
    var alternate = query[1].split(' ');
    function strength(word, term, other) {
      if (word === term || word === other) return 3;
      if (word.startsWith(term) || word.startsWith(other)) return 2;
      if (word.includes(term) || word.includes(other)) return 1;
      return 0;
    }
    function match(field, term, other) {
      return field.reduce(function (best, word) { return Math.max(best, strength(word, term, other)); }, 0);
    }
    var matches = [];
    getRecords().forEach(function (record, index) {
      var exact = record.label.some(function (label) { return query.includes(label); });
      var score = 0, scoped = false, specific = false;
      for (var i = 0; i < terms.length; i++) {
        var term = terms[i], other = alternate[i];
        var label = match(record.labelWords, term, other);
        var keywords = match(record.keywords, term, other);
        if (label) { score += 12 + label * 4; specific = true; }
        else if (keywords) { score += 5 + keywords; specific = true; }
        else if (match(record.trail, term, other)) score += 4;
        else if (match(record.scope, term, other)) { score += 1; scoped = true; }
        else return;
      }
      if (!scoped || specific) matches.push({ record: record, exact: exact, score: score, index: index });
    });
    matches.sort(function (a, b) { return b.exact - a.exact || b.score - a.score || a.index - b.index; });
    var seen = new Set(), fragment = document.createDocumentFragment();
    matches.forEach(function (match) {
      var record = match.record;
      if (seen.has(record.href)) return;
      seen.add(record.href);
      fragment.append(record.row.cloneNode(true));
    });
    list.replaceChildren(fragment);
    scroller.scrollTop = 0;
    resetSearch.hidden = seen.size > 0;
    report(seen.size === 1 ? '1 Treffer' : seen.size
      ? seen.size + ' Treffer' : 'Keine Treffer. Versuche es mit einem anderen Begriff.');
  }
  function visibleLinks() {
    var scope = results && !results.hidden ? results : nav;
    return Array.from(scope.querySelectorAll('.nav-link')).filter(function (link) {
      return !link.closest('[inert]') && link.getClientRects().length > 0
        && getComputedStyle(link).visibility !== 'hidden';
    });
  }
  if (search) {
    if (resetSearch) resetSearch.addEventListener('click', clearSearch);
    search.addEventListener('input', filter);
    search.addEventListener('keydown', function (e) {
      if (e.isComposing) return;
      if (e.key === 'Enter' && results && !results.hidden) { e.preventDefault(); var first = visibleLinks()[0]; if (first) first.click(); }
      else if (e.key === 'ArrowDown') { var l = visibleLinks()[0]; if (l) { e.preventDefault(); l.focus(); } }
      else if (e.key === 'Escape' && search.value) { e.preventDefault(); e.stopPropagation(); clearSearch(); }
    });
  }
  function openSearch() {
    if (!search) return;
    if (compact()) {
      applyRail(false);
      window.dispatchEvent(new Event('resize'));
    }
    var focusSearch = function () { search.focus(); search.select(); };
    if (!desktop.matches && sidebar && !sidebar.classList.contains('show')) {
      if (!offcanvas) return;
      var prior = document.activeElement;
      searchReturnFocus = prior && prior !== document.body && !sidebar.contains(prior)
        ? prior : mobileToggle;
      sidebar.addEventListener('shown.bs.offcanvas', focusSearch, { once: true });
      offcanvas.getOrCreateInstance(sidebar).show();
    } else {
      focusSearch();
    }
  }
  var railSearch = document.getElementById('nav-rail-search');
  if (railSearch) railSearch.addEventListener('click', openSearch);
  document.addEventListener('keydown', function (e) {
    var t = e.target, typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
    if (!search || (!desktop.matches && !offcanvas) || e.defaultPrevented || e.isComposing || e.altKey) return;
    if ((e.key === '/' && !typing && !e.ctrlKey && !e.metaKey) ||
        (e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey))) {
      e.preventDefault();
      openSearch();
    }
  });

  // --- Favoriten: Stern anheften/lösen, ohne die Seite neu zu laden ------------------------------------
  var favGroup = nav.querySelector('.nav-favs'), favList = document.getElementById('nav-favs');
  function renderFavs(ids) {
    nav.querySelectorAll('.nav-pin').forEach(function (b) {
      var on = ids.indexOf(b.dataset.pin) >= 0, label = b.closest('.nav-item').querySelector('.nav-label').textContent;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      b.title = on ? 'Aus Favoriten entfernen' : 'Als Favorit anheften';
      b.setAttribute('aria-label', label + ': ' + (on ? 'aus Favoriten entfernen' : 'als Favorit anheften'));
      b.querySelector('i').className = (on ? 'fa-solid' : 'fa-regular') + ' fa-star';
    });
    if (!favList) return;
    favList.innerHTML = '';
    ids.forEach(function (id) {
      var src = nav.querySelector('.nav-group:not(.nav-favs) [data-nav-id="' + id + '"]');
      if (!src || id === 'tasks') return;
      var copy = src.cloneNode(true), link = copy.querySelector('.nav-link');
      copy.hidden = false; link.classList.remove('active'); link.removeAttribute('aria-current');
      favList.appendChild(copy);
    });
    favGroup.hidden = !favList.children.length;
  }
  nav.addEventListener('click', function (e) {
    var btn = e.target.closest('.nav-pin');
    if (!btn) return;
    e.preventDefault();
    var fromFavorites = Boolean(btn.closest('.nav-favs'));
    var body = new FormData();
    body.append('csrf', nav.dataset.csrf);
    body.append('id', btn.dataset.pin);
    body.append('on', btn.classList.contains('is-on') ? '0' : '1');
    fetch('/nav/pin', { method: 'POST', body: body, credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) {
        renderFavs(d.fav || []);
        var again = fromFavorites && favList && favList.querySelector('.nav-pin');
        if (!again && btn.isConnected) again = btn;
        if (!again) {
          again = nav.querySelector('.nav-group:not(.nav-favs) .nav-pin[data-pin="' + btn.dataset.pin + '"]');
          if (again && (!again.getClientRects().length || again.closest('[inert]'))) {
            again = again.closest('.nav-group').querySelector('.nav-group-toggle');
          }
        }
        if (!again || !again.getClientRects().length) again = visibleLinks()[0];
        if (again) again.focus({preventScroll:true});
      })
      .catch(function () { btn.classList.add('text-danger'); });
  });

  // --- Pfeiltasten im Menü ----------------------------------------------------------------------------
  nav.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && results && !results.hidden && results.contains(e.target)) {
      e.preventDefault();
      e.stopPropagation();
      clearSearch();
      return;
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return;
    var items = Array.from(nav.querySelectorAll('.nav-link, .nav-group-toggle')).filter(function (item) {
      return !item.closest('[inert]') && item.getClientRects().length > 0
        && getComputedStyle(item).visibility !== 'hidden';
    });
    var i = items.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    var next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 : i + (e.key === 'ArrowDown' ? 1 : -1);
    if (next < 0 && search) { search.focus(); return; }
    if (items[next]) items[next].focus();
  });
})();
