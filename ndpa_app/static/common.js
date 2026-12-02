/* Project author: Oluwamayowa */
(() => {
  const button=document.getElementById('backToTop');
  if(button){
    const check=()=>{button.classList.toggle('show',scrollY>450);};
    addEventListener('scroll',check,{passive:true});check();
    button.addEventListener('click',()=>scrollTo({top:0,behavior:'smooth'}));
  }
  // On the client home, show a confirmation dialog for the saved contact details.
  const saved=Array.from(document.querySelectorAll('.alert-success')).find(el=>el.textContent.includes('Contact information saved.'));
  if(saved){
    const backdrop=document.createElement('div');backdrop.className='modal-backdrop';
    const card=document.createElement('div');card.className='modal-card';card.setAttribute('role','dialog');card.setAttribute('aria-modal','true');
    const title=document.createElement('h2');title.textContent='Saved successfully';
    const body=document.createElement('p');body.textContent='Your contact details have been saved.';
    const close=document.createElement('button');close.type='button';close.className='button button-primary wide';close.textContent='OK';
    close.addEventListener('click',()=>backdrop.remove());card.append(title,body,close);backdrop.append(card);document.body.append(backdrop);close.focus();
  }
})();
