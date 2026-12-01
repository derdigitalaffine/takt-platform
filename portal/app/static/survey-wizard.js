/* Shared, progressively enhanced editor wizard. Keep every input in the original form. */
(() => {
  'use strict';
  document.querySelectorAll('form[data-survey-wizard]').forEach(form => {
    const panels = Array.from(form.querySelectorAll('[data-wizard-step]'));
    const host = form.querySelector('[data-wizard-nav]');
    const footer = form.querySelector('[data-wizard-footer]');
    const submit = form.querySelector('button[type="submit"]');
    if (!host || !footer || !submit || panels.length < 2) return;
    const editing = form.dataset.wizardEditing === '1';
    const serverError = !!document.getElementById('survey-editor-errors');
    let current = 0, reached = editing || serverError ? panels.length - 1 : 0;
    const make = (tag, cls, label) => {
      const el = document.createElement(tag);
      if (cls) el.className = cls;
      if (label !== undefined) el.textContent = label;
      return el;
    };
    const btn = (label, cls) => {
      const el = make('button', cls, label);
      el.type = 'button';
      return el;
    };
    const status = make('div', 'small text-secondary mb-2');
    status.setAttribute('role', 'status');
    const nav = make('nav', 'd-flex flex-wrap gap-2 mb-2');
    nav.setAttribute('aria-label', 'Schritte des Assistenten');
    const track = make('div', 'progress');
    track.style.height = '5px';
    const bar = make('div', 'progress-bar');
    track.append(bar);
    host.append(status, nav, track);
    host.classList.remove('d-none');
    const steps = panels.map((panel, i) => {
      const button = btn('', 'btn btn-sm');
      button.setAttribute('aria-controls', panel.id);
      button.addEventListener('click', () => go(i));
      nav.append(button);
      return button;
    });
    const back = btn('‹ Zurück', 'btn btn-outline-secondary');
    const next = btn('', 'btn btn-primary');
    const actions = make('div', 'd-flex flex-wrap align-items-center gap-2');
    actions.append(back, next);
    footer.insertBefore(actions, submit);
    submit.classList.add('ms-auto');
    back.addEventListener('click', () => show(current - 1, true));
    next.addEventListener('click', () => go(current + 1));
    function review() {
      const root = form.querySelector('[data-wizard-review]');
      if (!root) return;
      root.replaceChildren();
      const value = name => form.elements.namedItem(name)?.value || '';
      const add = (title, lines, index) => {
        const card = make('div', 'border rounded p-3 mb-2');
        const head = make('div', 'd-flex align-items-center justify-content-between gap-2');
        const edit = btn('Bearbeiten', 'btn btn-sm btn-outline-secondary');
        edit.setAttribute('aria-label', title + ' bearbeiten');
        edit.addEventListener('click', () => show(index, true));
        head.append(make('strong', '', title), edit);
        card.append(head);
        for (const line of lines) card.append(make('div', 'small mt-1 text-break', line));
        root.append(card);
      };
      add('Grunddaten', [value('title') || 'Kein Titel', value('description'), value('location') && 'Ort: ' + value('location'), value('duration') && 'Standarddauer: ' + value('duration') + ' Minuten', value('ends_at') && 'Ende: ' + value('ends_at').replace('T', ' ')].filter(Boolean), 0);
      form.taktAgentSerialize?.();
      const poll = form.id === 'poll-form';
      let items = [];
      try {
        items = JSON.parse(value(poll ? 'options_json' : 'questions_json') || '[]');
        if (!poll && !items.length) items = JSON.parse(form.querySelector('#vote-questions')?.dataset.items || '[]');
      } catch (_) { /* Original editor handles malformed content. */ }
      const lines = items.map((item, index) => {
        if (!poll) return (index + 1) + '. ' + (item.title || 'Ohne Frage') + ': ' +
          (item.options || []).map(o => o.label).filter(Boolean).join(' · ');
        const date = String(item.date || '').split('-').reverse().join('.');
        return [date, item.start ? item.start + (item.end ? ' – ' + item.end : ' · Standarddauer') : 'Ganztägig', item.note].filter(Boolean).join(' · ');
      });
      add(poll ? 'Terminvorschläge' : 'Fragen und Antworten', lines.length ? lines : ['Noch keine Einträge'], 1);
      const settings = Array.from(panels[2].querySelectorAll('input, select')).filter(el => el.name && !el.disabled &&
        (!['checkbox','radio'].includes(el.type) || el.checked) && el.value).map(el => {
        const label = el.labels?.[0]?.textContent?.trim().replace(/\s+/g,' ') || el.name;
        return ['checkbox','radio'].includes(el.type) ? label : label + ': ' +
          (el.tagName === 'SELECT' ? el.selectedOptions[0]?.textContent : el.value);
      });
      add('Einstellungen', settings.length ? settings : ['Standardeinstellungen'], 2);
    }
    function show(i, focus) {
      if (i < 0 || i >= panels.length) return;
      current = i;
      reached = Math.max(reached, i);
      panels.forEach((p, index) => p.classList.toggle('d-none', index !== current));
      steps.forEach((button, index) => {
        button.textContent = (index < current ? '✓ ' : (index + 1) + '. ') + panels[index].dataset.wizardStep;
        button.className = 'btn btn-sm ' + (index === current ? 'btn-primary' : 'btn-outline-secondary');
        button.disabled = index > reached;
        if (index === current) button.setAttribute('aria-current', 'step');
        else button.removeAttribute('aria-current');
      });
      status.textContent = 'Schritt ' + (current + 1) + ' von ' + panels.length + ' · ' + panels[current].dataset.wizardStep;
      bar.style.width = ((current + 1) / panels.length * 100) + '%';
      back.classList.toggle('d-none', current === 0);
      next.classList.toggle('d-none', current === panels.length - 1);
      submit.classList.toggle('d-none', current !== panels.length - 1);
      next.textContent = current < panels.length - 1 ? 'Weiter: ' + panels[current + 1].dataset.wizardStep + ' ›' : '';
      if (current === 2) { const rules = panels[current].querySelector('#vote-rules'); if (rules) rules.open = true; }
      if (current === panels.length - 1) review();
      if (focus) {
        const heading = panels[current].querySelector('[data-wizard-heading]');
        heading?.focus();
        host.scrollIntoView({block:'start'});
      }
    }
    function validate(index) {
      const panel = panels[index];
      const invalid = Array.from(panel.querySelectorAll('input, select, textarea')).find(el => el.willValidate && !el.validity.valid);
      if (invalid) {
        show(index, false);
        const details = invalid.closest('details');
        if (details) details.open = true;
        invalid.reportValidity();
        return false;
      }
      if (index === 1 && form.surveyValidateContent) {
        show(index, false);
        if (!form.surveyValidateContent()) return false;
      }
      return true;
    }
    function go(target) {
      if (target <= current) return show(target, true);
      const start = current;
      for (let i = start; i < target; i++) if (!validate(i)) return;
      show(target, true);
    }
    // Native constraints are checked only after showing the owning panel, including
    // when the original submit handler or server draft code calls requestSubmit().
    form.noValidate = true;
    form.addEventListener('submit', event => {
      const original = current;
      for (let i = 0; i < panels.length - 1; i++) {
        if (!validate(i)) {
          event.preventDefault();
          event.stopImmediatePropagation();
          return;
        }
      }
      show(original, false);
    }, true);
    form.addEventListener('keydown', event => {
      if (event.key === 'Enter' && current < panels.length - 1 &&
          event.target instanceof HTMLInputElement &&
          ['text','search','email','number','url','tel'].includes(event.target.type)) {
        event.preventDefault();
        go(current + 1);
      }
    });
    show(0, false);
  });
})();
