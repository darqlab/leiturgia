/* Preparation-only refresh. Never replace the live preview/controls/slide strip. */
let preparationBase = _prepMeta ? JSON.parse(collectProgram()) : null;
let preparationLatest = null;
let preparationRefresh = null;

function updateCloudEditingToggle(){
  const button=document.getElementById('cloud-editing-toggle');
  if(button){const allowed=_prepMeta.cloud_editing_allowed!==false;
    button.textContent=allowed?'Block Cloud editing':'Allow Cloud editing';button.setAttribute('aria-pressed',String(allowed));}
}

function preparationDocument(document) {
  const roots=['church','date','pianist','song_leader'].filter(key=>window.document.getElementById(key));
  if (window.document.querySelector('.member-name')) roots.push('service_team');
  const fields=new Set(['item_id','type','title','part','participant','hymn_number','hymn_lang','lyrics_key','content',
    'font_size','text_align','part_font_size','url','media_type','autoplay','loop','mute','allotted_minutes','timed','enabled']);
  return {...Object.fromEntries(roots.filter(k=>k in document).map(k=>[k,document[k]])),
    service_programs:document.service_programs.map(program=>({id:program.id,name:program.name,time:program.time||'',
      items:program.items.map(item=>Object.fromEntries(Object.entries(item).filter(([key])=>fields.has(key))))}))};
}

async function preparationSnapshot() {
  const response=await fetch('/api/preparation/view',{cache:'no-store'});
  const snapshot=await response.json();
  if (!response.ok) throw new Error(snapshot.error?.message || 'Cannot read current local preparation.');
  if (snapshot.store_id!==_prepMeta.store_id) {
    preparationPause('Church host changed. Reload to continue. Your unsaved input is retained.');
    throw new Error('Church host changed.');
  }
  return snapshot;
}

function showPreparationNotice(message) {
  toast(message,'error');
}

function renderPreparationSnapshot(snapshot) {
  const editing=document.getElementById(_activeItemId);
  const editingId=editing?.dataset.itemId;
  const focused=document.activeElement;
  const focusedClass=focused?.classList ? [...focused.classList].find(name=>name.startsWith('item-')||name==='lyrics-query') : null;
  const searches=new Map([...document.querySelectorAll('#mainContainer .program-item')].map(item=>[item.dataset.itemId,{
    query:item.querySelector('.lyrics-query')?.value,
    hymn:item.querySelector('.item-hymn')?.value||'',key:item.querySelector('.lyrics-key')?.value||'',
  }]));
  const selection=typeof focused?.selectionStart==='number' ? [focused.selectionStart,focused.selectionEnd] : null;
  const main=document.querySelector('.main-content'), panel=document.querySelector('.slide-panel');
  const layout=document.querySelector('.page-layout');
  const scroll=[main.scrollTop,panel.scrollTop,layout.scrollTop];
  const activeProgram=_activeProgram;
  // Existing projection nodes and captured _projItem/_projStanzas remain snapshots.
  document.getElementById('mainContainer').innerHTML=snapshot.programs_html;
  document.querySelectorAll('#mainContainer .program-item').forEach(item=>{
    const search=searches.get(item.dataset.itemId),input=item.querySelector('.lyrics-query');
    if(input&&search&&search.hymn===(item.querySelector('.item-hymn')?.value||'')&&search.key===(item.querySelector('.lyrics-key')?.value||''))input.value=search.query||'';
  });
  document.querySelectorAll('.service-program').forEach(node=>{const lock=node.querySelector('.preparation-lock');if(lock)lock.disabled=_prepLockBusy.has(node.dataset.programId);});
  panel.querySelectorAll('.program-nav-item').forEach(node=>node.remove());
  panel.insertAdjacentHTML('beforeend',snapshot.navigation_html);
  document.querySelectorAll('.program-nav-item').forEach(node=>node.classList.toggle('active',node.dataset.programId===activeProgram));
  document.querySelectorAll('.service-program').forEach(node=>{node.style.display=node.dataset.programId===activeProgram?'':'none';});
  _activeItemId=null;
  if (editingId) {
    const item=[...document.querySelectorAll('#mainContainer .program-item')].find(node=>node.dataset.itemId===editingId);
    if (item) {
      _activeItemId=item.id;
      item.classList.add('item-editing');
      item.querySelector('.item-body')?.classList.add('open');
      item.querySelector('.item-chevron')?.classList.add('open');
      item.closest('.program-items').querySelectorAll('.program-item').forEach(node=>{node.style.display=node===item?'':'none';});
      const input=focusedClass ? item.querySelector('.'+CSS.escape(focusedClass)) : null;
      input?.focus({preventScroll:true});
      if (selection && input?.setSelectionRange) {try{input.setSelectionRange(...selection);}catch{}}
      if(focusedClass==='lyrics-query'&&input?.value)hymnalSuggest(input);
      if(item.dataset.itemType==='song')loadLyricsDisplay(item);
    }
  }
  for (const key of ['church','date','pianist','song_leader']) {
    const input=document.getElementById(key);if(input)input.value=snapshot.document[key]||'';
  }
  document.querySelectorAll('.member-name').forEach(input=>{input.value=snapshot.document.service_team?.find(member=>member.role===input.dataset.role)?.name||'';});
  _prepMeta={store_id:snapshot.store_id,document_revision:snapshot.document_revision,program_meta:snapshot.program_meta,
    cloud_editing_allowed:snapshot.cloud_editing_allowed};
  updateCloudEditingToggle();
  _populateLangSelects();
  preparationBase=JSON.parse(collectProgram());
  _prepDirty=false;
  main.scrollTop=scroll[0]; panel.scrollTop=scroll[1];layout.scrollTop=scroll[2];
  const liveId=_projItem?.dataset.itemId;
  const exists=liveId && snapshot.document.service_programs.some(program=>program.items.some(item=>item.item_id===liveId));
  if (liveId && !exists) showPreparationNotice('The live item was removed from the prepared program. Current output continues until you choose another item.');
  if(activeProgram){
    const strip=document.getElementById('slideStrip'),position=strip?.scrollLeft||0;
    Promise.resolve(buildSlideStrip(activeProgram)).then(()=>{if(strip)strip.scrollLeft=position;});
  }
}

