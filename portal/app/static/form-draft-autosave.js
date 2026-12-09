/* Only resumes automatic saving after an explicit server-draft save or resume. */
(function () {
  'use strict';
  const form = document.querySelector('form.js-fill');
  const status = form && form.querySelector('[data-draft-server-status]');
  if (!status || !window.fetch || !form.elements.draft_revision.value) return;
  const manual = form.querySelector('button[name="draft_action"][value="save"]');
  const revision = form.elements.draft_revision;
  const feedback = status.querySelector('[data-draft-feedback]');
  const saved = status.querySelector('[data-draft-last-saved]');
  const expiry = status.querySelector('[data-draft-expiry]');
  form.querySelector('[data-draft-auto-help]').hidden = false;

  const allowed = new Set(['csrf', 'draft_revision', 'draft_schema', 'draft_page', 'website']);
  form.querySelectorAll('[data-draft-auto-field] [name]').forEach(field => allowed.add(field.name));

  let timer, saving = false, dirty = false, pendingSubmit, conflict = false;

  function pendingFiles() {
    return !!form.querySelector('[name="remove_draft_file"]:checked') ||
      Array.from(form.querySelectorAll('input[type="file"]')).some(field => field.files.length);
  }

  function show(message) {
    const text = (message + (pendingFiles() ? ' Änderungen an Anhängen noch nicht gespeichert.' : '')).trim();
    if (feedback.textContent !== text) feedback.textContent = text;
  }

  function schedule() {
    dirty = true;
    if (conflict) return;
    if (!saving) {
      clearTimeout(timer);
      show('Neuere Angaben noch nicht gespeichert.');
      timer = setTimeout(save, 1600);
    }
  }

  async function save() {
    if (saving || conflict || !dirty) return;
    dirty = false;
    saving = true;
    const data = new FormData(form);
    for (const [name, value] of Array.from(data.entries())) {
      if (typeof value !== 'string' || !allowed.has(name)) data.delete(name);
    }
    data.set('draft_action', 'save');
    data.set('draft_autosave', '1');
    // Capture the current page/revision before starting the request. Files stay untouched.
    show('Speichert Angaben …');
    let acknowledged = false;
    const controller = typeof AbortController === 'undefined' ? null : new AbortController();
    const timeout = controller && setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(manual.formAction, {
        method: 'POST', credentials: 'same-origin', headers: {Accept: 'application/json'}, body: data,
        signal: controller ? controller.signal : undefined
      });
      if (response.status === 409) {
        conflict = true;
        show('Ein neuerer Stand ist vorhanden oder der Entwurf ist abgelaufen. Angaben sichern und neu öffnen.');
        return;
      }
      if (!response.ok || response.redirected) throw new Error('not confirmed');
      const result = await response.json();
      if (!result.revision || !result.saved_at || !result.saved_label || !result.expiry_label) throw new Error('invalid response');
      revision.value = result.revision;
      saved.dateTime = result.saved_at;
      saved.textContent = result.saved_label;
      expiry.textContent = result.expiry_label;
      acknowledged = true;
      show(dirty ? 'Neuere Angaben noch nicht gespeichert.' : 'Angaben automatisch gespeichert.');
    } catch (error) {
      dirty = true;
      show('Automatisches Speichern fehlgeschlagen. Bitte erneut speichern.');
    } finally {
      if (timeout) clearTimeout(timeout);
      saving = false;
      const button = pendingSubmit;
      pendingSubmit = null;
      if (acknowledged && button) form.requestSubmit(button);
      else if (acknowledged && dirty) schedule();
    }
  }

  function handleChange(event) {
    const field = event.target;
    if (field.type === 'file' || field.name === 'remove_draft_file') {
      if (!saving && !conflict) show(dirty ? 'Neuere Angaben noch nicht gespeichert.' : '');
      return;
    }
    if (field.name && allowed.has(field.name) && field.closest('[data-draft-auto-field]')) schedule();
  }

  form.addEventListener('input', handleChange);
  form.addEventListener('change', handleChange);
  form.addEventListener('draft-page-change', schedule);
  form.addEventListener('submit', event => {
    clearTimeout(timer);
    if (!saving) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    pendingSubmit = event.submitter || form.querySelector('.js-submit');
  }, true);
}());
