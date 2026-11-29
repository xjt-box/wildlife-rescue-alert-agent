'use strict';
(() => {
  const store='rescue-demo-pending-closure';
  const labels={pending:'待结案审阅',confirmed:'已协调结案',withdrawn:'已撤回审阅',reopened:'已重新处理'};
  const branches={transferred:'已完成整批移交',not_found:'现场未找到动物',no_rescue_needed:'专业意见认为无需救护'};
  const actions={submit:'提交审阅',confirm:'人工确认结案',withdraw:'撤回审阅',reopen:'重新处理'};
  const controls={branch:'closure-branch',task_id:'closure-task',finding:'closure-finding',evidence_ref:'closure-evidence',followup:'closure-followup',responsible:'closure-responsible'};
  let eventId=null,eventVersion=0,current=null,ready=false,busy=false,sequence=0,checkSequence=0,pending=null;
  try{pending=JSON.parse(sessionStorage.getItem(store)||'null');}catch{sessionStorage.removeItem(store);}
  function message(value,error=false){$('closure-message').hidden=!value;$('closure-message').textContent=value;$('closure-message').className=error?'notice error':'notice';}
  function lock(){
    const disabled=!ready||busy||Boolean(pending);
    for(const el of $('closure-form').querySelectorAll('input,textarea,select,button'))el.disabled=disabled;
    for(const id of Object.values(controls))$(id).disabled=disabled||Boolean(current);
    $('submit-closure').disabled=disabled||Boolean(current);
    $('confirm-closure').disabled=disabled||current?.status!=='pending'||current?.basis_stale;
    $('withdraw-closure').disabled=disabled||current?.status!=='pending';
    $('reopen-closure').disabled=disabled||current?.status!=='confirmed';
    $('refresh-closures').disabled=!eventId||busy||Boolean(pending);
    $('retry-closure').hidden=!pending;$('retry-closure').disabled=busy||!ready||pending?.eventId!==eventId;
  }
  function invalidate(){sequence++;checkSequence++;ready=false;lock();}
  function formFields(){return Object.fromEntries(Object.entries(controls).map(([key,id])=>[key,$(id).value.trim()]));}
  async function checkConditions(){
    const token=++checkSequence,id=eventId,version=eventVersion;
    if(!ready)return;
    $('closure-gaps').textContent='正在检查已保存的结案依据…';
    try{
      const params=new URLSearchParams({branch:$('closure-branch').value,task_id:$('closure-task').value});
      const result=await api(`/api/v1/events/${id}/closure-check?${params}`);
      if(token!==checkSequence||id!==eventId)return;
      if(result.data.event_version!==version){$('closure-gaps').textContent='事件版本已变化，请刷新结案与详情。';return;}
      $('closure-gaps').textContent=(result.data.blockers.length?'尚缺条件：\n'+result.data.blockers.map(v=>'• '+v).join('\n'):'已保存业务条件满足；仍需核对下方结论材料和后续责任。')+(current?.basis_stale?'\n当前审阅依据已变化，请撤回并重新提交。':'');
    }catch{if(token===checkSequence)$('closure-gaps').textContent='条件查询失败，请刷新重试；提交时仍由服务端重新检查。';}
  }
  function show(data){
    sequence++;const same=eventId===data.public_id,previousId=current?.public_id,previousVersion=current?.record_version,previousEventVersion=eventVersion;
    eventId=data.public_id;eventVersion=data.record_version;
    current=data.coordination.records.find(r=>['pending','confirmed'].includes(r.status))||null;
    const priorTask=$('closure-task').value;
    $('closure-task').replaceChildren(new Option('请选择已完成任务',''));
    for(const task of data.tasks.filter(t=>t.status==='completed'))$('closure-task').append(new Option(task.public_id+' · '+task.team_name,task.public_id));
    $('closure-task').value=current?.fields.task_id||(same?priorTask:'')||data.tasks.find(t=>t.status==='completed')?.public_id||'';
    if(!same||previousId!==current?.public_id){
      for(const [key,id] of Object.entries(controls))if(key!=='task_id')$(id).value=current?.fields[key]||(key==='branch'?'transferred':'');
      $('closure-source').value='';$('closure-note').value='';message('');
    }
    if(current)for(const [key,id] of Object.entries(controls))$(id).value=current.fields[key];
    if(!same||previousVersion!==current?.record_version||previousEventVersion!==eventVersion||current?.basis_stale){$('closure-outcome').checked=false;$('closure-followup-verified').checked=false;}
    if(pending?.eventId===eventId){
      if(pending.payload.fields)for(const [key,id] of Object.entries(controls))$(id).value=pending.payload.fields[key];
      $('closure-source').value=pending.payload.source;$('closure-note').value=pending.payload.note;
    }
    $('closure-event-label').textContent=eventId;
    $('closure-summary').textContent=current?`${current.public_id} · ${labels[current.status]}\n${branches[current.fields.branch]}；后续责任：${current.fields.responsible}${current.basis_stale?'\n审阅依据后来已变化，不能沿用旧审阅确认。':''}\n协调结案不代表动物康复、放归或已发送外部通知。`:'本次协调尚未结案。请先核对现场结果与去向，再提交审阅。';
    $('closure-summary').textContent+='\n'+(current?.status==='confirmed'?'本次协调已结案。需要更正时，填写本次来源和重新处理原因，再点击“说明原因并重新处理”，原历史会保留。':current?.basis_stale?'下一步：填写撤回来源和原因，点击“撤回本次审阅”；重新核对最新业务依据后，再提交新的结案审阅。':current?.status==='pending'?'审阅已提交，尚未结案。请核对结论材料及后续责任，填写本次来源和说明，勾选两项核对声明，再点击“人工确认协调结案”。':'下一步：选择符合实际情况的结案分支和已完成任务，检查缺项，填写结论材料、后续安排、责任及来源说明，再点击“提交结案审阅”。');
    $('closure-history').replaceChildren();
    if(!data.coordination.records.length)$('closure-history').textContent='尚无结案审阅记录。';
    for(const record of data.coordination.records){
      const block=document.createElement('details');block.className='history-item';block.open=record.public_id===current?.public_id;
      const title=document.createElement('summary');title.textContent=`${record.public_id} · ${labels[record.status]}`;block.append(title);
      for(const entry of record.history){
        const p=document.createElement('p'),f=entry.snapshot.fields;
        p.textContent=`${actions[entry.action]} · ${dateText(entry.recorded_at)} · 本地演示值班员\n分支：${branches[f.branch]}；现场任务：${f.task_id}\n结论：${f.finding}\n材料引用：${f.evidence_ref}\n后续：${f.followup}\n责任：${f.responsible}\n操作来源：${entry.source}\n说明：${entry.note}\n结论核对：${entry.outcome_verified?'已声明':'未声明'}；责任核对：${entry.followup_verified?'已声明':'未声明'}\n结案记录版本：${entry.snapshot.record_version}；事实依据版本：${entry.snapshot.basis.event_version}\n${entry.request_id}`;block.append(p);
      }
      $('closure-history').append(block);
    }
    $('closure-empty').hidden=true;$('closure-workspace').hidden=false;ready=true;
    if(pending)message(`事件 ${pending.eventId} 有结果未确认的结案提交，请在该事件核对并重试。`,true);
    lock();checkConditions();
  }
  async function submit(snapshot){
    if(busy||!ready)return;
    pending=snapshot;try{sessionStorage.setItem(store,JSON.stringify(snapshot));}catch{}
    busy=true;lock();message('正在保存结案操作…');
    try{
      const result=await api(snapshot.path,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':snapshot.key},body:JSON.stringify(snapshot.payload)});
      pending=null;sessionStorage.removeItem(store);
      if(eventId===snapshot.eventId){
        await showDetail(eventId);await loadList();
        if(eventId===snapshot.eventId){const next={pending:'尚未结案，请核对材料及后续责任，填写本次来源和说明，勾选两项声明后，再点击“人工确认协调结案”。',confirmed:'本次协调已结案，原业务记录和历史保留；更正需先填写原因并重新处理。',withdrawn:'审阅已撤回，请按最新依据重新填写并提交审阅。',reopened:'本次协调已重新开放，请核对最新情况后继续处理；原结案历史保留。'}[result.data.status]||'';message(`${result.replayed?'已核对原结案回执':'结案操作已保存'}：${labels[result.data.status]}。${next}`);}
      }
    }catch(error){
      if(error.status&&error.status<500){pending=null;sessionStorage.removeItem(store);message(error.message,true);}
      else message('结案结果未确认，原请求已锁定。恢复后请核对并重试。',true);
    }finally{busy=false;lock();}
  }
  function prepare(action){
    if(!ready||busy||pending)return;
    const source=$('closure-source').value,note=$('closure-note').value;
    let path,payload;
    if(action==='submit'){
      if(current)return;
      path=`/api/v1/events/${eventId}/closures`;payload={expected_event_version:eventVersion,fields:formFields(),source,note};
    }else{
      if(!current)return;
      path=`/api/v1/closures/${current.public_id}/actions`;
      payload={action,expected_closure_version:current.record_version,expected_event_version:eventVersion,source,note,outcome_verified:$('closure-outcome').checked,followup_verified:$('closure-followup-verified').checked};
    }
    submit({key:crypto.randomUUID(),eventId,path,payload});
  }
  $('closure-form').addEventListener('submit',event=>{event.preventDefault();if(event.submitter?.id==='submit-closure')prepare('submit');});
  for(const action of ['confirm','withdraw','reopen'])$(action+'-closure').addEventListener('click',()=>prepare(action));
  for(const id of ['closure-branch','closure-task'])$(id).addEventListener('change',checkConditions);
  $('refresh-closures').addEventListener('click',()=>showDetail(eventId));
  $('retry-closure').addEventListener('click',()=>{if(pending?.eventId===eventId)submit(pending);});
  window.closureUI={show,invalidate};lock();
})();