async function refreshLocalPreparation() {
  if (!_prepMeta || preparationRefresh || _prepPending) return;
  if (_prepDirty) return;
  preparationRefresh=(async()=>{
    try {
      const snapshot=await preparationSnapshot();
      if (_prepDirty || _prepPending) return;
      if (!_prepPaused) renderPreparationSnapshot(snapshot);
    } catch(error) {showPreparationNotice(error.message);}
  })();
  try {await preparationRefresh;} finally {preparationRefresh=null;}
}

function preparationSummary(target,document) {
  target.replaceChildren();
  for (const program of document.service_programs) {
    const title=documentCreate('h4',program.name+(program.time?' · '+program.time:'')); target.append(title);
    const list=documentCreate('ol');
    for (const item of program.items) {
      const description=[item.title,item.part,item.participant,item.content?.slice(0,250),
        item.hymn_number?'Hymn '+item.hymn_number:'',item.allotted_minutes?item.allotted_minutes+' min':'',
        item.enabled===false?'Disabled':''].filter(Boolean).join(' · ');
      list.append(documentCreate('li',description || 'Unassigned item'));
    }
    target.append(list);
  }
}
function documentCreate(tag,text='') {const node=document.createElement(tag);node.textContent=text;return node;}

async function reconcilePreparationIntent() {
  if (!_prepPending) return true;
  const pending=_prepPending;
  const response=await fetch(`/api/preparation/requests/${encodeURIComponent(pending.key)}?created_at=${encodeURIComponent(pending.createdAt)}`,
    {cache:'no-store',headers:{'X-Preparation-Store':pending.storeId}});
  const receipt=await response.json();
  if (!response.ok) throw new Error(receipt.error?.message || 'Cannot check the saved request.');
  if (receipt.state==='committed') {
    _prepPending=null;
    if (pending.url==='/api/program') {
      _prepDirty=collectProgram()!==JSON.stringify(pending.body);
      preparationBase=pending.body;
    }
    document.getElementById('preparationRetry').hidden=true;
    showPreparationNotice('The previous request was saved to the local host. Review the latest program before continuing.');
    return true;
  }
  const canRetry=receipt.state==='not_found' && Date.now()-Date.parse(pending.createdAt)<=24*60*60*1000;
  document.getElementById('preparationRetry').hidden=!canRetry;
  showPreparationNotice(canRetry ? 'The original request was not found. You may retry that same request, or keep your input and review later.' :
    'The previous request is expired or unresolved. Keep your input and review it before creating a new save.');
  return false;
}

