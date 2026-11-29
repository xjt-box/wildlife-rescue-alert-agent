'use strict';
(() => {
  const labels={pending:'待核实',confirmed:'已确认交接（人工核对）',voided:'已作废'};
  const actionLabels={create:'保存草稿',revise:'补充修改',confirm:'人工确认',void:'按依据作废'};
  const controls={institution_id:'handover-institution',animal_description:'handover-animal',quantity:'handover-quantity',received_at:'handover-time',sender:'handover-sender',receiver:'handover-receiver',evidence_ref:'handover-evidence'};
  const store='rescue-demo-pending-handover';
  let eventId=null,eventVersion=0,current=null,tasks=[],ready=false,closed=false,busy=false,sequence=0,pending=null;
  try{pending=JSON.parse(sessionStorage.getItem(store)||'null');}catch{sessionStorage.removeItem(store);}
  function message(value,error=false){$('handover-message').hidden=!value;$('handover-message').textContent=value;$('handover-message').className=error?'notice error':'notice';}
  function lock(){
    const disabled=!ready||busy||Boolean(pending)||closed;
    for(const el of $('handover-form').querySelectorAll('input,textarea,select,button'))el.disabled=disabled;
    for(const id of Object.values(controls))$(id).disabled=disabled||current?.status==='confirmed';
    $('handover-task').disabled=disabled||Boolean(current);
    $('save-handover').disabled=disabled||current?.status==='confirmed'||!tasks.length;
    $('confirm-handover').disabled=disabled||current?.status!=='pending';
    $('void-handover').disabled=disabled||!current;
    $('refresh-handovers').disabled=!eventId||busy||Boolean(pending);
    $('retry-handover').hidden=!pending;$('retry-handover').disabled=busy||!ready||pending?.eventId!==eventId;
  }
  function invalidate(){sequence++;ready=false;lock();}
  function formFields(){
    const fields={};
    for(const [key,id] of Object.entries(controls)){
      const value=$(id).value;
      fields[key]=key==='quantity'?(value===''?null:Number(value)):key==='received_at'?(value?(value.length===16?value+':00':value)+'+08:00':null):(value.trim()||null);
    }
    return fields;
  }
  function sameFields(a,b){return Object.keys(controls).every(k=>a[k]===b[k]);}
  async function show(data){
    const token=++sequence,same=eventId===data.public_id,oldId=current?.public_id,oldVersion=current?.record_version,oldEventVersion=eventVersion;
    eventId=data.public_id;eventVersion=data.record_version;closed=data.coordination.status==='closed';tasks=data.tasks.filter(t=>t.status==='completed');
    ready=false;lock();$('handover-event-label').textContent=eventId;
    try{
      const result=await api('/api/v1/institutions');if(token!==sequence)return;
      const previous=$('handover-institution').value;
      $('handover-institution').replaceChildren(new Option('未知 / 待确认',''));
      for(const institution of result.data)$('handover-institution').append(new Option(institution.name+' · '+(institution.category==='birds'?'鸟类':'哺乳类'),institution.resource_id));
      $('handover-institution').value=previous;
    }catch{if(token===sequence){message('接收机构资料加载失败，请刷新交接与详情重试。',true);$('handover-empty').textContent='机构资料暂不可用，请重试。';$('handover-workspace').hidden=false;$('handover-empty').hidden=false;}return;}
    if(token!==sequence)return;
    current=data.handovers.find(h=>h.status!=='voided')||null;
    const selected=$('handover-task').value;$('handover-task').replaceChildren(new Option(tasks.length?'请选择已完成任务':'暂无已完成现场任务',''));
    for(const task of tasks)$('handover-task').append(new Option(task.public_id+' · '+task.team_name,task.public_id));
    $('handover-task').value=current?.task_id || (same?selected:'') || tasks[0]?.public_id || '';
    if(!same || oldId!==current?.public_id){
      for(const [key,id] of Object.entries(controls)){const value=current?.fields[key];$(id).value=key==='received_at'&&value?value.slice(0,19):(value??'');}
      $('handover-source').value='';$('handover-note').value='';message('');
    }
    if(oldVersion!==current?.record_version || oldEventVersion!==eventVersion || !same){$('handover-object-verified').checked=false;$('handover-receipt-verified').checked=false;}
    if(pending?.eventId===eventId){
      if(pending.payload.fields)for(const [key,id] of Object.entries(controls)){const value=pending.payload.fields[key];$(id).value=key==='received_at'&&value?value.slice(0,19):(value??'');}
      $('handover-source').value=pending.payload.source;$('handover-note').value=pending.payload.note;
      if(pending.taskId)$('handover-task').value=pending.taskId;
    }
    $('save-handover').textContent=current?'保存补充修改':'保存交接草稿';
    const summary=data.handover_summary;
    if(summary.status==='confirmed'){
      const h=summary.record,f=h.fields;
      $('handover-summary').textContent=`${h.public_id} · ${labels.confirmed}\n去向：${h.institution_name}\n动物：${f.animal_description}；整批 ${f.quantity} 只\n接收：${dateText(f.received_at)}；移交方 ${f.sender}；接收方 ${f.receiver}\n确认来源：${h.confirmation_source}\n凭证引用：${f.evidence_ref}${h.facts_stale?'\n提示：事件事实后来已变化，请复核历史依据。':''}\n不代表动物治愈或事件结案。`;
    }else if(current?.status==='pending'){
      $('handover-summary').textContent=`${current.public_id} · 当前状态：待核实交接\n下一步：逐项核对交接字段、双方回执和凭证，在下方勾选两项核对声明，再点击“人工确认交接”。\n若修改了交接字段，先点“保存补充修改”，刷新后再确认。${current.facts_stale?'\n事件事实已变化，请核对最新数量和依据。':''}`;
    }else if(tasks.length){
      $('handover-summary').textContent='尚未保存交接记录。请先选择已完成的现场任务，填写实际接收信息并点击“保存交接草稿”；保存后仍需单独人工确认交接。';
    }else{
      $('handover-summary').textContent='当前没有已完成的现场任务，因此还不能建立交接。请先在“救护进度”完成现场任务，再返回本页记录并确认动物去向。';
    }
    $('handover-history').replaceChildren();if(!data.handovers.length)$('handover-history').textContent='尚无交接记录。';
    for(const h of data.handovers){
      const block=document.createElement('details');block.className='history-item';block.open=h.public_id===current?.public_id;
      const title=document.createElement('summary');title.textContent=`${h.public_id} · ${labels[h.status]} · ${h.institution_name||'接收机构待核实'}`;block.append(title);
      for(const entry of h.history){const p=document.createElement('p'),f=entry.snapshot.fields;
        p.textContent=`${actionLabels[entry.action]} · ${dateText(entry.recorded_at)} · 本地演示值班员\n来源：${entry.source}\n说明：${entry.note}\n机构：${entry.snapshot.institution_name||'未知'}；对象：${f.animal_description||'未知'}；数量：${f.quantity??'未知'}\n接收：${dateText(f.received_at)}；移交方：${f.sender||'未知'}；接收方：${f.receiver||'未知'}\n凭证引用：${f.evidence_ref||'未知'}\n整批对象核对：${entry.object_verified?'已声明':'未声明'}；接收依据核对：${entry.receipt_verified?'已声明':'未声明'}\n交接版本：${entry.snapshot.record_version} · 事件依据版本：${entry.snapshot.based_event_version}\n${entry.request_id}`;block.append(p);}
      $('handover-history').append(block);
    }
    $('handover-empty').hidden=true;$('handover-workspace').hidden=false;ready=true;
    if(closed)message('本次协调已结案，交接写入已锁定。更正请先说明原因重新处理。');
    if(pending)message(`事件 ${pending.eventId} 有一次结果未确认的交接提交，请在该事件使用原内容核对并重试。`,true);
    lock();
  }
  async function submit(snapshot){
    if(busy||!ready)return;
    pending=snapshot;try{sessionStorage.setItem(store,JSON.stringify(snapshot));}catch{}
    busy=true;lock();message('正在保存交接操作，不发送外部通知，不改变任务及结案状态。');
    try{
      const result=await api(snapshot.path,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':snapshot.key},body:JSON.stringify(snapshot.payload)});
      pending=null;sessionStorage.removeItem(store);
      if(eventId===snapshot.eventId){
        current=null;await showDetail(eventId);
        if(eventId===snapshot.eventId){const next=result.data.status==='pending'?'草稿尚未确认：逐项核对字段和凭证，勾选两项核对声明，再单独点击“人工确认交接”。':result.data.status==='confirmed'?'交接已确认；协调结案仍需在“结案归档”单独处理。':'本条记录已作废；如仍需交接，请依据最新现场资料重新建立记录。';message(`${result.replayed?'已核对原交接回执':'交接操作已保存'}：${result.data.public_id} · ${labels[result.data.status]}。${next}未发送外部通知。`);}
      }
    }catch(error){
      if(error.status&&error.status<500){pending=null;sessionStorage.removeItem(store);message(error.message,true);}
      else message('交接结果未确认，已锁定原内容。恢复后请核对并重试，不重复生成交接。',true);
    }finally{busy=false;lock();}
  }
  function prepare(button){
    if(!ready||busy||pending||!['save-handover','confirm-handover','void-handover'].includes(button))return;
    let payload,path,taskId=current?.task_id||$('handover-task').value;
    const source=$('handover-source').value,note=$('handover-note').value;
    if(button==='save-handover'&&!current){
      const task=tasks.find(t=>t.public_id===taskId);if(!task){message('请选择已完成的关联现场任务。',true);return;}
      payload={expected_event_version:eventVersion,expected_task_version:task.record_version,fields:formFields(),source,note};path=`/api/v1/tasks/${taskId}/handovers`;
    }else{
      if(!current)return;
      const action=button==='save-handover'?'revise':button==='confirm-handover'?'confirm':'void';
      if(action==='confirm'&&!sameFields(formFields(),current.fields)){message('交接字段有未保存修改，请先保存补充修改，再核对确认。',true);return;}
      const task=tasks.find(t=>t.public_id===taskId);
      payload={action,expected_handover_version:current.record_version,expected_event_version:eventVersion,expected_task_version:task?.record_version||current.based_task_version,source,note,object_verified:$('handover-object-verified').checked,receipt_verified:$('handover-receipt-verified').checked};
      if(action==='revise')payload.fields=formFields();path=`/api/v1/handovers/${current.public_id}/actions`;
    }
    submit({key:crypto.randomUUID(),eventId,taskId,path,payload,showSequence:sequence});
  }
  $('handover-form').addEventListener('submit',event=>{event.preventDefault();prepare(event.submitter?.id);});
  $('void-handover').addEventListener('click',()=>prepare('void-handover'));
  $('refresh-handovers').addEventListener('click',()=>showDetail(eventId));
  $('retry-handover').addEventListener('click',()=>{if(pending?.eventId===eventId)submit(pending);});
  window.handoverUI={show,invalidate};lock();
})();
