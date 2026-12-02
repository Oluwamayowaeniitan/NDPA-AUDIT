/* Project author: Oluwamayowa */
(() => {
  const data=JSON.parse(document.getElementById('customGroups').textContent);
  const tab=document.getElementById('itemTab'),kind=document.getElementById('itemKind'),group=document.getElementById('itemGroup');
  function refresh(){
    const section=kind.value==='section';
    document.getElementById('groupSelector').hidden=section;
    document.getElementById('evidenceLabel').hidden=section;
    document.getElementById('existingSelector').hidden=section;
    document.getElementById('itemNameLabel').firstChild.textContent=section?'Section name ':'Question text ';
    group.replaceChildren(...data[tab.value].map(name=>{const op=document.createElement('option');op.value=name;op.textContent=name;return op;}));
    group.required=!section;
  }
  tab.addEventListener('change',refresh);kind.addEventListener('change',refresh);refresh();
})();