async function retryPreparationIntent() {
  const pending=_prepPending;
  if (!pending) return;
  try {
    if (!await reconcilePreparationIntent()) {
      _prepPaused=false;
      await preparationMutation(pending.url,pending.method,pending.body,pending);
      _prepDirty=pending.url==='/api/program' && collectProgram()!==JSON.stringify(pending.body);
      if (pending.url==='/api/program') preparationBase=pending.body;
    }
    _prepPaused=false;
    document.getElementById('preparationRetry').hidden=true;
    if (_prepDirty) await reviewPreparationChanges(); else await refreshLocalPreparation();
  } catch(error) {preparationPause(error.message);}
}

async function reviewPreparationChanges() {
  if (!_prepMeta) return;
  const dialog=document.getElementById('preparationReview');
  if(dialog.open)return;
  if (_prepDirty) preparationPause('Preparation is paused for review. Unsaved input is retained; apply reviewed changes or load the latest version before saving.',false);
  dialog.showModal();
  document.getElementById('preparationReviewError').textContent='Loading the latest saved program…';
  try {
    if (!await reconcilePreparationIntent()) {document.getElementById('preparationReviewError').textContent='The previous save must be resolved before applying another change.';return;}
    preparationLatest=await preparationSnapshot();
    preparationSummary(document.getElementById('preparationLatest'),preparationDocument(preparationLatest.document));
    preparationSummary(document.getElementById('preparationMine'),JSON.parse(collectProgram()));
    document.getElementById('preparationReviewError').textContent='';
  } catch(error) {document.getElementById('preparationReviewError').textContent=error.message;}
}

async function reloadPreparationLatest() {
  try {
    const snapshot=await preparationSnapshot();
    _prepPaused=false; _prepDirty=false;
    renderPreparationSnapshot(snapshot);
    document.getElementById('preparationReview').close();
  } catch(error) {document.getElementById('preparationReviewError').textContent=error.message;}
}

async function applyReviewedPreparation() {
  if (!preparationLatest) return;
  try {
    const mine=JSON.parse(collectProgram());
    const merged=mergePreparationEdits(preparationBase,mine,preparationDocument(preparationLatest.document));
    _prepMeta={store_id:preparationLatest.store_id,document_revision:preparationLatest.document_revision,program_meta:preparationLatest.program_meta};
    _prepPaused=false;
    const submitted=collectProgram();
    await preparationMutation('/api/program','POST',merged);
    preparationBase=merged;
    const snapshot=await preparationSnapshot();
    if (collectProgram()!==submitted) {
      _prepDirty=true;
      preparationPause('Reviewed changes were saved. New input is retained; review it before saving again.');
    } else {
      _prepDirty=false;
      renderPreparationSnapshot(snapshot);
    }
    document.getElementById('preparationReview').close();
    toast('Reviewed changes saved to local host','success');
  } catch(error) {
    preparationPause(error.message);
    document.getElementById('preparationReviewError').textContent=error.message;
  }
}

if (_prepMeta) {
  window.addEventListener('preparation:saved',event=>{
    preparationBase=event.detail.body;
    if (!_prepDirty && !_prepPaused) refreshLocalPreparation();
  });
  const changed=event=>{
    if (event?.store_id && event.store_id!==_prepMeta.store_id) {preparationPause('Church host changed. Reload to continue.');return;}
    if(typeof event?.cloud_editing_allowed==='boolean'){_prepMeta.cloud_editing_allowed=event.cloud_editing_allowed;updateCloudEditingToggle();}
    if(event?.source==='cloud'&&event.kind!=='availability'){
      const status=document.getElementById('cloud-update-status');
      if(status){status.hidden=false;status.textContent='Cloud updated program · '+new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});}
    }
    if (event?.request_id && _prepOwnRequests.has(event.request_id)) return;
    if (event?.document_revision<=_prepMeta.document_revision) return;
    if (!_prepDirty && !_prepPending) refreshLocalPreparation();
  };
  _socket.on('preparation:changed',changed);
  window.addEventListener('preparation:invalidate',()=>changed(null));
  setInterval(async()=>{
    if (document.hidden || _prepPending) return;
    try {
      const response=await fetch('/api/preparation/revision',{cache:'no-store'});
      if (!response.ok) return;
      const latest=await response.json();
      if (latest.store_id!==_prepMeta.store_id || latest.document_revision!==_prepMeta.document_revision) changed(latest);
    } catch {showPreparationNotice('Cannot check current preparation. Unsaved changes remain in this tab.');}
  },5000);
}
