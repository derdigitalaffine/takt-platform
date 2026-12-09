const printReportButton = document.getElementById("live-print");
if (printReportButton) {
  printReportButton.hidden = false;
  printReportButton.addEventListener("click", () => window.print());
}
