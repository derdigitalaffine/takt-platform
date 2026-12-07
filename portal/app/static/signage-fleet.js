/* Live, authenticated device status without interrupting inventory filters. */
(() => {
  'use strict';
  const root = document.querySelector('.sg-fleet');
  if (!root) return;
  const search = root.querySelector('[data-fleet-search]');
  const stateFilter = root.querySelector('[data-fleet-status-filter]');
  const items = [...root.querySelectorAll('[data-fleet-item]')];
  const message = root.querySelector('[data-fleet-message]');
  const count = root.querySelector('[data-fleet-result-count]');
  const changed = root.querySelector('[data-fleet-inventory-changed]');
  const button = root.querySelector('[data-fleet-refresh]');
  const allowed = new Set(['online', 'delayed', 'offline', 'new', 'revoked']);
  function filter() {
    const terms = (search?.value || '').trim().toLocaleLowerCase('de-DE').split(/\s+/).filter(Boolean);
    const status = stateFilter?.value || '';
    let visible = 0;
    for (const row of items) {
      const match = row.dataset.removed !== '1' && terms.every(term => row.textContent.toLocaleLowerCase('de-DE').includes(term)) &&
        (!status || (status === 'attention' ? row.dataset.attention === '1' : row.dataset.status === status));
      row.hidden = !match;
      if (match) visible++;
    }
    if (count) count.textContent = visible + ' von ' + items.length + ' Geräten';
  }
  search?.addEventListener('input', filter);
  stateFilter?.addEventListener('change', filter);
  root.querySelectorAll('[data-fleet-destructive]').forEach(form => form.addEventListener('submit', event => {
    if (!window.confirm('Dieser Geräteschlüssel wird sofort ungültig. Fortfahren?')) event.preventDefault();
  }));
  function field(row, selector, text) {
    const el = row.querySelector(selector);
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }
  let checking = false;
  async function refresh() {
    if (document.hidden || checking) return;
    checking = true;
    if (button) button.disabled = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch('/signage/fleet/status', {
        cache: 'no-store', credentials: 'same-origin', signal: controller.signal,
        headers: { Accept: 'application/json' }
      });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const feed = await response.json();
      if (!feed || !Array.isArray(feed.devices) || !feed.counts ||
          feed.devices.some(device => !allowed.has(device.status) || !Array.isArray(device.issues))) {
        throw new Error('Invalid fleet response');
      }
      for (const kind of allowed) {
        const counter = root.querySelector('[data-fleet-count="' + kind + '"]');
        if (counter && Number.isSafeInteger(feed.counts[kind])) counter.textContent = String(feed.counts[kind]);
      }
      const attention = root.querySelector('[data-fleet-attention]');
      if (attention && Number.isSafeInteger(feed.attention)) attention.textContent = String(feed.attention);
      const byId = new Map(feed.devices.map(device => [String(device.id), device]));
      const inventoryChanged = byId.size !== items.length || items.some(row => !byId.has(row.dataset.deviceId));
      if (changed) changed.hidden = !inventoryChanged;
      for (const row of items) {
        const device = byId.get(row.dataset.deviceId);
        if (!device) { row.dataset.removed = '1'; row.dataset.status = ''; row.dataset.attention = '0'; row.hidden = true; continue; }
        row.dataset.removed = '0';
        row.dataset.status = device.status;
        row.dataset.attention = device.issues.length ? '1' : '0';
        const badge = row.querySelector('[data-fleet-health]');
        if (badge) {
          badge.className = 'sg-fleet-state state-' + device.status;
          badge.textContent = device.status_label;
          badge.setAttribute('aria-label', 'Zustand ' + device.status_label);
        }
        field(row, '[data-fleet-age]', device.age_seconds === null ? 'Kein aktuelles Signal' :
          device.age_seconds < 60 ? 'Letztes Signal vor weniger als 1 Min.' : 'Letztes Signal vor ' + Math.floor(device.age_seconds / 60) + ' Min.');
        field(row, '[data-fleet-version]', String(device.screen_version));
        field(row, '[data-fleet-meta]', [device.platform, device.client_version && 'Player ' + device.client_version,
          device.screen_width && device.screen_height && device.screen_width + ' × ' + device.screen_height].filter(Boolean).join(' · '));
        field(row, '[data-fleet-disabled]', device.screen_enabled ? '' : 'Anzeige deaktiviert');
        field(row, '[data-fleet-version-warning]', device.issues.includes('version') ?
          'Player zeigt v' + device.reported_version + ' statt v' + device.screen_version : '');
        field(row, '[data-fleet-diagnostic]', device.issues.includes('diagnostic') ? 'Diagnose: ' + device.diagnostic_label : '');
        if (device.status === 'revoked') row.querySelectorAll('[data-fleet-destructive]').forEach(form => { form.hidden = true; });
      }
      filter();
      for (const row of items) if (!byId.has(row.dataset.deviceId)) row.hidden = true;
      if (message) message.textContent = 'Status aktuell – Abgleich alle 60 Sekunden';
    } catch (_) {
      if (message) message.textContent = 'Status momentan nicht abrufbar. Angezeigte Werte können veraltet sein.';
    } finally {
      clearTimeout(timeout);
      checking = false;
      if (button) button.disabled = false;
    }
  }
  button?.addEventListener('click', refresh);
  window.setInterval(refresh, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  filter();
})();
