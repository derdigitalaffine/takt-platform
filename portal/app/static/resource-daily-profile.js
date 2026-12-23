/* Progressive enhancement: exact ordered day profile, server remains authoritative. */
(() => {
  const oneDay = 86400000;
  const format = new Intl.DateTimeFormat('de-DE', {day: '2-digit', month: '2-digit', year: 'numeric', weekday: 'short', timeZone: 'UTC'});
  document.querySelectorAll('[data-daily-profile]').forEach(details => {
    const form = details.closest('form');
    if (!form) return;
    const first = form.querySelector('[name="am"]');
    const last = form.querySelector('[name="bis"]');
    const follow = form.querySelector('[name="folge_nutzung"]');
    const firstUse = form.querySelector('[name="usage"]');
    const raw = details.querySelector('[name="daily_usages"]');
    const controls = details.querySelector('[data-profile-controls]');
    const text = details.querySelector('[data-profile-text]');
    if (!first || !last || !follow || !firstUse || !raw || !controls || !text) return;
    const options = [...new Set(Array.from(follow.options || firstUse.list?.options || firstUse.options || [], o => o.value.trim()).filter(Boolean))];
    if (!options.length) return;
    function build() {
      if (!details.open) return;
      const start = Date.parse(first.value + 'T00:00:00Z');
      const end = Date.parse(last.value + 'T00:00:00Z');
      const days = (end - start) / oneDay;
      controls.replaceChildren();
      if (!Number.isInteger(days) || days < 1 || days > 30) {
        controls.hidden = true; text.hidden = false; return;
      }
      const values = raw.value.trim() ? raw.value.trim().split(/\r?\n/) : [];
      const unknown = values.some(value => value && !options.includes(value));
      const description = document.createElement('p');
      description.className = 'small text-secondary mt-2';
      description.textContent = 'Wählen Sie für jeden Folgetag eine Nutzungsart. Der einheitliche Folgetarif wird bei individueller Auswahl geleert.';
      controls.append(description);
      const selects = [];
      const list = document.createElement('div');
      list.className = 'vstack gap-2';
      for (let index = 0; index < days; index++) {
        const row = document.createElement('div');
        const select = document.createElement('select');
        select.className = 'form-select';
        select.id = raw.id + '-date-' + index;
        select.dataset.dailySelect = '1';
        const label = document.createElement('label');
        label.className = 'form-label mb-1'; label.htmlFor = select.id;
        label.textContent = format.format(new Date(start + (index + 1) * oneDay));
        select.add(new Option('Bitte Nutzung wählen', ''));
        for (const value of options) select.add(new Option(value, value));
        if (options.includes(values[index])) select.value = values[index];
        select.addEventListener('change', () => {
          const chosen = selects.map(x => x.value);
          raw.value = chosen.some(Boolean) ? chosen.join('\n') : '';
          if (chosen.some(Boolean)) follow.value = '';
        });
        row.append(label, select); list.append(row); selects.push(select);
      }
      controls.append(list);
      const toggle = document.createElement('button');
      toggle.type = 'button'; toggle.className = 'btn btn-link btn-sm px-0 mt-2';
      toggle.textContent = 'Textliste bearbeiten';
      text.id = raw.id + '-text'; toggle.setAttribute('aria-controls', text.id);
      const updateExpanded = () => toggle.setAttribute('aria-expanded', String(!text.hidden));
      toggle.addEventListener('click', () => { text.hidden = !text.hidden; updateExpanded(); if (!text.hidden) raw.focus(); });
      controls.append(toggle); controls.hidden = false;
      text.hidden = !unknown && (!values.length || values.length === days); updateExpanded();
    }
    details.addEventListener('toggle', build);
    first.addEventListener('change', build); last.addEventListener('change', build);
    raw.addEventListener('change', build);
    build();
  });
})();
