/* Native POST remains the source of truth; JS only gives early feedback. */
(() => {
  for (const form of document.querySelectorAll("form[data-interview-progress]")) {
    const note = form.closest(".interview-question")?.querySelector(".interview-progress-note");
    form.addEventListener("submit", (event) => {
      if (form.getAttribute("aria-busy") === "true") {
        event.preventDefault();
        return;
      }
      const command = event.submitter?.value;
      const isAI = command === "ai" || command === "ai_question";
      form.setAttribute("aria-busy", "true");
      if (note) note.textContent = isAI ? "Der KI-Interviewer arbeitet an der nächsten Frage …" : "Das Interview wird aktualisiert …";
    });
    window.addEventListener("pageshow", () => {
      form.removeAttribute("aria-busy");
      if (note) note.textContent = "";
    });
  }
})();
