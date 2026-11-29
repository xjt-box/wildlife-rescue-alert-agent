'use strict';
(() => {
  const stages=[
    ['intake','接报登记','记录最初报告，未知信息可以留空。'],
    ['verify','事实核实','逐项核对来源，明确哪些事实已经确认。'],
    ['dispatch','调度安排','选择适配队伍，拟定任务并人工确认。'],
    ['progress','救护进度','跟进接单、到场和现场结果，保留回报依据。'],
    ['handover','动物交接','核对整批动物去向、接收双方和交接材料。'],
    ['closure','结案归档','检查证据与后续责任，再人工确认协调结案。']
  ];
  let selected='overview',targetId=null,data=null,loading=false,loadingId=null,error=false,routeToken=0,lastHash='',dirty=false;
  const page=document.querySelector('.page'),workspace=document.querySelector('.workspace');
  function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text)node.textContent=text;return node;}
  function $(id){return document.getElementById(id)||layout.querySelector('#'+id);}
  const originalHeading=page.querySelector('.page-heading');originalHeading.remove();
  const note=page.querySelector('.mode-note');note.remove();
  const header=document.querySelector('.topbar');
  const chooser=el('div','case-picker');
  chooser.innerHTML='<label for="case-picker">当前事件</label><select id="case-picker" aria-label="切换当前事件"><option value="">从总览选择事件</option></select><button id="new-case" class="button" type="button">＋ 新建接报</button>';
  header.insertBefore(chooser,header.querySelector('.operator'));
  header.querySelector('.header-context').remove();
  const nav=document.querySelector('nav');nav.replaceChildren();
  const back=el('button','brand-back','‹ 返回事件总览');back.type='button';back.addEventListener('click',()=>go('overview'));document.querySelector('.sidebar').prepend(back);
  const collapse=el('button','nav-collapse','Ⅱ');collapse.type='button';collapse.setAttribute('aria-label','收起导航');collapse.setAttribute('aria-expanded','true');document.querySelector('.shell').append(collapse);
  try{document.querySelector('.shell').classList.toggle('nav-collapsed',localStorage.getItem('rescue-nav-collapsed')==='true');}catch{}
  function collapseLabel(){const collapsed=document.querySelector('.shell').classList.contains('nav-collapsed');collapse.setAttribute('aria-label',collapsed?'展开导航':'收起导航');collapse.setAttribute('aria-expanded',String(!collapsed));}
  collapseLabel();collapse.addEventListener('click',()=>{const value=document.querySelector('.shell').classList.toggle('nav-collapsed');try{localStorage.setItem('rescue-nav-collapsed',String(value));}catch{}collapseLabel();});
  const heading=el('div','stage-heading');heading.innerHTML='<div><div id="stage-eyebrow" class="eyebrow"></div><h1 id="stage-title" tabindex="-1"></h1><p id="stage-subtitle"></p></div><span class="mode-badge">本地演示 · 合成数据</span>';
  const steps=el('nav','stage-steps');steps.setAttribute('aria-label','救护处理阶段');
  for(const [i,[key,label]] of stages.entries()){
    const link=el('a','nav-item');link.href='#'+key;link.dataset.stage=key;link.title=label;link.setAttribute('aria-label',label);
    link.innerHTML=`<span class="nav-icon">${String(i+1).padStart(2,'0')}</span><span class="nav-text">${label}</span>`;nav.append(link);
    const step=el('button','stage-step');step.type='button';step.dataset.stage=key;step.innerHTML=`<span class="stage-number">${i+1}</span><span><strong>${label}</strong><small data-state="${key}">待处理</small></span>`;steps.append(step);
  }
  const overviewLink=el('a','nav-item');overviewLink.href='#overview';overviewLink.dataset.stage='overview';overviewLink.innerHTML='<span class="nav-icon">▦</span><span class="nav-text">事件总览</span>';overviewLink.title='事件总览';overviewLink.setAttribute('aria-label','事件总览');nav.prepend(overviewLink);
  document.querySelector('.nav-label').textContent='救护协调工作流';
  document.querySelector('.scope-note').innerHTML='<strong>每一步都有据可查</strong><p>接报 → 救护 → 交接 → 结案</p><span>人工核对 · 全程留痕</span>';
  const routeNotice=el('div','notice');routeNotice.id='stage-notice';routeNotice.setAttribute('role','status');routeNotice.hidden=true;
  const layout=el('div','case-layout'),canvas=el('div','stage-canvas');layout.append(canvas);
  const views={};
  for(const key of ['overview',...stages.map(s=>s[0])]){const view=el('section','stage-view');view.id='view-'+key;view.dataset.view=key;view.hidden=true;views[key]=view;canvas.append(view);}
  const detail=document.querySelector('.detail-card');detail.classList.add('case-context');layout.append(detail);
  const review=$('review-section');review.open=true;review.querySelector('summary').textContent='核实本次事实';
  const reviewHistory=$('review-history').closest('section'),resources=$('resource-results').closest('section'),next=$('go-task-panel').closest('.next-step');
  function card(title,description){const card=el('section','card stage-card');const head=el('div','card-heading');const copy=el('div');copy.append(el('h2','',title),el('p','',description));head.append(copy);const body=el('div','stage-card-body');card.append(head,body);return {card,body};}
  const verification=card('核实事实与来源','只勾选本次确实核实的内容，原始报告始终保留。');verification.body.append(review);views.verify.append(verification.card);
  const resourceCard=card('救护资源查询','依据当前事实查询适配资源，不占用队伍。');resourceCard.body.append(resources,next);views.verify.append(resourceCard.card,reviewHistory);
  const registration=document.querySelector('.form-card');views.intake.append($('status-message'),registration);
  const intakeGuide=card('从一条报告开始','保存后，进入本事件的事实核实。');intakeGuide.card.classList.add('intake-guide');
  for(const [i,[,label,description]] of stages.entries()){const item=el('div','guide-step');item.append(el('span','',String(i+1)),el('div','',label+' · '+description));intakeGuide.body.append(item);}
  views.intake.append(intakeGuide.card);
  const dispatch=card('拟定与确认任务','先保存草稿，核对当前队伍条件，再明确确认内部任务。');dispatch.body.id='dispatch-body';dispatch.body.append($('task-draft-form'));views.dispatch.append(dispatch.card);
  const dispatchSummary=el('div','next-step');dispatchSummary.id='dispatch-summary';dispatch.body.append(dispatchSummary);
  const taskPanel=$('task-panel');taskPanel.querySelector('h2').firstChild.textContent='救护进度与现场反馈 ';views.progress.append(taskPanel);
  $('task-action-form').parentElement.id='progress-action-host';
  views.handover.append($('handover-panel'));views.closure.append($('closure-panel'));
  $('go-handover-panel').textContent='现场处理结束？前往动物交接 →';
  const list=document.querySelector('.list-card'),welcome=el('div','overview-welcome');welcome.innerHTML='<div><span class="eyebrow">RESCUE COORDINATION</span><h2>让每一次救护，都有清晰的去向。</h2><p>从这里选择事件，沿六个阶段持续跟进救护与交接。</p><button id="overview-create" class="button primary" type="button">＋ 登记新的事件</button></div><div class="overview-flow"><span>01 接报与核实</span><span>02 调度与救护</span><span>03 交接与结案</span></div>';
  views.overview.append(welcome,list);
  const placeholder=el('section','card stage-placeholder');placeholder.innerHTML='<span class="empty-symbol" aria-hidden="true">◎</span><h2 id="stage-placeholder-title">先选择一条事件</h2><p id="stage-placeholder-copy">从事件总览选择已有记录，或新建接报。</p><div><button id="choose-case" class="button" type="button">返回事件总览</button><button id="retry-case" class="button primary" type="button" hidden>重新加载事件</button></div>';
  const footer=el('footer','stage-footer');footer.innerHTML='<div><strong id="stage-footer-title"></strong><span id="stage-footer-note"></span></div><div class="stage-footer-actions"><button id="previous-stage" class="button" type="button">上一步</button><button id="next-stage" class="button primary" type="button">下一步 →</button></div>';
  const fineprint=el('p','stage-fineprint','本地学习演示 · 人工核对确认 · 未接入真实模型及外部通知');
  page.replaceChildren(heading,steps,routeNotice,placeholder,layout,footer,fineprint);page.classList.add('stages-ready');
  // Move existing nodes, preserving listeners and unsaved form values.
  const taskFeedback=[$('task-message'),$('retry-task')];
  function routeHash(stage,id=targetId){return stage==='overview'||stage==='intake'?'#'+stage:id?`#events/${id}/${stage}`:'#'+stage;}
  function hasPending(){return ['rescue-demo-pending-review','rescue-demo-pending-task','rescue-demo-pending-handover','rescue-demo-pending-closure'].some(k=>{try{return Boolean(sessionStorage.getItem(k));}catch{return false;}});}
  function allowSwitch(id){return !data||!id||id===data.public_id||!dirty||window.confirm('当前事件有未提交输入。切换事件会清除这些输入；结果未确认的请求会保留原事件和原内容。仍要切换吗？');}
  function go(stage){const next=routeHash(stage);if(location.hash===next){apply();return;}location.hash=next;}
  async function openEvent(id,stage='verify'){
    const next=routeHash(stage,id);if(location.hash!==next)history.pushState(null,'',next);
    await route();
  }
  function stageState(key){
    if(selected==='intake')return key==='intake'?'填写新报告':'保存后继续';
    if(!data)return '等待选择事件';
    if(key==='intake')return '已登记';
    if(key==='verify')return data.reviews.length?'已有核实记录':'待核实';
    if(key==='dispatch')return data.tasks.length?'已有任务记录':'待安排';
    if(key==='progress')return data.tasks.some(t=>t.status==='completed')?'已有现场结果':data.tasks.length?'查看当前进度':'待安排';
    if(key==='handover')return data.handover_summary.status==='confirmed'?'已确认交接':data.handover_summary.status==='pending'?'交接待核实':'尚无确认交接';
    return data.coordination.status==='closed'?'已协调结案':data.coordination.status==='pending_review'?'待结案审阅':'尚未结案';
  }
  function apply(){
    const index=stages.findIndex(s=>s[0]===selected),meta=stages[index];
    $('stage-title').textContent=meta?meta[1]:'救护事件总览';
    $('stage-subtitle').textContent=meta?meta[2]:'选择当前事件，查看记录并继续下一步处理。';
    $('stage-eyebrow').textContent=meta?`救护协调 / 阶段 ${String(index+1).padStart(2,'0')}`:'救护协调 / 工作空间';
    document.title=(meta?meta[1]:'事件总览')+' · 救护调度';
    const caseStage=!['overview','intake'].includes(selected),available=data&&data.public_id===targetId&&!loading&&!error;
    steps.hidden=selected==='overview';detail.hidden=!caseStage||!available;
    placeholder.hidden=!caseStage||Boolean(available);layout.hidden=caseStage&&!available;
    $('stage-placeholder-title').textContent=loading?'正在读取事件…':error?'事件读取失败':'先选择一条事件';
    $('stage-placeholder-copy').textContent=loading?`正在读取 ${targetId}，请稍候。`:error?`未能读取 ${targetId}，请重试。当前不显示其他事件的操作内容。`:'从事件总览选择已有记录，或新建接报。';
    $('retry-case').hidden=!error;footer.hidden=selected==='overview'||caseStage&&!available;
    for(const [key,view] of Object.entries(views))view.hidden=key!==selected;
    for(const link of document.querySelectorAll('[data-stage]')){
      const active=link.dataset.stage===selected;link.classList.toggle('active',active);
      if(active)link.setAttribute('aria-current','step');else link.removeAttribute('aria-current');
      if(link.tagName==='A')link.href=routeHash(link.dataset.stage);
    }
    for(const node of document.querySelectorAll('[data-state]'))node.textContent=stageState(node.dataset.state);
    layout.classList.toggle('without-context',!caseStage);views.intake.classList.add('intake-layout');
    if(data){
      const activeTask=data.tasks.find(t=>['draft','pending_acceptance','accepted','on_site','cancellation_pending'].includes(t.status));
      const host=activeTask?.status==='draft'?$('dispatch-body'):$('progress-action-host');host.prepend($('task-action-form'));
      const feedbackHost=selected==='dispatch'?$('dispatch-body'):$('task-workspace');feedbackHost.prepend(...taskFeedback);
      const taskNext={draft:'在本页确认内部演示任务',pending_acceptance:'在“救护进度”单独记录接单',accepted:'在“救护进度”单独记录到场',on_site:'在“救护进度”单独记录现场结果',cancellation_pending:'在“救护进度”单独记录停止确认'};
      $('dispatch-summary').textContent=activeTask?`${activeTask.public_id} · ${activeTask.team_name}\n当前状态：${{draft:'草稿',pending_acceptance:'待接单',accepted:'已接单',on_site:'已到场',cancellation_pending:'等待停止确认'}[activeTask.status]}\n下一步：${taskNext[activeTask.status]}。填写该操作的来源、实际时间、说明后，点击“保存所选操作”。\n阶段按钮只切换页面，不会保存或推进任务。\n队伍占用：${activeTask.resource_reserved?'已预留':'未占用'}；外部通知：未发送。`:'当前没有未结束任务，可填写新的现场核查草稿。历史执行情况在“救护进度”查看。阶段按钮只切换页面，不会保存任务操作。';
    }
    $('previous-stage').hidden=index<=0;$('previous-stage').textContent=index>0?'← '+stages[index-1][1]:'上一步';
    $('next-stage').hidden=selected==='intake';$('next-stage').textContent=index===stages.length-1?'返回事件总览':'进入'+(stages[index+1]?.[1]||'事件总览')+' →';
    $('stage-footer-title').textContent=selected==='intake'?'保存报告后进入事实核实':selected==='closure'?'所有协调记录都将保留':'下一阶段：'+(stages[index+1]?.[1]||'事件总览');
    $('stage-footer-note').textContent=selected==='intake'?'请使用表单中的“登记并保存”。':'阶段导航仅切换画面，不会保存当前表单或任务进度；请使用页面内对应的保存按钮。';
    $('case-picker').value=selected==='intake'?'':data?.public_id||'';
    routeNotice.hidden=!hasPending();routeNotice.textContent='存在结果未确认的操作，请回到原事件对应阶段核对并重试。切换页面不会自动再次提交。';
    window.assistantUI?.context(caseStage&&available?data:null);
    window.liveRescueUI?.context(caseStage&&available?data:null);
  }
  async function route(){
    const token=++routeToken,hash=location.hash||'#overview',match=hash.match(/^#events\/(E\d{6,})(?:\/(verify|dispatch|progress|handover|closure))?$/);
    const key=match?(match[2]||'verify'):hash.slice(1),stage=['overview',...stages.map(s=>s[0])].includes(key)?key:'overview';
    const id=match?match[1]:data?.public_id||null;
    if(id!==targetId&&!allowSwitch(id)){history.replaceState(null,'',lastHash||'#overview');apply();return;}
    const changed=selected!==stage||targetId!==id;
    selected=stage;targetId=id;lastHash=routeHash(stage,id);
    if(location.hash!==lastHash)history.replaceState(null,'',lastHash);
    if(changed){workspace.scrollTop=0;$('stage-title').focus({preventScroll:true});}
    apply();
    if(!['overview','intake'].includes(stage)&&id&&(data?.public_id!==id||!detailReady)){
      if(!loading||loadingId!==id)await showDetail(id);if(token!==routeToken)return;
    }
  }
  function listEvents(result){
    const picker=$('case-picker');picker.replaceChildren(new Option('选择当前页事件',''));
    for(const item of result.items)picker.append(new Option(`${item.public_id} · ${item.description.slice(0,24)}`,item.public_id));
    if(data&&!result.items.some(e=>e.public_id===data.public_id))picker.append(new Option(data.public_id,data.public_id));
    picker.value=data?.public_id||'';
  }
  function loaded(value){data=value;loading=false;error=false;dirty=false;const picker=$('case-picker');if(![...picker.options].some(o=>o.value===value.public_id))picker.append(new Option(value.public_id,value.public_id));apply();}
  function startLoading(id){if(targetId!==id)return;loading=true;loadingId=id;error=false;apply();}
  function failed(id){if(targetId!==id)return;loading=false;error=true;apply();}
  nav.addEventListener('click',event=>{const a=event.target.closest('a');if(!a)return;event.preventDefault();go(a.dataset.stage);});
  steps.addEventListener('click',event=>{const button=event.target.closest('button');if(button)go(button.dataset.stage);});
  $('case-picker').addEventListener('change',event=>{if(event.target.value)openEvent(event.target.value,['overview','intake'].includes(selected)?'verify':selected);});
  for(const id of ['new-case','overview-create'])$(id).addEventListener('click',()=>go('intake'));
  $('choose-case').addEventListener('click',()=>go('overview'));
  $('retry-case').addEventListener('click',()=>showDetail(targetId));
  $('previous-stage').addEventListener('click',()=>{const index=stages.findIndex(s=>s[0]===selected);if(index>0)go(stages[index-1][0]);});
  $('next-stage').addEventListener('click',()=>{const index=stages.findIndex(s=>s[0]===selected);go(stages[index+1]?.[0]||'overview');});
  page.addEventListener('input',event=>{if(event.target.closest('form')&&!event.target.closest('#live-rescue-panel')&&selected!=='intake')dirty=true;});
  page.addEventListener('change',event=>{if(event.target.closest('form')&&!event.target.closest('#live-rescue-panel')&&selected!=='intake')dirty=true;});
  function accepts(id){const match=location.hash.match(/^#events\/(E\d{6,})/);return !match||match[1]===id;}
  window.stageUI={go,openEvent,loaded,loading:startLoading,failed,list:listEvents,accepts};
  window.addEventListener('hashchange',route);window.addEventListener('popstate',route);route();
})();
