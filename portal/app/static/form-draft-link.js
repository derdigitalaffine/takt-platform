'use strict';

const draftResumeField = document.getElementById('draft-resume-code');
if (draftResumeField) {
  const match = /^#([A-Za-z0-9_-]{32})$/.exec(window.location.hash);
  if (match) {
    draftResumeField.value = match[1];
    // Require an explicit button press before opening the draft on this device.
    document.getElementById('draft-code-field').hidden = true;
    window.history.replaceState(null, '', window.location.pathname);
  }
}
