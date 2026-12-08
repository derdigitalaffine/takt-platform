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
  var YEAR = 365 * 86400;

  function setCookie(name, value) {
    document.cookie = name + '=' + encodeURIComponent(value) + '; Max-Age=' + YEAR + '; Path=/; SameSite=Lax' +
      (location.protocol === 'https:' ? '; Secure' : '');
  }
  function store(key, value) { try { sessionStorage.setItem(key, value); } catch (e) { /* privat: egal */ } }

  // --- Scrollposition: beim Verlassen merken, aktiven Eintrag sichtbar halten -------------------------------
  function remember() { if (scroller) store('jsm-nav-scroll', String(scroller.scrollTop)); }
  window.addEventListener('pagehide', remember);
  nav.addEventListener('click', function (e) { if (e.target.closest('a')) remember(); });
  var active = nav.querySelector('.nav-link.active');
  if (active && scroller) {
    var a = active.getBoundingClientRect(), s = scroller.getBoundingClientRect();
    if (a.top < s.top + 8 || a.bottom > s.bottom - 8) active.scrollIntoView({ block: 'center' });
  }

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
  nav.querySelectorAll('.nav-group-toggle').forEach(function (btn) {
    var group = btn.closest('.nav-group');
    var panel = document.getElementById(btn.getAttribute('aria-controls'));
    if (panel) panel.inert = !group.classList.contains('is-open');
    btn.addEventListener('click', function () {
      var open = group.classList.toggle('is-open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (panel) panel.inert = !open;
      saveGroups();
    });
  });

  // --- Schmale Leiste ----------------------------------------------------------------------------------
  var railBtn = document.getElementById('nav-rail');
  function applyRail(on) {
    if (aside) aside.classList.toggle('is-rail', on);
    if (main) main.classList.toggle('is-rail', on);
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
  var records = searchIndex ? Array.from(searchIndex.content.querySelectorAll('[data-search-label]'), function (row) {
    return {
      row: row, href: row.querySelector('a').getAttribute('href'),
      label: variants(row.dataset.searchLabel), trail: variants(row.dataset.searchTrail),
      keywords: variants(row.dataset.searchKeywords)
    };
  }) : [];
  var menuScroll = 0;
  function filter() {
    var query = variants(search.value);
    var searching = Boolean(query[0]);
    if (!results) return;
    var wasSearching = nav.classList.contains('is-searching');
    if (searching && !wasSearching) menuScroll = scroller.scrollTop;
    nav.classList.toggle('is-searching', searching);
    results.hidden = !searching;
    var list = results.querySelector('ul');
    var status = results.querySelector('[role=status]');
    if (!searching) {
      list.replaceChildren();
      status.textContent = '';
      if (wasSearching) scroller.scrollTop = menuScroll;
      return;
    }
    var terms = query[0].split(' ');
    var alternate = query[1].split(' ');
    function has(field, term, other) {
      return field.some(function (value) { return value.includes(term) || value.includes(other); });
    }
    var matches = [];
    records.forEach(function (record, index) {
      var score = record.label.some(function (label) { return query.includes(label); }) ? 100 : 0;
      for (var i = 0; i < terms.length; i++) {
        if (has(record.label, terms[i], alternate[i])) score += 12;
        else if (has(record.trail, terms[i], alternate[i])) score += 5;
        else if (has(record.keywords, terms[i], alternate[i])) score += 2;
        else return;
      }
      matches.push({ record: record, score: score, index: index });
    });
    matches.sort(function (a, b) { return b.score - a.score || a.index - b.index; });
    var seen = new Set(), fragment = document.createDocumentFragment();
    matches.forEach(function (match) {
      var record = match.record;
      if (seen.has(record.href)) return;
      seen.add(record.href);
      fragment.append(record.row.cloneNode(true));
    });
    list.replaceChildren(fragment);
    scroller.scrollTop = 0;
    status.textContent = seen.size === 1 ? '1 Treffer' : seen.size
      ? seen.size + ' Treffer' : 'Keine Treffer. Versuche es mit einem kürzeren Begriff.';
  }
  function visibleLinks() {
    var scope = results && !results.hidden ? results : nav;
    return Array.from(scope.querySelectorAll('.nav-link')).filter(function (link) {
      return !link.closest('[inert]') && link.getClientRects().length > 0
        && getComputedStyle(link).visibility !== 'hidden';
    });
  }
  if (search) {
    search.addEventListener('input', filter);
    search.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && results && !results.hidden) { e.preventDefault(); var first = visibleLinks()[0]; if (first) first.click(); }
      else if (e.key === 'ArrowDown') { var l = visibleLinks()[0]; if (l) { e.preventDefault(); l.focus(); } }
      else if (e.key === 'Escape' && search.value) { e.preventDefault(); e.stopPropagation(); search.value = ''; filter(); }
    });
  }
  document.addEventListener('keydown', function (e) {
    var t = e.target, typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
    if (!search) return;
    if ((e.key === '/' && !typing) || (e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey))) {
      e.preventDefault();
      if (aside && aside.classList.contains('is-rail')) applyRail(false);
      var sidebar = document.getElementById('sidebar');
      var focusSearch = function () { search.focus(); search.select(); };
      if (window.matchMedia('(max-width: 991.98px)').matches && window.bootstrap && !sidebar.classList.contains('show')) {
        sidebar.addEventListener('shown.bs.offcanvas', focusSearch, { once: true });
        bootstrap.Offcanvas.getOrCreateInstance(sidebar).show();
      } else {
        focusSearch();
      }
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
    var body = new FormData();
    body.append('csrf', nav.dataset.csrf);
    body.append('id', btn.dataset.pin);
    body.append('on', btn.classList.contains('is-on') ? '0' : '1');
    fetch('/nav/pin', { method: 'POST', body: body, credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) {
        renderFavs(d.fav || []);
        var again = nav.querySelector('.nav-group:not(.nav-favs) .nav-pin[data-pin="' + btn.dataset.pin + '"]');
        if (again && document.activeElement !== again && btn.isConnected) btn.focus(); else if (again) again.focus();
      })
      .catch(function () { btn.classList.add('text-danger'); });
  });

  // --- Pfeiltasten im Menü ----------------------------------------------------------------------------
  nav.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && results && !results.hidden && results.contains(e.target)) {
      e.preventDefault();
      e.stopPropagation();
      search.value = ''; filter(); search.focus();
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
