(() => {
  const schoolType = document.querySelector("[data-kita-school-type]");
  if (schoolType) schoolType.addEventListener("change", () => { const selected = schoolType.selectedOptions[0]; const input = document.getElementById("field-intervall"); if (selected && input && selected.dataset.interval !== undefined) input.value = selected.dataset.interval; });
  const form = document.getElementById("kita-mail-form");
  const button = document.getElementById("kita-mail-copy");
  if (!form || !button) return;
  const result = document.getElementById("kita-mail-result");
  button.addEventListener("click", async () => {
    const value = "An: " + document.getElementById("mail-to").value + "\nBetreff: " + document.getElementById("mail-subject").value + "\n\n" + document.getElementById("mail-body").value;
    try {
      await navigator.clipboard.writeText(value);
      result.textContent = "Text kopiert. In die E-Mail einfügen und prüfen.";
      if (form.dataset.editable === "1" && (!document.getElementById("mail-mark") || document.getElementById("mail-mark").checked)) form.requestSubmit();
    } catch (error) {
      result.textContent = "Kopieren nicht möglich. Bitte den Text markieren und manuell kopieren.";
    }
  });
})();