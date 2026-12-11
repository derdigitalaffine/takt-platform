(() => {
  const schoolType = document.querySelector("[data-kita-school-type]");
  if (schoolType) schoolType.addEventListener("change", () => { const selected = schoolType.selectedOptions[0]; const input = document.getElementById("field-intervall"); if (selected && input && selected.dataset.interval !== undefined) input.value = selected.dataset.interval; });
  const form = document.getElementById("kita-mail-form");
  if (!form) return;
  const result = document.getElementById("kita-mail-result");
  const field = id => document.getElementById(id).value;
  const journal = event => {
    const body = new URLSearchParams({csrf:form.querySelector('[name="csrf"]').value,event});
    fetch(form.action+"/event",{method:"POST",body,credentials:"same-origin",keepalive:true}).catch(()=>{});
  };
  document.getElementById("kita-mail-copy").addEventListener("click", async () => {
    const value = "An: " + field("mail-to") + "\nBetreff: " + field("mail-subject") + "\n\n" + field("mail-body");
    try {
      await navigator.clipboard.writeText(value);
      journal("copied");
      result.textContent = "Text kopiert. Kein Versand und kein Fachvermerk ausgelöst.";
    } catch (error) {
      result.textContent = "Kopieren nicht möglich. Bitte den Text markieren und manuell kopieren.";
    }
  });
  document.getElementById("kita-mail-client").addEventListener("click", () => {
    if (!form.reportValidity()) return;
    const addresses = field("mail-to").split(/[;,]/).map(s => s.trim()).filter(Boolean);
    if (!addresses.length || addresses.length > 10 || addresses.some(a => !/^[^\s@,;<>?]+@[^\s@,;<>?]+\.[^\s@,;<>?]+$/.test(a))) {
      result.textContent = "Bitte gültige E-Mail-Adressen eingeben."; return;
    }
    const uri = "mailto:" + addresses.map(a => encodeURIComponent(a)).join(",") + "?subject=" + encodeURIComponent(field("mail-subject")) + "&body=" + encodeURIComponent(field("mail-body").replace(/\r?\n/g,"\r\n"));
    if (uri.length > 8000) { result.textContent = "Der Entwurf ist für einen zuverlässigen Mailclient-Aufruf zu lang. Bitte kopieren oder direkt aus TAKT senden."; return; }
    journal("client");
    window.location.href = uri;
    result.textContent = "Mailclient-Aufruf ausgelöst. Erst nach tatsächlichem Versand den Fachvermerk speichern.";
  });
  const external = document.getElementById("mail-external-confirm");
  const mark = document.getElementById("kita-mail-mark-external");
  if (external && mark) {
    mark.disabled = !external.checked;
    external.addEventListener("change",()=>{mark.disabled=!external.checked;});
  }
  let sending = false;
  form.addEventListener("submit",event=>{
    if (event.submitter && event.submitter.id==="kita-mail-send") {
      if (sending || !window.confirm("Diese E-Mail jetzt über TAKT versenden?")) {event.preventDefault();return;}
      sending=true;
      result.textContent="Versand wird ausgeführt …";
    } else if (event.submitter && event.submitter.id==="kita-mail-upload") {
      result.textContent="Uploadfreigabe wird erstellt …";
    } else if (!event.submitter || event.submitter.id!=="kita-mail-mark-external" || !external || !external.checked) {
      event.preventDefault();
    }
  });
})();


/* Single delegated tooltip, outside scroll containers. Native title remains a
   no-JS fallback. Explicit help buttons also work by touch and keyboard. */
(() => {
  const workspace=document.querySelector(".kita-workspace");
  if (!workspace) return;
  const tip=document.createElement("div");
  tip.id="kita-context-tooltip";
  tip.className="kita-tooltip";
  tip.setAttribute("role","tooltip");
  tip.hidden=true;
  document.body.append(tip);
  const selector="[data-kita-tip], [data-kita-tip-text], a[title], button[title]";
  let current=null, previousDescription=null;
  function hide() {
    if(current) {
      if(previousDescription===null) current.removeAttribute("aria-describedby");
      else current.setAttribute("aria-describedby",previousDescription);
    }
    current=null; previousDescription=null; tip.hidden=true;
  }
  function position() {
    if(!current || !current.isConnected) {hide();return;}
    const r=current.getBoundingClientRect();
    if(r.bottom<0 || r.top>window.innerHeight) {hide();return;}
    const w=tip.offsetWidth,h=tip.offsetHeight;
    tip.style.left=Math.max(8,Math.min(window.innerWidth-w-8,r.left+(r.width-w)/2))+"px";
    tip.style.top=Math.max(8,r.top-h-8>=8?r.top-h-8:Math.min(window.innerHeight-h-8,r.bottom+8))+"px";
  }
  function show(el) {
    if(!el || !workspace.contains(el)) return;
    const message=el.dataset.kitaTipText || el.getAttribute("title");
    if(!message) return;
    if(current===el) {position();return;}
    hide();
    el.dataset.kitaTipText=message;
    el.removeAttribute("title");
    current=el; previousDescription=el.getAttribute("aria-describedby");
    el.setAttribute("aria-describedby",[previousDescription,tip.id].filter(Boolean).join(" "));
    tip.textContent=message;
    tip.hidden=false;
    position();
  }
  workspace.addEventListener("pointerover",e=>{if(e.pointerType!=="touch")show(e.target.closest(selector));});
  workspace.addEventListener("pointerout",e=>{if(current && current.contains(e.target) && !current.contains(e.relatedTarget) && !current.matches(":focus"))hide();});
  workspace.addEventListener("focusin",e=>show(e.target.closest(selector)));
  workspace.addEventListener("focusout",e=>{if(current&&!current.contains(e.relatedTarget))hide();});
  workspace.addEventListener("click",e=>{const el=e.target.closest(".kita-help");if(el)show(el);});
  document.addEventListener("pointerdown",e=>{if(current&&!current.contains(e.target))hide();});
  document.addEventListener("keydown",e=>{if(e.key==="Escape")hide();});
  window.addEventListener("resize",hide);
  window.addEventListener("scroll",hide,true);
})();
