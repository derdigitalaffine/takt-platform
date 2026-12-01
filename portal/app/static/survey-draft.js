/* Encrypted, account-scoped server snapshots; explicit restore, no browser storage. */
(() => {
  const summary=document.getElementById('survey-editor-errors');
  if(summary){summary.focus();summary.scrollIntoView({block:'start'});}
  document.querySelectorAll('form[data-survey-draft]').forEach(form=>{
    const csrf=form.querySelector('[name="csrf"]');
    if(!csrf)return;
    const url='/umfragen/editor-entwurf/'+encodeURIComponent(form.dataset.surveyDraft);
    const bar=document.createElement('div');bar.className='col-12 small text-secondary';
    const status=document.createElement('span');status.setAttribute('role','status');
    const restore=document.createElement('button');restore.type='button';restore.className='btn btn-sm btn-outline-primary ms-2 d-none';restore.textContent='Entwurf wiederherstellen';
    const discard=document.createElement('button');discard.type='button';discard.className='btn btn-sm btn-outline-secondary ms-2 d-none';discard.textContent='Gesicherten Entwurf verwerfen';
    bar.append(status,restore,discard);form.insertBefore(bar,form.firstChild);
    let timer, pending=Promise.resolve(), saved=null, dirty=false, paused=true, submitting=false, bypass=false;
    const fields=()=>{
      if(form.taktAgentSerialize)form.taktAgentSerialize();
      const values={};
      for(const [k,v] of new FormData(form)){if(k!=='csrf'&&typeof v==='string')(values[k]??=[]).push(v);}
      return values;
    };
    const call=(op,payload)=>fetch(url,{method:'POST',credentials:'same-origin',signal:AbortSignal.timeout(12000),headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams({csrf:csrf.value,operation:op,payload:payload||''})}).then(r=>{if(!r.ok)throw Error('save');return r.json();});
    function save(){
      clearTimeout(timer);
      if(paused||!dirty||submitting)return;
      const snapshot=JSON.stringify(fields());dirty=false;
      status.textContent='Entwurf wird gesichert …';
      pending=pending.catch(()=>{}).then(()=>call('save',snapshot)).then(r=>{
        status.textContent='Entwurf gesichert · '+new Date(r.at).toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'});
      }).catch(()=>{dirty=true;status.textContent='Entwurf konnte nicht gesichert werden. Eingaben bleiben im Formular.';});
    }
    function changed(){dirty=true;if(paused||submitting)return;clearTimeout(timer);timer=setTimeout(save,650);}
    form.addEventListener('input',changed);form.addEventListener('change',changed);form.addEventListener('survey-editor-change',changed);
    function apply(values){
      // Older drafts had no option snapshot. Treat their editor view as unknown
      // so that participant proposals published in the meantime are preserved.
      if (form.id === "poll-form" && values.options_json && !values.options_snapshot) {
        const snapshot = form.elements.namedItem("options_snapshot");
        if (snapshot) snapshot.value = "";
      }
      for(const el of form.elements){
        if(!el.name||el.disabled||el.name==='csrf'||el.name==='question_id'||el.name==='kind'||el.name==='simple'||el.name==='return_tab')continue;
        if (form.id === "poll-form" && !values.suggestion_settings && /^(allow_suggestions|approve_suggestions|suggestion_notify_)/.test(el.name)) continue;
        const vs=values[el.name]||[];
        if(el.name==='options_json'||el.name==='questions_json'){if(form.surveyRestore&&vs.length)form.surveyRestore(vs[0]);continue;}
        if(el.type==='checkbox'||el.type==='radio')el.checked=vs.includes(el.value);
        else if(el.multiple)Array.from(el.options).forEach(o=>o.selected=vs.includes(o.value));
        else if(vs.length)el.value=vs[0];
      }
      const duration=form.querySelector('[name="duration"]');if(duration)duration.dispatchEvent(new Event("change"));
      form.dispatchEvent(new Event('survey-editor-change'));
    }
    function ready(){paused=false;restore.classList.add('d-none');discard.classList.add('d-none');}
    restore.addEventListener('click',()=>{if(dirty&&!confirm('Aktuelle Eingaben durch den gesicherten Entwurf ersetzen?'))return;apply(saved.fields);ready();status.textContent='Entwurf wiederhergestellt.';changed();});
    discard.addEventListener('click',()=>{if(!confirm('Gesicherten Entwurf verwerfen?'))return;call('discard').then(()=>{ready();status.textContent='Entwurf verworfen.';if(dirty)changed();}).catch(()=>{status.textContent='Entwurf konnte nicht verworfen werden.';});});
    fetch(url,{credentials:'same-origin',cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json();}).then(data=>{
      if(submitting)return;
      if(data&&data.fields&&!summary){saved=data;status.textContent='Gesicherten Entwurf wiederherstellen? Gespeichert am '+new Date(data.at).toLocaleString('de-DE');restore.classList.remove('d-none');discard.classList.remove('d-none');}
      else{ready();status.textContent='Persönliche Entwurfssicherung aktiv (14 Tage).';if(dirty||summary){dirty=true;changed();}}
    }).catch(()=>{ready();status.textContent='Entwurfssicherung momentan nicht verfügbar.';});
    form.addEventListener('submit',ev=>{
      if(bypass||ev.defaultPrevented)return;
      if(submitting){ev.preventDefault();return;}
      ev.preventDefault();clearTimeout(timer);
      const submitter=ev.submitter;
      // Save before navigating; successful server mutation deletes this snapshot.
      if(!paused){dirty=true;save();}
      submitting=true;
      // A resolved pending promise can resume while the original submit event is
      // still being dispatched (e.g. after a server validation error). Defer to
      // a new task so the browser does not ignore a re-entrant requestSubmit.
      pending.finally(()=>setTimeout(()=>{submitting=false;bypass=true;try{form.requestSubmit(submitter||undefined);}finally{bypass=false;}},0));
    });
    document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden')save();});
  });
})();
