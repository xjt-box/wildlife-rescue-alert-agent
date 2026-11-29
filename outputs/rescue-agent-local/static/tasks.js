'use strict';
(() => {
  const statuses={draft:'草稿',pending_acceptance:'待接单',accepted:'已接单',on_site:'已到场',completed:'现场任务完成',rejected:'已拒接',cancelled:'已取消',cancellation_pending:'等待停止确认'};
  const actionLabels={confirm:'确认内部演示任务',accept:'代录已接单',arrive:'代录已到场',complete:'记录现场结果并结束任务',reject:'代录拒接',cancel:'取消 / 申请停止',stop_confirmed:'记录停止确认并释放队伍',create_draft:'保存任务草稿'};
  const actions={draft:['confirm','cancel'],pending_acceptance:['accept','reject','cancel'],accepted:['arrive','cancel'],on_site:['complete','cancel'],cancellation_pending:['stop_confirmed']};
  const external=new Set(['accept','arrive','complete','reject','stop_confirmed']);
  const store='rescue-demo-pending-task';
  let eventId=null,eventVersion=0,currentTask=null,ready=false,closed=false,busy=false,teamSequence=0,pendingTask=null;
  let savedActionDefaults={taskId:null,source:'',happenedAt:''};
  let applySavedDefaults=false;
  try{pendingTask=JSON.parse(sessionStorage.getItem(store)||'null');}catch{sessionStorage.removeItem(store);}
  const localTime=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,19);
  function message(value,error=false){$('task-message').hidden=!value;$('task-message').className=error?'notice error':'notice';$('task-message').textContent=value;}
  function lock(){
    const disabled=!ready||busy||Boolean(pendingTask)||closed;
    for(const el of document.querySelectorAll('#task-draft-form input,#task-draft-form select,#task-draft-form textarea,#task-draft-form button,#task-action-form input,#task-action-form select,#task-action-form textarea,#task-action-form button'))el.disabled=disabled;
    $('refresh-tasks').disabled=!eventId||busy||Boolean(pendingTask);
    $('retry-task').hidden=!pendingTask;$('retry-task').disabled=!ready||busy||Boolean(pendingTask && pendingTask.eventId!==eventId);
  }
  function invalidate(){ready=false;teamSequence++;lock();}
  function hint(){
    const action=$('task-action').value;
    $('task-progress-verified').required=external.has(action);
    $('task-action-hint').textContent=(action==='confirm'?'本次仅确认任务并预留演示队伍，不发送外部通知。':action==='cancel'?'接单后取消需等待停止确认；期间队伍仍被占用。':action==='complete'?'本次记录现场结果并释放队伍，不代表动物治愈、已移交或事件结案。':'本次由值班员代录，须核对实际发生时间及回报依据；不模拟真实队伍登录。')+' 每条进度均需单独填写并保存。来源可沿用上一条记录；时间默认取录入时的当前时间，请按本次实际发生时间核对修改。说明需重写，核对声明不会沿用。';
  }
  function show(data){
    const same=eventId===data.public_id;eventId=data.public_id;eventVersion=data.record_version;ready=true;closed=data.coordination.status==='closed';
    $('task-event-label').textContent=eventId;$('task-empty').hidden=true;$('task-workspace').hidden=false;
    const oldTask=currentTask?.public_id,oldVersion=currentTask?.record_version;currentTask=data.tasks.find(t=>actions[t.status])||null;
    if(!same){$('task-draft-form').reset();$('task-action-form').reset();message('');}
    $('task-team').replaceChildren(new Option('重新查询当前队伍条件',''));$('task-team-note').textContent='资源查询结果有时效；确认时会再次检查。';
    $('task-draft-form').hidden=Boolean(currentTask);$('task-action-form').hidden=!currentTask;$('task-no-action').hidden=Boolean(currentTask);
    if(currentTask){
      const selected=$('task-action').value;$('task-action').replaceChildren();
      for(const action of actions[currentTask.status]){
        if(currentTask.facts_stale && !['cancel','reject','stop_confirmed'].includes(action))continue;
        $('task-action').append(new Option(actionLabels[action],action));
      }
      if([...$('task-action').options].some(o=>o.value===selected))$('task-action').value=selected;
      if(oldVersion!==currentTask.record_version || selected!==$('task-action').value)$('task-progress-verified').checked=false;
      const nextAction={draft:'确认内部演示任务',pending_acceptance:'记录接单',accepted:'记录到场',on_site:'记录现场结果',cancellation_pending:'记录停止确认'}[currentTask.status];
      $('task-action-context').textContent=`${currentTask.public_id} · 当前状态：${statuses[currentTask.status]} · ${currentTask.team_name}\n本次请${nextAction}；保存成功后，如需推进下一状态，还要再填写并保存下一条进度。${currentTask.facts_stale?'\n依据已变化，请停止旧安排后重新核对事实。':''}`;
      if(oldTask!==currentTask.public_id||!same){savedActionDefaults={taskId:currentTask.public_id,source:'',happenedAt:''};$('task-action-source').value='';$('task-action-note').value='';$('task-progress-verified').checked=false;$('task-happened-at').value=localTime();}
      else if(applySavedDefaults&&savedActionDefaults.taskId===currentTask.public_id){$('task-action-source').value=savedActionDefaults.source;$('task-happened-at').value=savedActionDefaults.happenedAt||localTime();$('task-action-note').value='';$('task-progress-verified').checked=false;}
      applySavedDefaults=false;
      hint();
    }
    $('task-history').replaceChildren();
    if(!data.tasks.length)$('task-history').textContent='尚无任务。';
    for(const task of data.tasks){
      const block=document.createElement('details');block.className='history-item';block.open=task===currentTask;
      const title=document.createElement('summary');title.textContent=`${task.public_id} · ${statuses[task.status]} · ${task.team_name}`;block.append(title);
      const confirmed=data.handovers?.find(h=>h.task_id===task.public_id&&h.status==='confirmed');
      const destination=confirmed?`${confirmed.institution_name} · ${confirmed.fields.quantity}只 · ${dateText(confirmed.fields.received_at)}（人工核对确认）`:'尚无已确认交接记录';
      const summary=document.createElement('p');summary.className='task-summary';summary.textContent=`任务版本：${task.record_version}；依据事件版本：${task.based_event_version}${task.facts_stale?'（依据已变化）':''}\n安排地点快照：${task.facts.location_label || '未知'}\n任务内容：${task.content}\n队伍占用：${task.resource_reserved?'已预留':'未占用'}；外部通知：未发送\n动物移交去向：${destination}`;
      if(task.facts_stale)summary.classList.add('task-warning');block.append(summary);
      for(const entry of task.history){const p=document.createElement('p');p.textContent=`${actionLabels[entry.action]}\n实际发生：${dateText(entry.happened_at)}；录入：${dateText(entry.recorded_at)}\n来源：${entry.source}；${entry.verified?'操作者声明已核对回报':'内部操作'}\n说明：${entry.note}\n本地演示值班员 · ${entry.request_id}`;block.append(p);}
      $('task-history').append(block);
    }
    if(closed)message('本次协调已结案，任务写入已锁定。更正请先在结案区说明原因重新处理。');
    if(pendingTask)message(`事件 ${pendingTask.eventId} 有一次结果未确认的任务提交。请在该事件使用原内容核对并重试。`,true);
    lock();
  }
  async function loadTeams(){
    const sequence=++teamSequence,id=eventId,category=$('task-category').value;
    $('task-team').replaceChildren(new Option('请选择队伍',''));if(!category)return;
    $('task-team-note').textContent='正在查询演示队伍…';
    try{
      const result=await api(`/api/v1/events/${id}/resources?category=${category}`);
      if(sequence!==teamSequence||id!==eventId)return;
      if(result.data.record_version!==eventVersion){$('task-team-note').textContent='事实版本已变化，请刷新任务与详情。';return;}
      for(const item of result.data.items.filter(r=>r.kind==='team')){const option=new Option(item.name+(item.eligible?' · 可联系候选':' · '+item.reasons.join('；')),item.resource_id);option.disabled=!item.eligible;$('task-team').append(option);}
      $('task-team-note').textContent=result.data.blockers.join('；')||'草稿不占用队伍，人工确认时再次核验。';
    }catch{if(sequence===teamSequence)$('task-team-note').textContent='队伍查询失败，请重新查询。';}
  }
  async function submit(snapshot){
    if(busy||!ready)return;
    pendingTask=snapshot;try{sessionStorage.setItem(store,JSON.stringify(snapshot));}catch{}
    busy=true;lock();message('正在保存本地演示任务操作，不发送外部消息。');
    try{
      const result=await api(snapshot.path,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':snapshot.key},body:JSON.stringify(snapshot.payload)});
      pendingTask=null;sessionStorage.removeItem(store);
      if(eventId===snapshot.eventId){
        savedActionDefaults={taskId:result.data.public_id,source:snapshot.payload.source||'',happenedAt:nextActionTime(snapshot.payload.happened_at)};
        applySavedDefaults=true;
        $('task-action-form').reset();$('task-happened-at').value=localTime();
        await showDetail(eventId);const following={pending_acceptance:'下一步：值班员核对队伍回报并单独记录接单。',accepted:'下一步：值班员核对队伍回报并单独记录到场。',on_site:'下一步：到场后核对现场结果并单独保存。',completed:'任务已完成并释放队伍；动物交接和事件结案仍需分别处理。',rejected:'队伍已拒接并释放；请重新核对资源后另行安排。',cancellation_pending:'队伍仍被占用；需取得停止确认后再单独记录。',cancelled:'停止确认已记录，队伍已释放。'}[result.data.status]||'请查看当前状态和可选操作。';message(`${result.replayed?'已核对原任务回执':'任务操作已保存'}：${result.data.public_id} · ${statuses[result.data.status]}。${following}未发送外部通知。`);
      }
    }catch(error){
      if(error.status&&error.status<500){pendingTask=null;sessionStorage.removeItem(store);message(error.message,true);}
      else message('任务提交结果未确认，已锁定原请求；恢复后点击核对并重试，不会重复占用或推进。',true);
    }finally{busy=false;lock();}
  }
  function nextActionTime(value){
    return localTime();
  }
  $('task-draft-form').addEventListener('submit',event=>{
    event.preventDefault();if(busy||pendingTask||!ready)return;
    submit({key:crypto.randomUUID(),eventId,path:`/api/v1/events/${eventId}/tasks`,payload:{category:$('task-category').value,team_id:$('task-team').value,content:$('task-content').value,expected_event_version:eventVersion}});
  });
  $('task-action-form').addEventListener('submit',event=>{
    event.preventDefault();if(busy||pendingTask||!ready||!currentTask)return;
    const time=$('task-happened-at').value;
    submit({key:crypto.randomUUID(),eventId,path:`/api/v1/tasks/${currentTask.public_id}/actions`,payload:{action:$('task-action').value,expected_task_version:currentTask.record_version,expected_event_version:eventVersion,source:$('task-action-source').value,note:$('task-action-note').value,happened_at:time?(time.length===16?time+':00':time)+'+08:00':null,verified:$('task-progress-verified').checked}});
  });
  $('task-category').addEventListener('change',loadTeams);$('load-task-teams').addEventListener('click',loadTeams);
  $('task-action').addEventListener('change',()=>{hint();$('task-progress-verified').checked=false;$('task-happened-at').value=savedActionDefaults.taskId===currentTask?.public_id&&savedActionDefaults.happenedAt?savedActionDefaults.happenedAt:localTime();});
  $('retry-task').addEventListener('click',()=>{if(pendingTask&&pendingTask.eventId===eventId)submit(pendingTask);});
  $('refresh-tasks').addEventListener('click',()=>showDetail(eventId));
  $('go-task-panel').addEventListener('click',()=>window.stageUI.go('dispatch'));
  $('go-handover-panel').addEventListener('click',()=>window.stageUI.go('handover'));
  window.taskUI={show,invalidate};lock();
})();


