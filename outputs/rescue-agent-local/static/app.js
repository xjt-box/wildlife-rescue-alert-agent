'use strict';
const $ = id => document.getElementById(id);
const form = $('event-form');
let page = 1, total = 0, activeId = null, detailSequence = 0, busy = false;
const riskLabels = {unknown:'未知 / 待核实',no_injury_reported:'报告称无人受伤（待核实）',possible_danger:'报告有人受伤或存在紧迫危险（待核实）'};
const storageKey = 'rescue-demo-pending-submission';
let pending = null;
try { pending = JSON.parse(sessionStorage.getItem(storageKey) || 'null'); } catch { sessionStorage.removeItem(storageKey); }

function notice(message, error=false) {
  const target = $('status-message'); target.textContent = message; target.className = error ? 'notice error' : 'notice'; target.hidden = !message;
}
function dateText(value) {
  return value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}) : '待补充';
}
async function api(path, options={}) {
  const controller = new AbortController(); const timer = setTimeout(() => controller.abort(),15000);
  try {
    const response = await fetch(path,{...options,signal:controller.signal,cache:'no-store'});
    const data = await response.json();
    if (!response.ok) { const error = new Error(data.error?.message || '请求失败'); error.status=response.status; error.fields=data.error?.fields; throw error; }
    return data;
  } finally { clearTimeout(timer); }
}
function markErrors(fields={}) {
  for (const el of form.querySelectorAll('[data-error]')) { const key=el.dataset.error; el.textContent=fields[key] || ''; const control=form.elements.namedItem(key); if (control) control.setAttribute('aria-invalid',fields[key]?'true':'false'); }
}
function lockForm(locked) {
  for(const el of form.querySelectorAll('input,textarea,select')) el.disabled=locked;
  $('save-button').disabled=busy;
  $('save-button').textContent=busy?'正在保存…':(pending?'核对并重试本次保存':'登记并保存');
}
function payloadFromForm() {
  const observed=$('observed_at').value;
  return {description:$('description').value,location_label:$('location_label').value.trim() || null,
    observed_at:observed ? observed + ':00+08:00' : null, reported_by:$('reported_by').value.trim() || null,
    animal_description:$('animal_description').value.trim() || null,
    quantity:$('quantity').value===''?null:Number($('quantity').value),personnel_risk:$('personnel_risk').value};
}
function updateUrgent() { $('urgent-note').hidden=$('personnel_risk').value!=='possible_danger'; }
function updateCount() { $('description-count').textContent=`${Array.from($('description').value).length} / 2000`; }

