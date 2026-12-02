/* Project author: Oluwamayowa */

(() => {
  'use strict';
  const app=document.getElementById('auditForm');if(!app)return;
  const csrf=document.querySelector('meta[name="csrf-token"]').content;
  const status=document.getElementById('saveStatus');
  const progress=document.getElementById('progressBar');
  const progressLabel=document.getElementById('progressLabel');
  const key=app.dataset.storageKey;
  let timer=null,queue=Promise.resolve(),dirty=false,lastServerCount=Number(progress.value);
  const cards=Array.from(app.querySelectorAll('.question-card'));
  let baselinePageAnswered=cards.filter(c=>c.querySelector('input[type="radio"]:checked')).length;
  const savedDialog=document.getElementById('saveModal');
  const dialogButton=document.getElementById('saveModalClose');
  const dialogMessage=document.getElementById('saveModalMessage');

  function banner(msg,bad=false){status.textContent=msg;status.classList.toggle('save-error',bad);}
  function answers(){
    const out={};cards.forEach(card=>{const picked=card.querySelector('input[type="radio"]:checked');
      out[card.dataset.questionId]={status:picked?.value||'',notes:card.querySelector('.question-notes').value};});return out;
  }
  function persistLocal(){
    try { localStorage.setItem(key,JSON.stringify({answers:answers(),savedAt:Date.now()}));return true;}
    catch(e){banner('Device storage unavailable — keep this page open until online.',true);return false;}
  }
  function localRemove(){try{localStorage.removeItem(key);}catch(_){}}
  function recount(){
    const onPage=cards.filter(c=>c.querySelector('input[type="radio"]:checked')).length;
    const count=Math.min(Number(progress.max),Math.max(0,lastServerCount+onPage-baselinePageAnswered));
    progress.value=count;progressLabel.textContent=`${count}/${progress.max}`;
    app.querySelectorAll('.question-group').forEach(section=>{
      const groupCards=section.querySelectorAll('.question-card');
      const answered=Array.from(groupCards).filter(c=>c.querySelector('input[type="radio"]:checked')).length;
      const state=answered===0?'Not started':answered===groupCards.length?'Completed':'In progress';
      section.querySelector('.group-count').textContent=`${answered}/${groupCards.length} answered · ${state}`;
    });
  }
  function recoverLocal(){
    let stored;try{stored=JSON.parse(localStorage.getItem(key)||'null');}catch(_){return;}
    if(!stored?.answers)return;
    cards.forEach(card=>{
      const record=stored.answers[card.dataset.questionId];if(!record)return;
      card.querySelectorAll('input[type="radio"]').forEach(input=>{input.checked=input.value===record.status;});
      card.querySelector('.question-notes').value=record.notes||'';
    });
    dirty=true;recount();banner(navigator.onLine?'Restored an unsynced draft; saving…':'Offline draft restored on this device.',!navigator.onLine);
    if(navigator.onLine)setTimeout(()=>{saveNow().catch(()=>{});},200);
  }
  async function postJson(url,body){
    const response=await fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(body)});
    let data={};try{data=await response.json();}catch(_){throw new Error('Server returned an unexpected response.');}
    if(!response.ok)throw new Error(data.error||'Request failed');return data;
  }
  function saveNow(){
    clearTimeout(timer);
    queue=queue.catch(()=>{}).then(async()=>{
      if(!dirty)return;
      if(!navigator.onLine){banner('Saved on this device. Will sync when connection returns.',true);throw new Error('No internet connection; changes are stored on this device.');}
      const snapshot=answers();dirty=false;banner('Saving…');
      try{
        const data=await postJson(app.dataset.saveUrl,{answers:snapshot});
        lastServerCount=Number(data.answered);
        baselinePageAnswered=Object.values(snapshot).filter(a=>a.status).length;
        if(!dirty){localRemove();banner('Saved to server ✓');}else banner('Saving latest changes…');
        if(data.sections) data.sections.forEach(part=>{
          const label=app.parentElement.querySelector(`[data-checklist-progress="${part.key}"]`);
          if(label){label.classList.remove('status-completed','status-in-progress','status-not-started');
            label.classList.add('status-'+part.status.toLowerCase().replace(/ /g,'-'));
            label.textContent=(part.key==='annex'?'Annex A':'ISMS Clause')+': '+part.status+' ('+part.answered+'/'+part.total+')';}
        });
        recount();if(dirty)queueMicrotask(()=>{saveNow().catch(()=>{});});
      }catch(e){dirty=true;persistLocal();banner('Save pending — '+e.message,true);throw e;}
    });
    return queue;
  }
  function scheduleSave(){dirty=true;persistLocal();recount();banner(navigator.onLine?'Unsaved changes':'Saved locally (offline)',!navigator.onLine);
    clearTimeout(timer);timer=setTimeout(()=>{saveNow().catch(()=>{});},1000);}
  cards.forEach(card=>{
    card.querySelectorAll('input[type="radio"]').forEach(input=>input.addEventListener('change',scheduleSave));
    card.querySelector('.question-notes').addEventListener('input',scheduleSave);
  });
  recoverLocal();
  async function forceSave(){
    clearTimeout(timer);dirty=true;persistLocal();await saveNow();
  }
  function showSaveDialog(message){
    dialogMessage.textContent=message;savedDialog.hidden=false;
    return new Promise(resolve=>{
      function close(){savedDialog.hidden=true;dialogButton.removeEventListener('click',close);resolve();}
      dialogButton.addEventListener('click',close);dialogButton.focus();
    });
  }
  document.getElementById('saveBtn')?.addEventListener('click',async()=>{
    try{await forceSave();await showSaveDialog('Your latest answers have been saved securely to the server.');}
    catch(err){if(!navigator.onLine)await showSaveDialog('Your answers are saved on this device but have not reached the server. Reconnect to the internet to synchronize.');else window.alert('Could not save to server: '+err.message);}
  });
  document.getElementById('saveExitBtn')?.addEventListener('click',async()=>{
    try{await forceSave();await showSaveDialog('Your progress has been saved. You can resume using your private client link.');location.assign(app.dataset.homeUrl);}
    catch(err){if(!navigator.onLine)await showSaveDialog('Your changes are stored on this device only. Keep this tab and return online to synchronize before leaving.');else window.alert('Save failed: '+err.message);}
  });
  document.getElementById('nextTabBtn')?.addEventListener('click',async event=>{
    // The browser clears event.currentTarget after the async click handler yields.
    // Capture the destination before awaiting the save request.
    const destination=event.currentTarget?.dataset.nextUrl;
    if(!destination){window.alert('The next checklist link is missing. Refresh this page.');return;}
    try{await forceSave();location.assign(destination);}catch(err){window.alert('Could not switch checklists: '+err.message);}
  });
  document.getElementById('reviewBtn')?.addEventListener('click',async event=>{
    const destination=event.currentTarget?.dataset.reviewUrl;
    if(!destination){window.alert('The review link is missing. Refresh this page.');return;}
    try{await forceSave();location.assign(destination);}catch(err){window.alert('Please reconnect to save your answers before reviewing: '+err.message);}
  });
  function fileChip(file,holder){
    const chip=document.createElement('div');chip.className='file-chip';chip.dataset.fileId=file.id;
    const name=document.createElement('span');name.textContent='📄 '+file.name;
    const btn=document.createElement('button');btn.type='button';btn.className='remove-attachment';btn.textContent='×';btn.setAttribute('aria-label','Remove '+file.name);
    btn.dataset.url=app.dataset.uploadUrl.replace(/\/upload$/,'/attachment/'+file.id+'/delete');chip.append(name,btn);holder.append(chip);
  }
  app.querySelectorAll('.evidence-input').forEach(input=>input.addEventListener('change',async()=>{
    const files=Array.from(input.files||[]),qid=input.dataset.questionId;
    const holder=Array.from(app.querySelectorAll('[data-attachments-for]')).find(el=>el.dataset.attachmentsFor===qid);
    if(!holder)return;
    try{
      await forceSave();
      for(const file of files){
        banner('Uploading '+file.name+'…');const body=new FormData();body.append('question_id',qid);body.append('file',file);
        const response=await fetch(app.dataset.uploadUrl,{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrf},body});
        const data=await response.json();if(!response.ok)throw new Error(data.error||'Upload failed');fileChip(data,holder);
      }
      banner('Supporting evidence uploaded ✓');
    }catch(err){banner('Upload failed',true);window.alert('Evidence upload failed: '+err.message);}
    finally{input.value='';}
  }));
  app.addEventListener('click',async event=>{
    const btn=event.target.closest('.remove-attachment');if(!btn)return;
    if(!confirm('Remove this evidence file?'))return;btn.disabled=true;
    try{
      const response=await fetch(btn.dataset.url,{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrf}});
      const data=await response.json();if(!response.ok)throw new Error(data.error||'Could not remove evidence');
      btn.closest('.file-chip')?.remove();banner('Evidence removed ✓');
    }catch(err){btn.disabled=false;window.alert(err.message);}
  });
  addEventListener('online',()=>{if(dirty)saveNow().catch(()=>{});});
  addEventListener('offline',()=>{if(dirty)banner('Offline: changes are saved on this device.',true);});
  addEventListener('beforeunload',event=>{if(dirty && navigator.onLine){event.preventDefault();event.returnValue='';}});
})();

