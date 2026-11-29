'use strict';
(() => {
  const $=id=>document.getElementById(id),register=$('register-form'),review=$('review-form'),picker=$('observation-picker');
  const names={overview:'观测总览',register:'观测登记',review:'人工核实',evaluate:'规则评估',reminder:'提醒审阅',notify:'模拟通知',feedback:'收到反馈',field:'现场复核',closure:'结束审阅'},order=Object.keys(names);
  const feedbackNav=document.createElement('button');feedbackNav.dataset.view='feedback';feedbackNav.className='nav-item';feedbackNav.textContent='06　收到反馈';document.querySelector('nav[aria-label="预警工作流"]').append(feedbackNav);
  const fieldNav=document.createElement('button');fieldNav.dataset.view='field';fieldNav.className='nav-item';fieldNav.textContent='07　现场复核';document.querySelector('nav[aria-label="预警工作流"]').append(fieldNav);
  const trackingForm=$('tracking-form'),fieldForm=$('field-review-form');
  const closureNav=document.createElement('button');closureNav.dataset.view='closure';closureNav.className='nav-item';closureNav.textContent='08　结束审阅';document.querySelector('nav[aria-label="预警工作流"]').append(closureNav);
  const closureForms={proposal:$('closure-proposal-form'),confirm:$('closure-confirm-form'),withdraw:$('closure-withdraw-form'),reopen:$('closure-reopen-form')};
  const draftForm=$('draft-form'),draftReview=$('draft-review-form');
  const notificationConfirm=$('notification-confirm-form'),notificationAction=$('notification-action-form');
  const selectedNotification=()=>current?.notifications?.find(n=>String(n.id)===$('notification-picker').value);
  const feedbackForm=$('feedback-form'),feedbackVoid=$('feedback-void-form'),feedbackPicker=$('feedback-notification-picker');
  const selectedFeedbackNotification=()=>current?.notifications?.find(n=>String(n.id)===feedbackPicker.value);
  let feedbackSelection=null;
  const storageKey='conflict-pending-v1';let pending=null;
  try{pending=JSON.parse(sessionStorage.getItem(storageKey)||'null');}catch{sessionStorage.removeItem(storageKey);}
  let current=null,view='overview',id='',routeKey='',dirty=false,sequence=0,busy=false;
  let explanationSequence=0,explanationBusy=false;
  function clearExplanation(){explanationSequence++;explanationBusy=false;$('explanation-result').replaceChildren();$('explanation-status').textContent=id?'尚未读取当前资料。':'请先选择一条合成观测。';}
  const recovery=document.createElement('button');recovery.id='recover-request';recovery.className='button';recovery.textContent='核对/重试原请求';$('conflict-status').after(recovery);
  function status(message,error=false){$('conflict-status').textContent=message;$('conflict-status').dataset.error=error;}
  function controls(){
    for(const node of document.querySelectorAll('form input,form textarea,form select,form button,form fieldset,#run-evaluation,#create-draft'))node.disabled=busy||!!pending||((node.closest('#review-form')||node.id==='run-evaluation'||node.closest('#screen-reminder')||node.closest('#screen-notify'))&&!current);
    const d=current?.reminders?.[0];
    if(d&&(d.basis_stale||d.time_stale))for(const node of document.querySelectorAll('#draft-form input,#draft-form textarea,#draft-form button,#draft-review-form input,#draft-review-form button'))node.disabled=true;
    if(d?.snapshot.status==='reviewed')for(const node of draftReview.elements)node.disabled=true;
    const e=current?.evaluations?.[0];
    $('create-draft').disabled=busy||!!pending||!e||e.basis_stale||e.time_stale||!e.result.draft_allowed||(!!d&&!d.basis_stale);
    const n=selectedNotification(),locked=busy||!!pending;
    for(const node of notificationConfirm.elements)node.disabled=locked||!d?.review_current||current?.notifications?.some(n=>n.draft_id===d.id&&n.draft_version===d.version);
    const canAttempt=n&&!n.basis_stale&&!n.time_stale&&['ready','failed'].includes(n.status);
    for(const node of [notificationAction.elements.scenario,notificationAction.elements.checked,notificationAction.querySelector('[type=submit]')])node.disabled=locked||!canAttempt;
    $('resolve-notification').disabled=locked||n?.status!=='unknown';
    const fn=selectedFeedbackNotification();
    feedbackPicker.disabled=locked||!current;
    for(const node of feedbackForm.elements)node.disabled=locked||!fn||fn.status!=='delivered'||fn.received_confirmed;
    for(const node of feedbackVoid.elements)node.disabled=locked||!fn?.received_confirmed;
    for(const node of trackingForm.elements)node.disabled=locked||!current||!!current.tracking||!current.notifications?.length;
    for(const node of fieldForm.elements)node.disabled=locked||!current?.tracking||current.tracking.area_stale||current.tracking.status==='closed';
    const cl=current?.tracking?.closure;
    for(const [action,form] of Object.entries(closureForms))for(const node of form.elements)node.disabled=locked||!cl||!({proposal:cl.can_submit,confirm:cl.can_confirm,withdraw:cl.can_withdraw,reopen:cl.state==='closed'})[action];
    picker.disabled=busy||!!pending;recovery.hidden=!pending;recovery.disabled=busy;
    $('receipt-original').hidden=!pending;
    $('receipt-original-key').value=pending?.key||'';
    $('explanation-load').disabled=busy||!!pending||!current||explanationBusy;
    $('explanation-question').disabled=busy||!!pending||explanationBusy;
    window.liveConflictUI?.context(current,id,view,busy||!!pending);
  }
  function remember(value){pending=value;if(value)sessionStorage.setItem(storageKey,JSON.stringify(value));else sessionStorage.removeItem(storageKey);controls();}
  async function request(url,options){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),12000);
    try{
      const response=await fetch(url,{cache:'no-store',...options,signal:controller.signal});const body=await response.json();
      if(!response.ok){const error=Error(body.error?.message||'请求失败');error.status=response.status;throw error;}return body.data;
    }catch(error){if(error.name==='AbortError')throw Error('请求超时，请重试或核对原请求。');throw error;}
    finally{clearTimeout(timer);}
  }
  const time=value=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'未知';
  function localInput(value){if(!value)return '';const d=new Date(value);if(!Number.isFinite(d.getTime()))return '';return new Date(d.getTime()+8*3600000).toISOString().slice(0,19);}
  function inputTime(value){return value?value+'+08:00':null;}
  function p(host,label,value){const node=document.createElement('p');node.textContent=label+'：'+value;host.append(node);}
  function show(next){
    view=Object.hasOwn(names,next)?next:'overview';$('screen-title').textContent=names[view];
    for(const key of order)$('screen-'+key).hidden=key!==view;
    for(const node of document.querySelectorAll('[data-view]'))node.classList.toggle('active',node.dataset.view===view);
    for(const node of document.querySelectorAll('.requires-observation'))node.hidden=!current;
    for(const node of document.querySelectorAll('.conflict-empty'))node.hidden=!!current;
    $('previous-view').disabled=order.indexOf(view)===0;$('next-view').disabled=order.indexOf(view)===order.length-1;
    $('current-version').textContent=current?current.public_id+' · 当前依据 v'+current.record_version:'尚未选择观测';
  }
  function render(){
    if(!current){$('emergency-banner').hidden=true;show(view);controls();return;}
    const data=current,f=data.facts;
    $('emergency-banner').hidden=f.personnel_threat!=='reported_ongoing_danger';
    $('original-record').textContent=data.public_id+' · '+data.original.source_record_id+'\n原话：'+data.original.description+'\n观察：'+time(data.original.observed_at)+'\n登记：'+time(data.recorded_at);
    review.elements.observed_at.value=localInput(f.observed_at);review.elements.species_status.value=f.species_status;review.elements.personnel_threat.value=f.personnel_threat;
    review.elements.point_x.value=f.point_m?.[0]??'';review.elements.point_y.value=f.point_m?.[1]??'';review.elements.uncertainty_m.value=f.uncertainty_m??'';
    for(const box of review.querySelectorAll('[name=verified]'))box.checked=f.verified_fields.includes(box.value);
    for(const key of ['reviewer','source','reason'])review.elements[key].value='';
    $('review-history').replaceChildren();
    for(const r of data.reviews){const node=document.createElement('div');node.className='conflict-history-item';p(node,'核实保存',time(r.recorded_at)+' · v'+r.record_version);p(node,'来源',r.payload.source);p(node,'核实人',r.payload.reviewer);p(node,'原因',r.payload.reason);$('review-history').append(node);}
    if(!data.reviews.length)$('review-history').textContent='暂无核实记录';
    $('evaluation-result').replaceChildren();$('evaluation-history').replaceChildren();
    for(const [index,evaluation] of data.evaluations.entries()){
      const node=document.createElement('div');node.className='conflict-history-item';const r=evaluation.result;
      const title=document.createElement(index===0?'h3':'strong');title.textContent=r.label;node.append(title);
      p(node,'结果时点',time(r.evaluated_at));p(node,'有效性',evaluation.basis_stale?'历史结果：资料依据已过时':evaluation.time_stale?'历史结果：观测已过期，需重新评估':'仅代表评估时点的记录，当前操作需重新核对');
      p(node,'依据',r.reasons.join(' '));
      if(r.age_seconds!==undefined)p(node,'观测年龄',r.age_seconds+'秒');
      if(r.distance_m!==undefined)p(node,'距离与误差范围',r.distance_m.toFixed(2)+'米 · '+r.range_m.map(v=>v.toFixed(2)).join('—')+'米');
      p(node,'版本',r.rule_version+' · '+r.area.id+' v'+r.area.record_version+' · 观测 v'+evaluation.record_version);
      p(node,'请求编号',evaluation.request_id);(index===0?$('evaluation-result'):$('evaluation-history')).append(node);
    }
    if(!data.evaluations.length)$('evaluation-result').textContent='尚未评估';
    if(data.evaluations.length<2)$('evaluation-history').textContent='暂无更早评估';
    renderReminder();renderNotifications();renderFeedback();renderTracking();renderClosure();show(view);controls();
  }
  function renderTracking(){
    trackingForm.reset();fieldForm.reset();const t=current.tracking,host=$('tracking-summary');host.replaceChildren();$('tracking-notices').replaceChildren();$('field-history').replaceChildren();
    trackingForm.hidden=!!t;fieldForm.hidden=!t;$('field-urgent').hidden=!t?.latest_urgent;
    if(!t)p(host,'状态','尚未建立演示跟踪');
    else{
      p(host,'状态',t.status_label+' · 跟踪 #'+t.id+' v'+t.version);p(host,'责任',t.responsible);p(host,'建立时间',time(t.created_at));
      p(host,'下次复核期限',time(t.next_review_at)+' · '+(t.status==='closed'?'结束前约定期限':t.overdue?'逾期待复核（不会自动结束）':'未到期限'));
      p(host,'范围',t.initial.area.name+' · '+t.area_id+' v'+t.initial.area.record_version);
      if(t.area_stale)p(host,'区域变化','原范围依据已变化，暂停追加复核，需后续人工更正范围');
      if(t.added_notification_ids.length)p(host,'建立后新增通知',t.added_notification_ids.map(v=>'#'+v).join('、')+'；本次复核仍需核对完整清单');
    }
    const notices=t?t.notifications:current.notifications;
    for(const n of notices||[])p($('tracking-notices'),'模拟通知 #'+n.id,'草稿 v'+n.draft_version+' · '+n.label+' · '+n.received_label);
    if(!notices?.length)$('tracking-notices').textContent='尚无人工确认的模拟通知，请先完成提醒审阅和模拟确认。';
    for(const r of t?.reviews||[]){const node=document.createElement('div');node.className='conflict-history-item';const f=r.payload;
      p(node,'复核版本','v'+r.version+' · '+time(r.recorded_at));p(node,'核查时段',time(f.started_at)+' 至 '+time(f.ended_at));p(node,'核查/登记人',f.reviewer+' / '+f.actor);
      for(const [key,label] of Object.entries({source:'来源',method:'方法',coverage_note:'覆盖说明',uncovered_note:'未覆盖说明',conclusion:'观察结论',record:'现场原文',reason:'建议理由',missing_information:'资料缺口',responsible:'后续责任'}))p(node,label,f[key]||'无补充');
      p(node,'覆盖',({complete:'人工声明完整覆盖',partial:'部分覆盖',unknown:'覆盖未知'})[f.coverage]);
      p(node,'人员危险',({unknown:'未知',reported_ongoing_danger:'存在当前紧急危险线索',no_current_threat_reported:'未发现当前危险报告'})[f.personnel_threat]);
      p(node,'建议',({continue_tracking:'继续跟踪',needs_information:'资料不足待补充',recommend_end:'建议结束（仅记意见，未结束）'})[f.disposition]);
      p(node,'下次期限',time(f.next_review_at));p(node,'冻结依据','观测 v'+r.basis.observation_version+' · '+r.basis.rule+' · 通知 '+r.basis.notifications.map(n=>'#'+n.id+' v'+n.version).join('、'));
      p(node,'请求编号',r.request_id);$('field-history').append(node);}
    if(!t?.reviews.length)$('field-history').textContent='暂无现场复核记录';
  }
  function renderClosure(){
    const cl=current.tracking?.closure,host=$('closure-summary');host.replaceChildren();$('closure-basis').replaceChildren();$('closure-unresolved').replaceChildren();$('closure-history').replaceChildren();
    for(const form of Object.values(closureForms)){form.reset();form.hidden=true;}
    if(!cl){p(host,'状态','尚未建立演示跟踪，请先进入现场复核');return;}
    p(host,'状态',cl.label+' · 结束记录 v'+cl.version);p(host,'范围',current.tracking.initial.area.name+' · '+current.tracking.area_id);p(host,'下次复核期限',time(current.tracking.next_review_at));
    const basisLabels={observation_version:'观测版本',facts:'观测事实',area:'区域',rule:'规则',tracking_version:'跟踪版本',responsible:'责任',next_review_at:'复核期限',field:'现场复核',latest_danger_at:'历史危险时点',drafts:'提醒草稿',notifications:'通知与收到证据'};
    if(cl.changed_fields.length)p(host,'依据变化',cl.changed_fields.map(k=>basisLabels[k]||k).join('、')+'；原建议不能继续确认，历史保留');
    if(cl.expired)p(host,'时间门禁','已到最晚确认时点，请重新复核或核对后提交');
    if(cl.evidence_changed_after_close)p(host,'结束后变化','关联资料已有后补或更正，原结束结论保留；有新线索需人工判断并重新打开');
    if(cl.state!=='closed')for(const reason of cl.blockers)p(host,'待补充',reason);
    const field=cl.basis.field;
    if(field){const f=JSON.parse(field.payload_json);p($('closure-basis'),'最新现场复核','#'+field.id+' · '+time(f.started_at)+' 至 '+time(f.ended_at));p($('closure-basis'),'来源/方法',f.source+' / '+f.method);p($('closure-basis'),'核查人/登记人',f.reviewer+' / '+f.actor);p($('closure-basis'),'覆盖与结论',f.coverage_note+' · '+f.conclusion);}
    p($('closure-basis'),'关联通知',cl.basis.notifications.map(n=>'#'+n.id+' '+n.label+' · '+n.received_label).join('；')||'无');
    closureForms.proposal.hidden=cl.state!=='tracking';closureForms.confirm.hidden=cl.state!=='pending';closureForms.withdraw.hidden=!cl.can_withdraw;closureForms.reopen.hidden=cl.state!=='closed';
    for(const n of cl.unresolved_notifications){const group=document.createElement('div');group.className='closure-plan';group.dataset.notificationId=n.id;p(group,'未完成通知 #'+n.id,n.label+' · '+n.received_label);
      for(const [name,label] of [['reason','后续说明'],['responsible','后续责任']]){const l=document.createElement('label');l.textContent=label;const input=document.createElement('input');input.name='notice_'+n.id+'_'+name;input.required=true;input.maxLength=500;input.dataset.planField=name;l.append(input);group.append(l);}$('closure-unresolved').append(group);}
    if(!cl.unresolved_notifications.length)$('closure-unresolved').textContent='暂无未完成通知，仍需核对现场与后续责任。';
    const latest=cl.history[0];if(cl.state==='pending'){p(host,'最晚确认',time(latest.payload.confirm_by));p(host,'结束理由/后续责任',latest.payload.reason+' / '+latest.payload.responsible);for(const plan of latest.payload.unresolved)p(host,'通知 #'+plan.notification_id+' 后续',plan.reason+' / '+plan.responsible);}
    for(const h of cl.history){const node=document.createElement('div');node.className='conflict-history-item';p(node,'操作',({submit:'提交建议',confirm:'人工确认结束',withdraw:'撤回建议',reopen:'重新打开'})[h.action]+' · v'+h.version+' · '+time(h.recorded_at));p(node,'操作人',h.payload.actor);p(node,'说明',h.payload.reason);if(h.payload.source)p(node,'来源',h.payload.source);
      const proposal=h.payload.proposal||(h.action==='submit'?h.payload:null);if(proposal){p(node,'后续责任',proposal.responsible);p(node,'最晚确认',time(proposal.confirm_by));for(const plan of proposal.unresolved)p(node,'未完成通知 #'+plan.notification_id,plan.reason+' / '+plan.responsible);}
      p(node,'冻结依据','观测 v'+h.basis.observation_version+' · 跟踪 v'+h.basis.tracking_version+' · '+h.basis.rule+' · 通知 '+h.basis.notifications.map(n=>'#'+n.id+' v'+n.version).join('、'));p(node,'请求编号',h.request_id);$('closure-history').append(node);}
    if(!cl.history.length)$('closure-history').textContent='尚无结束审阅记录';
  }
  function renderNotifications(){
    notificationConfirm.reset();notificationAction.reset();
    const host=$('notification-eligibility'),d=current.reminders?.[0];host.replaceChildren();
    p(host,'当前审阅',d?.review_current?'当前有效，可核对后建立本地模拟通知':'暂无当前有效审阅，请返回提醒审阅阶段');
    if(d){p(host,'正文',d.snapshot.content);p(host,'演示收件人',d.snapshot.recipient.name+' · '+d.snapshot.recipient.id);}
    const items=current.notifications||[],picker=$('notification-picker');picker.replaceChildren();
    for(const n of items)picker.add(new Option('模拟通知 #'+n.id+' · 草稿 v'+n.draft_version+' · '+n.label,String(n.id)));
    notificationAction.hidden=!items.length;$('notification-history').replaceChildren();
    for(const n of items){const node=document.createElement('div');node.className='conflict-history-item';
      p(node,'逻辑通知','#'+n.id+' · '+n.label+' · 版本 v'+n.version);
      p(node,'确认',n.snapshot.actor+' · '+time(n.snapshot.confirmed_at)+' · '+n.snapshot.note);
      p(node,'正文快照',n.snapshot.draft.content);p(node,'演示收件人',n.snapshot.draft.recipient.name+' · '+n.snapshot.draft.recipient.id);
      p(node,'确认请求',n.snapshot.request_id);
      if(!n.attempts.length)p(node,'尝试','尚无模拟尝试');
      for(const a of n.attempts){p(node,'尝试 #'+a.attempt_number,a.label+' · '+time(a.recorded_at)+' · '+a.operator.actor+' · '+a.operator.note+' · '+a.request_id);
        if(a.resolution)p(node,'回执核对',a.resolution.actor+' · '+time(a.resolution.recorded_at)+' · '+a.resolution.note+' · '+a.resolution.request_id);}
      $('notification-history').append(node);}
    if(!items.length)$('notification-history').textContent='尚无模拟通知';renderSelectedNotification();
  }
  function renderSelectedNotification(){
    const host=$('notification-summary'),n=selectedNotification();host.replaceChildren();if(!n)return;
    p(host,'状态',n.label);p(host,'当前有效性',n.basis_stale||n.time_stale?'历史依据已失效，不可再次尝试；可核对已有未知回执':'当前资料仍有效，每次操作需重新核对');
    p(host,'已确认正文',n.snapshot.draft.content);p(host,'演示收件人',n.snapshot.draft.recipient.name+' · '+n.snapshot.draft.recipient.id);
    p(host,'收到反馈',n.received_confirmed?n.received_label:'尚无人工收到反馈');controls();
  }
  function renderFeedback(){
    feedbackPicker.replaceChildren();for(const n of current.notifications||[])feedbackPicker.add(new Option('模拟通知 #'+n.id+' · 草稿 v'+n.draft_version+' · '+n.label,String(n.id)));
    if(feedbackSelection?.observation===current.public_id&&current.notifications.some(n=>String(n.id)===feedbackSelection.notification))feedbackPicker.value=feedbackSelection.notification;
    feedbackPicker.dataset.selected=feedbackPicker.value;
    renderSelectedFeedback();
  }
  function renderSelectedFeedback(){
    feedbackForm.reset();feedbackVoid.reset();const n=selectedFeedbackNotification(),host=$('feedback-summary');host.replaceChildren();$('feedback-history').replaceChildren();
    feedbackForm.hidden=!n;feedbackVoid.hidden=!n?.received_confirmed;
    if(!n){p(host,'状态','尚无模拟通知，请先完成审阅与模拟通知');controls();return;}
    p(host,'通道状态',n.label);p(host,'收到证据',n.received_label);
    p(host,'依据有效性',n.basis_stale||n.time_stale?'历史依据已失效，可补记历史收到；不会恢复当前提醒有效性':'收到反馈只证明人工登记，不代表现场安全或提醒结束');
    p(host,'正文快照',n.snapshot.draft.content);p(host,'冻结收件人',n.snapshot.draft.recipient.name+' · '+n.snapshot.draft.recipient.id+' v'+n.snapshot.draft.recipient.record_version);
    if(n.status!=='delivered')p(host,'登记条件','先取得模拟送达结果；失败或未知不能代替收到反馈依据');
    for(const f of n.received_feedback||[]){const node=document.createElement('div');node.className='conflict-history-item';const v=f.payload;
      p(node,'反馈 #'+f.id,f.void?'已作废（不代表实际未收到）':'有效人工登记模拟收到');p(node,'收到时间',time(v.received_at));p(node,'反馈人',v.reporter);
      p(node,'反馈方式',({demo_phone:'演示电话核对',demo_worklog:'演示工作记录',demo_verbal:'演示现场口头反馈'})[v.method]);p(node,'来源引用',v.source);p(node,'反馈原文',v.content);
      p(node,'登记',v.actor+' · '+time(f.recorded_at)+' · '+f.request_id);p(node,'关联','模拟通知 #'+n.id+' · 草稿 v'+v.draft_version+' · 尝试 #'+v.attempt_id);
      if(f.void)p(node,'作废',f.void.actor+' · '+time(f.void.recorded_at)+' · '+f.void.reason+' · '+f.void.request_id);$('feedback-history').append(node);}
    if(!n.received_feedback?.length)$('feedback-history').textContent='暂无收到反馈';controls();
  }
  function renderReminder(){
    const d=current.reminders?.[0],host=$('reminder-summary');host.replaceChildren();$('draft-history').replaceChildren();
    draftForm.reset();draftReview.reset();draftForm.hidden=!d;draftReview.hidden=!d;
    $('create-draft').textContent=d?'按最新评估重建草稿':'生成本地模板草稿';
    if(!d){p(host,'状态','暂无草稿，请先取得当前有效的建议提醒评估。');return;}
    const s=d.snapshot;
    p(host,'状态',(d.basis_stale||d.time_stale)?'历史草稿/审阅已失效，请重新核实、评估并重建':d.review_current?'审阅通过，未发布、未发送':'草稿待人工审阅，未发布');
    p(host,'草稿版本','v'+d.version+' · 观测 v'+current.record_version);
    p(host,'演示收件人',s.recipient.name+' · '+s.recipient.id+' v'+s.recipient.record_version);
    p(host,'生成来源',s.origin==='local_template'?'本地固定模板':'本地模板经人工修改');
    p(host,'依据',s.rule+' · '+s.area.id+' v'+s.area.record_version+' · 评估 #'+s.evaluation_id);
    if(s.review)p(host,'审阅记录',s.review.reviewer+' · '+time(s.review.recorded_at)+' · '+s.review.note);
    draftForm.elements.content.value=s.content;
    for(const h of d.history){const node=document.createElement('div');node.className='conflict-history-item';
      p(node,'历史','v'+h.version+' · '+({draft:'生成草稿',revise_draft:'人工修改',review_draft:'人工审阅'})[h.action]+' · '+time(h.recorded_at));
      p(node,'正文',h.snapshot.content);if(h.snapshot.review)p(node,'审阅人及说明',h.snapshot.review.reviewer+' · '+h.snapshot.review.note);
      if(h.snapshot.editor)p(node,'修改人及说明',h.snapshot.editor+' · '+h.snapshot.edit_reason);
      p(node,'请求编号',h.request_id);$('draft-history').append(node);}
  }
  async function list(){
    const items=await request('/api/conflict/observations');const selected=id;
    picker.replaceChildren(new Option('选择观测',''));$('observation-list').replaceChildren();
    for(const item of items){picker.add(new Option(item.public_id+' · '+item.source_record_id,item.public_id));const tr=document.createElement('tr');
      for(const value of [item.public_id,item.source_record_id,item.record_version,time(item.recorded_at)]){const td=document.createElement('td');td.textContent=value;tr.append(td);}
      const td=document.createElement('td'),button=document.createElement('button');button.className='button';button.textContent='查看核实';button.onclick=()=>go(item.public_id,'review');td.append(button);tr.append(td);$('observation-list').append(tr);
    }
    picker.value=selected;$('list-status').textContent=items.length?'共'+items.length+'条合成观测':'尚无观测记录';
  }
  function go(nextId,nextView){
    if(busy||pending){status('请先完成或核对当前请求。',true);return;}
    if(dirty&&!confirm('有未保存内容，离开后将丢弃。是否继续？')){picker.value=id;return;}
    dirty=false;if(nextView==='register'){nextId='';register.reset();}
    const target='#'+(nextId||'new')+'/'+nextView;
    if(location.hash===target)route();else location.hash=target;
  }
  async function route(){
    if((busy||pending)&&location.hash!==routeKey){history.replaceState(null,'',routeKey||'#new/overview');status('请先核对当前请求。',true);return;}
    if(dirty&&location.hash!==routeKey&&!confirm('有未保存内容，是否丢弃并切换？')){history.replaceState(null,'',routeKey||'#new/overview');return;}
    dirty=false;const token=++sequence;routeKey=location.hash;const parts=location.hash.slice(1).split('/');
    id=/^O\d{6,}$/.test(parts[0])&&parts[1]!=='register'?parts[0]:'';clearExplanation();current=null;$('emergency-banner').hidden=true;show(parts[1]);controls();picker.value=id;
    try{if(id){const value=await request('/api/conflict/observations/'+id);if(token!==sequence)return false;current=value;}render();if(!pending)status('');return true;}
    catch(error){if(token===sequence){render();status(error.message,true);}return false;}
  }
  async function completed(record,target){
    remember(null);
    dirty=false;
    const message='保存成功 · '+record.public_id+' · '+record.request_id;
    status(message+'。正在刷新页面资料…');
    const listLoaded=await list().then(()=>true,()=>false);
    routeKey='#'+record.public_id+'/'+target;
    if(location.hash!==routeKey)history.pushState(null,'',routeKey);
    const detailLoaded=await route();
    const refreshed=listLoaded&&detailLoaded;
    status(refreshed?message:message+'。页面资料未刷新，请刷新页面查看已保存记录。',!refreshed);
  }
  async function write(url,payload,target){
    if(busy||pending)return;remember({url,payload,target,key:crypto.randomUUID()});await retry();
  }
  async function retry(allowSave=true){
    if(!pending||busy)return;busy=true;controls();status('正在保存或核对原请求…');const original=pending;
    try{
      let result;
      try{
        result=await request('/api/conflict/receipts/'+original.key);
      }catch(error){
        if(error.status!==404){
          status(allowSave
            ? '保存结果未知，回执查询未完成。请使用“核对/重试原请求”。'
            : '保存结果待核对。暂时无法查询回执，请使用“核对/重试原请求”。',true);
          return;
        }
      }
      if(!result){
        if(!allowSave){
          status('保存结果待核对。暂未查到原回执，请使用“核对/重试原请求”。',true);
          return;
        }
        try{
          result=await request(original.url,{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':original.key},body:JSON.stringify(original.payload)});
        }catch(error){
          if(error.status>=400&&error.status<500&&error.status!==408&&error.status!==429){remember(null);status(error.message+' 请刷新当前记录后重试。',true);}
          else status('保存结果未知，请保留页面，使用“核对/重试原请求”。',true);
          return;
        }
      }
      await completed(result,original.target);
    }finally{busy=false;controls();}
  }
  recovery.onclick=()=>retry();
  const receiptInput=$('receipt-key'),receiptButton=$('receipt-lookup'),receiptResult=$('receipt-result');
  const receiptOpen=$('receipt-open');
  function clearReceiptNavigation(){
    receiptOpen.hidden=true;
    receiptOpen.onclick=null;
  }
  receiptButton.onclick=async()=>{
    if(receiptButton.disabled)return;
    clearReceiptNavigation();
    const key=receiptInput.value.trim();
    if(!/^[A-Za-z0-9_-]{8,100}$/.test(key)){
      receiptResult.textContent='请输入有效的原保存请求编号。';
      return;
    }
    receiptButton.disabled=true;
    receiptInput.disabled=true;
    receiptResult.textContent='正在查询保存回执…';
    try{
      const record=await request('/api/conflict/receipts/'+encodeURIComponent(key));
      receiptResult.textContent='已查到保存回执 · '+record.public_id+' · 保存版本 v'+record.record_version+' · 回执 '+record.request_id;
      if(/^O\d{6,}$/.test(record.public_id)){
        receiptOpen.onclick=()=>go(record.public_id,'review');
        receiptOpen.hidden=false;
      }
    }catch(error){
      receiptResult.textContent=error.status===404
        ? '未查到保存回执，请核对编号和当前练习。'
        : '回执查询未完成，请检查连接后重试。';
    }finally{
      receiptButton.disabled=false;
      receiptInput.disabled=false;
    }
  };
  receiptInput.addEventListener('input',()=>{
    clearReceiptNavigation();
    receiptResult.textContent='';
  });
  receiptInput.addEventListener('keydown',event=>{
    if(event.key==='Enter'){event.preventDefault();receiptButton.click();}
  });
  $('explanation-question').onchange=()=>{clearExplanation();controls();};
  $('explanation-load').onclick=async()=>{
    if(!current||busy||pending||explanationBusy)return;
    if(dirty){$('explanation-status').textContent='存在未保存内容；请先保存或明确放弃，再读取已保存资料。';return;}
    const observation=id,question=$('explanation-question').value,token=++explanationSequence;
    explanationBusy=true;$('explanation-result').replaceChildren();$('explanation-status').textContent='正在读取当前已保存资料…';controls();
    try{
      const result=await request('/api/conflict/observations/'+observation+'/explanations/'+question);
      if(token!==explanationSequence||id!==observation)return;
      if(result.public_id!==observation||result.question!==question)throw Error('返回资料与当前观测或问题不一致，请重试。');
      const host=$('explanation-result');p(host,'范围',result.public_id+' · 资料 v'+result.observation_version+' · '+time(result.generated_at));p(host,'来源',result.boundary);
      for(const line of result.lines){const node=document.createElement('p');node.textContent=line;host.append(node);}
      for(const cite of result.citations){const row=document.createElement('div');row.className='explanation-citation';p(row,cite.ref+' · '+cite.kind,'#'+cite.record_id+' · v'+cite.version+' · '+time(cite.recorded_at)+' · '+cite.source);const button=document.createElement('button');button.className='button';button.type='button';button.textContent='查看'+names[cite.view];button.onclick=()=>go(observation,cite.view);row.append(button);host.append(row);}
      $('explanation-status').textContent='已读取该时点资料；后续变化需重新读取。';
    }catch(error){if(token===explanationSequence){$('explanation-result').replaceChildren();$('explanation-status').textContent=error.message+' 可重试读取。';}}
    finally{if(token===explanationSequence){explanationBusy=false;controls();}}
  };
  register.addEventListener('submit',event=>{event.preventDefault();const form=new FormData(register);write('/api/conflict/observations',{
    description:form.get('description'),source_type:form.get('source_type'),source_record_id:form.get('source_record_id'),observed_at:inputTime(form.get('observed_at')),personnel_threat:form.get('personnel_threat')},'review');});
  review.addEventListener('submit',event=>{event.preventDefault();if(!current)return;const form=new FormData(review),x=form.get('point_x'),y=form.get('point_y');
    if((x==='')!==(y==='')){status('坐标X和Y须同时填写或同时留空。',true);return;}
    const facts={observed_at:inputTime(form.get('observed_at')),species_status:form.get('species_status'),personnel_threat:form.get('personnel_threat'),point_m:x===''?null:[Number(x),Number(y)],uncertainty_m:form.get('uncertainty_m')===''?null:Number(form.get('uncertainty_m')),coordinate_system:'synthetic_local_meters',verified_fields:form.getAll('verified')};
    write('/api/conflict/observations/'+id+'/reviews',{expected_version:current.record_version,facts,reviewer:form.get('reviewer'),source:form.get('source'),reason:form.get('reason')},'evaluate');
  });
  $('run-evaluation').onclick=()=>{if(current)write('/api/conflict/observations/'+id+'/evaluations',{expected_version:current.record_version},'evaluate');};
  const draftPayload=()=>({expected_version:current.record_version,expected_draft_version:current.reminders?.[0]?.version||0});
  $('create-draft').onclick=()=>{if(current&&current.evaluations.length)write('/api/conflict/observations/'+id+'/drafts',{...draftPayload(),evaluation_id:current.evaluations[0].id},'reminder');};
  draftForm.addEventListener('submit',event=>{event.preventDefault();if(!current)return;const form=new FormData(draftForm);write('/api/conflict/observations/'+id+'/draft-revisions',{...draftPayload(),content:form.get('content'),editor:form.get('editor'),reason:form.get('reason')},'reminder');});
  draftReview.addEventListener('submit',event=>{event.preventDefault();if(!current)return;
    if(draftForm.elements.content.value!==current.reminders[0].snapshot.content||draftForm.elements.editor.value||draftForm.elements.reason.value){status('请先保存正文修改，再重新核对并审阅。',true);return;}
    const form=new FormData(draftReview);write('/api/conflict/observations/'+id+'/draft-reviews',{...draftPayload(),reviewer:form.get('reviewer'),note:form.get('note'),checked_facts:form.has('checked_facts'),checked_content:form.has('checked_content')},'reminder');});
  notificationConfirm.addEventListener('submit',event=>{event.preventDefault();if(!current)return;const form=new FormData(notificationConfirm);write('/api/conflict/observations/'+id+'/simulation-confirmations',{expected_version:current.record_version,expected_draft_version:current.reminders?.[0]?.version,actor:form.get('actor'),note:form.get('note'),checked:form.has('checked')},'notify');});
  function notificationWrite(resolve){
    const n=selectedNotification();if(!n||!notificationAction.reportValidity())return;const form=new FormData(notificationAction);
    write('/api/conflict/observations/'+id+(resolve?'/simulation-receipts':'/simulation-attempts'),{expected_version:current.record_version,notification_id:n.id,expected_notification_version:n.version,actor:form.get('actor'),note:form.get('note'),...(resolve?{}:{scenario:form.get('scenario'),checked:form.has('checked')})},'notify');
  }
  notificationAction.addEventListener('submit',event=>{event.preventDefault();notificationWrite(false);});$('resolve-notification').onclick=()=>notificationWrite(true);
  $('notification-picker').onchange=()=>{const value=$('notification-picker').value;notificationAction.reset();$('notification-picker').value=value;renderSelectedNotification();};
  feedbackPicker.onchange=()=>{if(dirty&&!confirm('有未保存内容，是否丢弃并切换反馈关联通知？')){feedbackPicker.value=feedbackPicker.dataset.selected||'';return;}dirty=false;feedbackPicker.dataset.selected=feedbackPicker.value;feedbackSelection={observation:current.public_id,notification:feedbackPicker.value};renderSelectedFeedback();};
  feedbackForm.addEventListener('submit',event=>{event.preventDefault();const n=selectedFeedbackNotification();if(!n)return;const form=new FormData(feedbackForm);
    write('/api/conflict/observations/'+id+'/received-feedback',{expected_version:current.record_version,notification_id:n.id,expected_notification_version:n.version,recipient_id:n.snapshot.draft.recipient.id,received_at:inputTime(form.get('received_at')),reporter:form.get('reporter'),method:form.get('method'),source:form.get('source'),content:form.get('content'),actor:form.get('actor'),checked:form.has('checked')},'feedback');});
  feedbackVoid.addEventListener('submit',event=>event.preventDefault());
  $('void-feedback').onclick=()=>{const n=selectedFeedbackNotification(),f=n?.received_feedback.find(f=>!f.void);if(!f||!feedbackVoid.reportValidity())return;const form=new FormData(feedbackVoid);
    write('/api/conflict/observations/'+id+'/feedback-voids',{expected_version:current.record_version,notification_id:n.id,expected_notification_version:n.version,feedback_id:f.id,actor:form.get('actor'),reason:form.get('reason'),checked:form.has('checked')},'feedback');};
  trackingForm.addEventListener('submit',event=>{event.preventDefault();if(!current)return;const form=new FormData(trackingForm),area=current.notifications?.[0]?.snapshot.draft.area;if(!area)return;
    write('/api/conflict/observations/'+id+'/tracking',{expected_version:current.record_version,actor:form.get('actor'),responsible:form.get('responsible'),next_review_at:inputTime(form.get('next_review_at')),reason:form.get('reason'),checked:form.has('checked'),area_id:area.id,area_version:area.record_version,notification_ids:current.notifications.filter(n=>n.snapshot.draft.area.id===area.id).map(n=>n.id)},'field');});
  fieldForm.addEventListener('submit',event=>{event.preventDefault();if(!current?.tracking)return;const form=new FormData(fieldForm),payload={expected_version:current.record_version,expected_tracking_version:current.tracking.version,checked:form.has('checked')};
    for(const key of ['actor','responsible','reviewer','source','method','coverage','coverage_note','uncovered_note','personnel_threat','conclusion','record','disposition','reason','missing_information'])payload[key]=form.get(key);
    for(const key of ['started_at','ended_at','next_review_at'])payload[key]=inputTime(form.get(key));
    write('/api/conflict/observations/'+id+'/field-reviews',payload,'field');});
  function closureWrite(action){
    const t=current?.tracking,form=closureForms[action];if(!t||!form.reportValidity())return;const data=new FormData(form),payload={expected_version:current.record_version,expected_tracking_version:t.version,expected_closure_version:t.closure.version,actor:data.get('actor'),reason:data.get('reason')};
    if(action==='proposal'){Object.assign(payload,{expected_basis:t.closure.basis_digest,checked_signals:data.has('checked_signals'),responsible:data.get('responsible'),confirm_by:inputTime(data.get('confirm_by')),unresolved:[...$('closure-unresolved').querySelectorAll('[data-notification-id]')].map(group=>({notification_id:Number(group.dataset.notificationId),reason:group.querySelector('[data-plan-field=reason]').value,responsible:group.querySelector('[data-plan-field=responsible]').value}))});}
    if(action==='confirm')Object.assign(payload,{expected_basis:t.closure.basis_digest,checked_evidence:data.has('checked_evidence'),checked_unresolved:data.has('checked_unresolved')});
    if(action==='reopen')Object.assign(payload,{source:data.get('source'),responsible:data.get('responsible'),next_review_at:inputTime(data.get('next_review_at'))});
    const suffix={proposal:'tracking-closure-proposals',confirm:'tracking-closure-confirmations',withdraw:'tracking-closure-withdrawals',reopen:'tracking-reopens'}[action];write('/api/conflict/observations/'+id+'/'+suffix,payload,'closure');
  }
  closureForms.proposal.addEventListener('submit',event=>{event.preventDefault();closureWrite('proposal');});
  for(const action of ['confirm','withdraw','reopen'])closureForms[action].addEventListener('submit',event=>event.preventDefault());
  $('confirm-tracking-closure').onclick=()=>closureWrite('confirm');$('withdraw-tracking-closure').onclick=()=>closureWrite('withdraw');$('reopen-tracking').onclick=()=>closureWrite('reopen');
  for(const form of [register,review,draftForm,draftReview,notificationConfirm,notificationAction,feedbackForm,feedbackVoid,trackingForm,fieldForm,...Object.values(closureForms)])form.addEventListener('input',()=>{dirty=true;if(form===draftForm){for(const box of draftReview.querySelectorAll('[type=checkbox]'))box.checked=false;}if(form===fieldForm)$('field-urgent').hidden=fieldForm.elements.personnel_threat.value!=='reported_ongoing_danger'&&!current?.tracking?.latest_urgent;if(form===register)$('emergency-banner').hidden=register.elements.personnel_threat.value!=='reported_ongoing_danger';});
  for(const node of document.querySelectorAll('[data-view]'))node.onclick=()=>go(id,node.dataset.view);
  $('new-observation').onclick=()=>{if(!dirty){register.reset();}go('','register');};
  picker.onchange=()=>go(picker.value,'review');$('previous-view').onclick=()=>go(id,order[order.indexOf(view)-1]);$('next-view').onclick=()=>go(id,order[order.indexOf(view)+1]);
  $('reload-observations').onclick=()=>{if(busy||pending)return;if(dirty&&!confirm('刷新将丢弃未保存内容，是否继续？'))return;dirty=false;sequence++;list().then(route).catch(error=>status(error.message,true));};
  window.addEventListener('hashchange',route);window.addEventListener('beforeunload',event=>{if(dirty||busy){event.preventDefault();event.returnValue='';}});
  window.refreshLiveConflict=()=>window.liveConflictUI?.context(current,id,view,busy||!!pending);
  controls();
  if(pending){
    retry(false);
  }else{
    list().then(route).catch(error=>status(error.message,true));
  }
})();