form.addEventListener('submit',async event => {
  event.preventDefault(); if(busy) return; markErrors();
  if(!pending) {
    const payload=payloadFromForm(); const fields={};
    if(!payload.description.trim()) fields.description='请填写事件描述。';
    if(Array.from(payload.description).length>2000) fields.description='最多填写2000字。';
    if(payload.quantity!==null && (!Number.isInteger(payload.quantity)||payload.quantity<1||payload.quantity>999)) fields.quantity='数量须为1至999的整数，未知可留空。';
    if(Object.keys(fields).length) { markErrors(fields); notice('请检查标记字段，内容尚未保存。',true); form.elements.namedItem(Object.keys(fields)[0]).focus(); return; }
    let draftSubmission=null; busy=true; lockForm(true);
    try { draftSubmission=await window.intakeUI?.submission(payload); }
    catch(error){notice(error.message,true);return;}
    finally {busy=false;lockForm(false);}
    pending=draftSubmission || {key:crypto.randomUUID(),payload};
    try { sessionStorage.setItem(storageKey,JSON.stringify(pending)); } catch { /* In-memory retry still uses the same key. */ }
  }
  busy=true; lockForm(true); window.intakeUI?.pendingChanged(Boolean(pending),true); notice('正在核对并保存，本次操作不会派发救护任务。');
  try {
    const result=await api('/api/v1/events',{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':pending.key,...(pending.intake?{'X-Intake-Draft':pending.intake.id,'X-Intake-Capability':pending.intake.capability}:{})},body:JSON.stringify(pending.payload)});
    await acceptRegistration(result);
  } catch(error) {
    if(!pending?.intake && error.status && error.status<500 && error.status!==409) {
      pending=null;sessionStorage.removeItem(storageKey);markErrors(error.fields);
      notice(error.message,true);
    } else {
      notice('尚未确认保存结果。已保留本次内容和提交标识；恢复连接后点击“核对并重试本次保存”，不会因重试重复创建。',true);
    }
  } finally { busy=false; lockForm(Boolean(pending)); window.intakeUI?.pendingChanged(Boolean(pending)); }
});

async function acceptRegistration(result) {
  const savedId=result.data.public_id;
  pending=null;
  try {sessionStorage.removeItem(storageKey);} catch {}
  window.intakeUI?.saved(savedId);
  form.reset(); updateCount(); updateUrgent();
  notice(`${result.replayed?'已核对原保存结果':'保存成功'}：${savedId}，状态为待核实。尚未安排救护任务。`);
  page=1; await loadList(); await window.stageUI.openEvent(savedId,'verify');
}
window.registrationUI={
  pending:()=>pending,
  async check(){
    if(busy||!pending)return;
    busy=true;lockForm(true);window.intakeUI?.pendingChanged(true,true);
    try {
      const result=await api('/api/v1/submissions/'+encodeURIComponent(pending.key));
      await acceptRegistration({...result,replayed:true});
    } catch(error) {
      notice(error.status===404?'暂未查到原登记。已保留原内容和提交标识，请继续核对，勿重复新建。':'未能核对原登记。已保留原内容和提交标识，请稍后重试。',true);
    } finally {busy=false;lockForm(Boolean(pending));window.intakeUI?.pendingChanged(Boolean(pending));}
  }
};

async function loadList() {
  $('refresh-button').disabled=true; $('refresh-button').textContent='正在加载…'; $('list-error').hidden=true;
  try {
    const result=await api(`/api/v1/events?page=${page}&page_size=20`); const data=result.data;total=data.total;
    window.stageUI?.list(data);
    $('event-total').textContent=String(total);$('event-list').replaceChildren();
    for(const item of data.items) {
      const row=document.createElement('tr');row.dataset.eventId=item.public_id;if(item.public_id===activeId)row.classList.add('selected');
      const values=[item.public_id,item.description,item.location_label || '待补充'];
      for(const value of values){const cell=document.createElement('td');cell.textContent=value;cell.title=value;row.append(cell);}
      const statusCell=document.createElement('td');const tag=document.createElement('span');tag.className='tag';tag.textContent=item.coordination_status==='closed'?'已协调结案':item.coordination_status==='pending_review'?'待结案审阅':'待核实';statusCell.append(tag);row.append(statusCell);
      const time=document.createElement('td');time.textContent=dateText(item.created_at);row.append(time);
      const actions=document.createElement('td');const view=document.createElement('button');view.type='button';view.className='link-button';view.textContent='查看';view.setAttribute('aria-label',`查看事件 ${item.public_id}`);view.addEventListener('click',()=>window.stageUI.openEvent(item.public_id,'verify'));actions.append(view);row.append(actions);$('event-list').append(row);
    }
    $('list-empty').hidden=data.items.length>0;$('page-label').textContent=`第 ${page} 页 · 共 ${total} 条`;
    $('prev-page').disabled=page<=1;$('next-page').disabled=page*20>=total;
  } catch {
    $('list-error').textContent='列表加载失败，当前展示可能不是最新记录。请点击刷新列表重试。';$('list-error').hidden=false;
  } finally { $('refresh-button').disabled=false;$('refresh-button').textContent='刷新列表'; }
}
async function showDetail(id, preserveReview=false) {
  const sequence=++detailSequence;$('detail-error').hidden=true;
  window.stageUI?.loading(id);
  detailReady=false; invalidateResources(); updateReviewLock();
  window.taskUI?.invalidate();
  window.handoverUI?.invalidate();
  window.closureUI?.invalidate();
  try {
    const result=await api('/api/v1/events/'+encodeURIComponent(id)); if(sequence!==detailSequence || window.stageUI&&!window.stageUI.accepts(id))return;
    const data=result.data;activeId=data.public_id;
    const original=data; const latest=data.reviews.at(-1);
    Object.assign(data,data.current_facts);
    $('coordination-tag').textContent=data.coordination.status==='closed'?'已协调结案':data.coordination.status==='pending_review'?'待结案审阅':'协调未结案';
    $('event-id').textContent=data.public_id;$('event-facts').replaceChildren();
    const facts=[['观察时间',dateText(data.observed_at),'observed_at'],['地点',data.location_label || '待补充','location_label'],['动物描述',data.animal_description || '待核实','animal_description'],['数量',data.quantity===null?'未知':`${data.quantity}`,'quantity'],['人员情况',reviewRiskLabels[data.personnel_risk],'personnel_risk'],['报告来源',data.reported_by || '待补充'],['登记时间',dateText(data.created_at)]];
    for(const [label,value,key] of facts){const dt=document.createElement('dt');const dd=document.createElement('dd');dt.textContent=label;dd.textContent=value+(key ? (latest?.verified_fields.includes(key)?' · 本次人工已核实':' · 待核实'):'');$('event-facts').append(dt,dd);}
    $('raw-report').textContent=data.reports[0]?.raw_text || data.description;
    renderIntakeAdoption(data.intake_adoption);
    const audit=data.timeline[0];$('audit-line').textContent=`${dateText(audit?.created_at || data.created_at)} · 本地演示值班员 · ${audit?.request_id || ''}`;
    $('detail-empty').hidden=true;$('event-detail').hidden=false;
    renderReview(original,preserveReview); detailReady=true; updateReviewLock();
    window.taskUI?.show(data);
    window.closureUI?.show(data);
    window.stageUI?.loaded(data);
    await window.handoverUI?.show(data);
    for(const row of $('event-list').children)row.classList.toggle('selected',row.dataset.eventId===activeId);
  } catch {
    if(sequence!==detailSequence)return;
    window.stageUI?.failed(id);
    $('detail-error').textContent='事件详情加载失败；下方如有旧内容，仍属于其原编号。请重新点击查看。';$('detail-error').hidden=false;
  }
}
const reviewLabels={location_label:'地点',observed_at:'观察时间（北京时间）',animal_description:'动物描述',quantity:'数量',personnel_risk:'人员安全情况'};
const reviewRiskLabels={unknown:'未知',no_injury_reported:'无人受伤',possible_danger:'有人受伤或存在紧迫危险'};
let reviewVersion=0, reviewEvent=null, reviewBusy=false, detailReady=false, coordinationClosed=false, resourceSequence=0;
const reviewStorageKey='rescue-demo-pending-review';
let pendingReview=null;
try {pendingReview=JSON.parse(sessionStorage.getItem(reviewStorageKey)||'null');} catch {sessionStorage.removeItem(reviewStorageKey);}
for(const [key,label] of Object.entries(reviewLabels)) {
  const field=document.createElement('div');field.className='field';
  const title=document.createElement('label');title.htmlFor='review-'+key;title.textContent=label;field.append(title);
  const input=document.createElement(key==='personnel_risk'?'select':'input');input.id='review-'+key;input.name=key;
  if(key==='personnel_risk')for(const [value,text] of Object.entries(reviewRiskLabels)){const o=document.createElement('option');o.value=value;o.textContent=text;input.append(o);}
  else if(key==='quantity'){input.type='number';input.min='1';input.max='999';input.step='1';}
  else if(key==='observed_at')input.type='datetime-local';
  else input.maxLength=200;
  field.append(input);
  const checkLabel=document.createElement('label');checkLabel.className='verify-check';
  const check=document.createElement('input');check.type='checkbox';check.id='verify-'+key;checkLabel.append(check,document.createTextNode('本次已核实此项'));field.append(checkLabel);$('review-fields').append(field);
}
function reviewNotice(message,error=false){$('review-message').hidden=!message;$('review-message').className=error?'notice error':'notice';$('review-message').textContent=message;}
function updateReviewLock(){
  const locked=reviewBusy || Boolean(pendingReview) || !detailReady || coordinationClosed;
  for(const el of $('review-form').querySelectorAll('input,select,textarea'))el.disabled=locked;
  $('save-review').disabled=reviewBusy || !detailReady || coordinationClosed && !pendingReview || Boolean(pendingReview && pendingReview.eventId!==activeId);
  $('save-review').textContent=reviewBusy?'正在保存…':pendingReview?'使用原内容核对并重试':'保存核实记录';
  $('reload-review').disabled=reviewBusy || Boolean(pendingReview);
  $('query-resources').disabled=!detailReady;
}
function renderIntakeAdoption(evidence){
  const host=$('intake-adoption-detail');host.replaceChildren();
  const line=text=>{const p=document.createElement('p');p.textContent=text;host.append(p);};
  if(!evidence){line('本事件没有保存接报采用依据；可能为直接人工登记或历史记录，不能据此推断是否使用过草稿。');return;}
  line(`草稿 ${evidence.draft_id} · 版本 ${evidence.revision} · ${dateText(evidence.created_at)}\n人工采用记录，不代表事实已核实。`);
  for(const [i,text] of evidence.messages.entries())line(`原话 T${i+1}：${text}`);
  if(evidence.copy_source)line(`来源：草稿副本 · 副本标注时间 ${dateText(evidence.copy_source.saved_at)}。副本内容及时间未经核实，恢复时创建了新草稿。`);
  const states={reported:'原话候选',manual:'人工修正',missing:'未提供',ambiguous:'含糊待核',conflict:'存在冲突'};
  for(const [key,label] of Object.entries(reviewLabels)){
    const field=evidence.candidates[key];if(!field)continue;
    const value=field.value==null?'未知':key==='personnel_risk'?(reviewRiskLabels[field.value]||field.value):String(field.value);
    line(`${label}：${value} · ${states[field.state]||'待核'}${evidence.explicit_unknown.includes(key)?' · 人工明确未知':''}`);
    for(const ref of field.evidence||[])line(`引用 ${ref.turn_id} [${ref.start}, ${ref.end})：${ref.quote}`);
  }
  line(`操作者：${evidence.actor} · 登记请求：${evidence.request_id}\n后续事实变化请查看核实历史。`);
  if(!Array.isArray(evidence.history)){line('本记录未保存草稿操作历史，无法从最终快照还原。');return;}
  line('草稿操作历史（只读）：仅记录成功提交的操作，不包含未确认输入或失败尝试。');
  const actions={append:'追加原话',extract:'提取候选',candidates:'更新候选',correct:'人工确认',prepare:'核对采用',discard:'丢弃草稿',restore_copy:'从副本新建（非原操作回放）'};
  const describe=(field,value)=>`${value.value==null?'未知':field==='personnel_risk'?(reviewRiskLabels[value.value]||value.value):String(value.value)} · ${states[value.state]||'待核'}${value.explicit_unknown?' · 人工明确未知':''}`;
  for(const item of evidence.history){
    line(`版本 ${item.revision} · ${actions[item.action]||'草稿操作'} · ${dateText(item.created_at)}${item.turn_id?' · 原话 '+item.turn_id:''}\n请求：${item.request_id}`);
    for(const [field,change] of Object.entries(item.changes||{})){
      if(!reviewLabels[field])continue;
      line(`${reviewLabels[field]}：${describe(field,change.before)} → ${describe(field,change.after)}`);
      for(const ref of change.after.evidence||[])line(`本次引用 ${ref.turn_id} [${ref.start}, ${ref.end})：${ref.quote}`);
    }
  }
}
function renderReview(data,preserve){
  coordinationClosed=data.coordination.status==='closed';
  const same=reviewEvent===data.public_id;reviewVersion=data.record_version;reviewEvent=data.public_id;
  $('fact-version').textContent=`记录版本 ${reviewVersion}`;
  if(!preserve || !same){
    const restored=pendingReview?.eventId===reviewEvent?pendingReview.payload:null;
    const values=restored?.facts || data.current_facts;
    for(const key of Object.keys(reviewLabels)){$('review-'+key).value=key==='observed_at' && values[key]?values[key].slice(0,16):(values[key]??'');$('verify-'+key).checked=(restored?.verified_fields || []).includes(key);}
    $('review-source').value=restored?.source || '';$('review-reason').value=restored?.reason || '';reviewNotice('');
  }
  if(coordinationClosed)reviewNotice('本次协调已结案，事实更正须先在结案区说明原因重新处理。');
  if(pendingReview)reviewNotice(`事件 ${pendingReview.eventId} 有一次结果未确认的核实提交，请查看该事件并使用原内容重试。`,true);
  $('review-history').replaceChildren();
  if(!data.reviews.length)$('review-history').textContent='尚无核实记录。';
  for(const review of data.reviews){
    const block=document.createElement('details');block.className='history-item';const title=document.createElement('summary');title.textContent=`版本 ${review.record_version} · ${dateText(review.created_at)} · 查看核实依据`;block.append(title);
    const intro=document.createElement('p');intro.textContent=`来源：${review.source}\n说明：${review.reason}\n操作者：本地演示值班员\n请求：${review.request_id}`;block.append(intro);
    for(const [key,label] of Object.entries(reviewLabels)){
      const line=document.createElement('p');const format=v=>key==='personnel_risk'?reviewRiskLabels[v]:key==='observed_at'?dateText(v):(v??'未知');
      line.textContent=`${label}：${format(review.before[key])} → ${format(review.facts[key])}；${review.verified_fields.includes(key)?'本次已核实':'待核实'}`;block.append(line);
    }
    $('review-history').append(block);
  }
}
$('reload-review').addEventListener('click',async()=>{await showDetail(activeId,true);if(detailReady)reviewNotice('已加载最新版本，原输入仍保留。请对照最新事实和历史，重新核对输入与勾选项再保存。');});
$('review-form').addEventListener('submit',async event=>{
  event.preventDefault();if(reviewBusy || !detailReady || pendingReview && pendingReview.eventId!==activeId)return;
  if(!pendingReview){
    const facts={};const verified=[];
    for(const key of Object.keys(reviewLabels)){
      const value=$('review-'+key).value;facts[key]=key==='quantity'?(value===''?null:Number(value)):key==='observed_at'?(value?value+':00+08:00':null):(value.trim()||null);
      if($('verify-'+key).checked)verified.push(key);
    }
    pendingReview={key:crypto.randomUUID(),eventId:activeId,payload:{expected_version:reviewVersion,facts,verified_fields:verified,source:$('review-source').value,reason:$('review-reason').value}};
    try{sessionStorage.setItem(reviewStorageKey,JSON.stringify(pendingReview));}catch{}
  }
  const submitted=pendingReview;reviewBusy=true;updateReviewLock();invalidateResources();reviewNotice('正在保存核实记录，原始报告保持可追溯。');
  try{
    const result=await api(`/api/v1/events/${submitted.eventId}/reviews`,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':submitted.key},body:JSON.stringify(submitted.payload)});
    pendingReview=null;sessionStorage.removeItem(reviewStorageKey);
    if(activeId===submitted.eventId){await showDetail(activeId);reviewNotice(`${result.replayed?'已核对原结果':'核实记录已保存'}，提交结果版本 ${result.data.record_version}。整体事件仍待核实，尚未派单。`);}
  }catch(error){
    if(error.status && error.status<500){pendingReview=null;sessionStorage.removeItem(reviewStorageKey);reviewNotice(error.message,true);}
    else reviewNotice('尚未确认核实保存结果，已锁定原内容。恢复连接后使用原内容核对并重试。',true);
  }finally{reviewBusy=false;updateReviewLock();}
});
function invalidateResources(){resourceSequence++;$('resource-results').replaceChildren();}
$('resource-category').addEventListener('change',invalidateResources);
$('query-resources').addEventListener('click',async()=>{
  invalidateResources();const sequence=resourceSequence;const id=activeId;const version=reviewVersion;const category=$('resource-category').value;
  if(!category){$('resource-results').textContent='请先人工选择能力类别。';return;}
  $('resource-results').textContent='正在查询合成资源…';
  try{
    const result=await api(`/api/v1/events/${id}/resources?category=${category}`);
    if(sequence!==resourceSequence || activeId!==id)return;
    const data=result.data;$('resource-results').replaceChildren();
    if(data.record_version!==version){$('resource-results').textContent='事件版本已变化，请重新加载详情后再查询。';return;}
    const note=document.createElement('p');note.className='detail-caption';note.textContent=`${id} · 版本 ${version} · 查询于 ${dateText(data.queried_at)}。全部为合成资料，未占用、未派单。`; $('resource-results').append(note);
    for(const item of data.items){const card=document.createElement('div');card.className='resource-item';const title=document.createElement('strong');title.textContent=`${item.name} · ${item.kind==='team'?(item.eligible?'可联系候选':'暂不推荐'):(item.eligible?'待接收确认':'暂不匹配')}`;
      const reasons=document.createElement('p');reasons.textContent=item.reasons.join('；');const source=document.createElement('p');source.className='detail-caption';source.textContent=`${item.resource_id} · 资料采集 ${dateText(item.observed_at)} · ${item.source}`;card.append(title,reasons,source);$('resource-results').append(card);}
  }catch{if(sequence===resourceSequence)$('resource-results').textContent='资源查询失败，请重试；本次未产生任何派单。';}
});
$('description').addEventListener('input',updateCount);$('personnel_risk').addEventListener('change',updateUrgent);
$('refresh-button').addEventListener('click',loadList);
$('prev-page').addEventListener('click',()=>{if(page>1){page--;loadList();}});
$('next-page').addEventListener('click',()=>{if(page*20<total){page++;loadList();}});
if(pending?.key && pending?.payload){
  for(const [key,value] of Object.entries(pending.payload)){const control=form.elements.namedItem(key);if(control)control.value=key==='observed_at' && value?value.slice(0,16):(value??'');}
  lockForm(true);notice('发现上次结果未确认的提交。请使用原内容核对重试，避免重复登记。',true);
}
updateCount();updateUrgent();loadList();
