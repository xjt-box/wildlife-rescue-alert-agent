'use strict';
(() => {
  const byId=id=>document.getElementById(id), form=byId('event-form');
  const panel=document.createElement('section');panel.className='intake-workspace';panel.id='intake-workspace';
  panel.innerHTML='<h3>接报草稿</h3><div class="intake-actions"><button id="intake-start" type="button" class="button">新建接报草稿</button></div><div id="intake-body" hidden><label for="intake-message">接报原话</label><textarea id="intake-message" rows="5" placeholder="地点：东门巡护点&#10;动物：疑似受伤鸟类&#10;数量：未知&#10;人员安全：未知"></textarea><div class="intake-actions"><button id="intake-append" type="button" class="button">追加原话</button><button id="intake-extract" type="button" class="button">提取候选</button><button id="intake-refresh" type="button" class="button">重新读取</button></div><div id="intake-safety" class="notice warning" hidden></div><div id="intake-existing" class="notice" hidden>涉及已有事件时，请回原事件核实流程；此处只登记新报告。</div><div id="intake-transcript" class="intake-transcript"></div><div id="intake-questions"></div><div id="intake-fields" class="intake-fields"></div><label class="intake-review"><input id="intake-reviewed" type="checkbox"><span>已核对本次原话与全部候选，未知项如实保留；尚未核实事实。</span></label><button id="intake-adopt" type="button" class="button">采用到登记表</button><button id="intake-unlink" type="button" class="button">解除关联，转人工登记</button></div><p id="intake-status" class="intake-status" role="status" aria-live="polite"></p>';
  form.before(panel);
  const checkSave=document.createElement('button');checkSave.id='intake-check-save';checkSave.type='button';checkSave.className='button';checkSave.textContent='核对原保存结果';checkSave.hidden=true;panel.append(checkSave);
  checkSave.addEventListener('click',()=>window.registrationUI?.check());
  const copyActions=document.createElement('div');copyActions.className='intake-actions';
  const exportCopy=document.createElement('button');exportCopy.type='button';exportCopy.id='intake-export-copy';exportCopy.className='button';exportCopy.textContent='保存草稿副本';
  const importCopy=document.createElement('button');importCopy.type='button';importCopy.id='intake-import-copy';importCopy.className='button';importCopy.textContent='从副本新建草稿';
  const copyFile=document.createElement('input');copyFile.type='file';copyFile.id='intake-copy-file';copyFile.accept='.json,application/json';copyFile.hidden=true;
  copyActions.append(exportCopy,importCopy,copyFile);panel.append(copyActions);
  const labels={location_label:'地点',observed_at:'观察时间',animal_description:'动物描述',quantity:'数量',personnel_risk:'人员安全'};
  const states={missing:'未提及',reported:'原话提及，未核实',ambiguous:'含糊，按未知保留',conflict:'冲突待选择',manual:'人工填写，未核实'};
  let link=null, snapshot=null, working=false, locked=false, saving=false, adopted=false, invalidated=false, generation=0;
  const storage='rescue-intake-link';
  const pendingFields=new Map();
  try {link=JSON.parse(sessionStorage.getItem(storage)||'null');}catch{}
  const message=text=>{byId('intake-status').textContent=text;};
  const pending=()=>{if(window.registrationUI)return window.registrationUI.pending();try{return JSON.parse(sessionStorage.getItem('rescue-demo-pending-submission')||'null');}catch{return null;}};
  function persist(){try{if(link)sessionStorage.setItem(storage,JSON.stringify(link));else sessionStorage.removeItem(storage);}catch{}}
  async function request(path,body){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),30000);
    try{
      const response=await fetch(path,{method:body?'POST':'GET',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json',...(link?{'X-Intake-Draft':link.id,'X-Intake-Capability':link.capability}:{})},
        ...(body?{body:JSON.stringify(body)}:{})});
      const result=await response.json();if(!response.ok)throw Error(result.error?.message||'草稿请求失败。');return result.data;
    }finally{clearTimeout(timer);}
  }
  function render(){
    byId('intake-body').hidden=!link;
    const frozen=locked||Boolean(pending())||['registered','pending','expired','discarded'].includes(snapshot?.state);
    for(const control of panel.querySelectorAll('button,input,textarea,select'))control.disabled=working||frozen;
    byId('intake-start').disabled=working||locked||Boolean(pending());
    byId('intake-refresh').disabled=working||!link;
    exportCopy.disabled=working||frozen||!snapshot?.messages.length;
    importCopy.disabled=working||locked||Boolean(pending());copyFile.disabled=importCopy.disabled;
    checkSave.hidden=!pending();checkSave.disabled=working||saving||!pending();
    byId('intake-adopt').disabled=working||frozen||pendingFields.size>0||!byId('intake-reviewed').checked||!snapshot?.messages.length||Boolean(byId('intake-message').value.trim());
    if(!snapshot)return;
    byId('intake-transcript').textContent=snapshot.messages.map((m,i)=>`T${i+1}：${m}`).join('\n');
    byId('intake-safety').hidden=!snapshot.safety_notice;byId('intake-safety').textContent=snapshot.safety_notice||'';
    byId('intake-existing').hidden=!snapshot.existing_event_notice;
    const questions=byId('intake-questions');questions.replaceChildren();
    for(const q of snapshot.questions){const p=document.createElement('p');p.textContent=q.text;questions.append(p);}
    const fields=byId('intake-fields');fields.replaceChildren();
    for(const [key,label]of Object.entries(labels)){
      const c=snapshot.candidates[key],row=document.createElement('div');row.className='intake-field';
      const title=document.createElement('label');title.htmlFor='intake-'+key;title.textContent=label+' · '+states[c.state];
      const control=document.createElement(key==='personnel_risk'?'select':'input');control.id='intake-'+key;
      if(key==='personnel_risk')for(const [value,text]of Object.entries({unknown:'未知',no_injury_reported:'暂无人员受伤报告',possible_danger:'存在人员危险'})){const o=document.createElement('option');o.value=value;o.textContent=text;control.append(o);}
      if(key==='quantity'){control.type='number';control.min=1;control.max=999;}
      control.value=c.value??(key==='personnel_risk'?'unknown':'');control.disabled=working||frozen;
      if(pendingFields.has(key))control.value=pendingFields.get(key);
      control.addEventListener('input',()=>{
        pendingFields.set(key,control.value);byId('intake-reviewed').checked=false;
        updateAdopt();message('候选字段有未确认的修改，请点击对应的“确认”或“暂不清楚”后重新核对采用。');
      });
      const source=document.createElement('p');source.className='intake-evidence';source.textContent=c.evidence.map(r=>`${r.turn_id} [${r.start},${r.end}] ${r.quote}`).join('\n')||(c.state==='manual'?'本次人工填写':'未知');
      const edit=document.createElement('button');edit.type='button';edit.className='button';edit.textContent='确认'+label;edit.disabled=working||frozen;
      edit.addEventListener('click',()=>{
        const unknown=control.value===''||(key==='personnel_risk'&&control.value==='unknown');
        act('correct',{field:key,value:unknown?null:key==='quantity'?Number(control.value):control.value,unknown});
      });
      const unknown=document.createElement('button');unknown.type='button';unknown.className='button';unknown.textContent='暂不清楚';unknown.disabled=working||frozen;
      unknown.addEventListener('click',()=>act('correct',{field:key,value:null,unknown:true}));
      const actions=document.createElement('div');actions.className='intake-actions';actions.append(edit,unknown);row.append(title,control,source,actions);fields.append(row);
    }
    if(snapshot.state==='registered')message(`已登记：${snapshot.registered_event}。本草稿不可再次登记。`);
    if(['expired','discarded'].includes(snapshot.state))message('草稿已过期或丢弃，原话保留供核对；请明确新建草稿。');
  }
  async function run(operation){
    if(working)return;working=true;render();const token=generation;
    try{await operation(token);}catch(error){message(error.name==='AbortError'?'草稿请求超时，原话保留。请重新读取当前版本后继续。':error.message);byId('intake-reviewed').checked=false;}
    finally{working=false;render();}
  }
  async function act(action,extra={}){
    await run(async token=>{
      const value=await request('/api/intake/action',{action,expected_revision:snapshot.revision,request_id:crypto.randomUUID(),...extra});
      if(token!==generation)return;
      const current=await request('/api/intake/current');
      if(token!==generation)return;
      snapshot=current;adopted=false;invalidated=false;byId('intake-reviewed').checked=false;
      if(current.revision!==value.revision)throw Error('草稿已在其他页面变化，请核对当前版本后继续。');
      if(action==='correct')pendingFields.delete(extra.field);
      if(action==='append')byId('intake-message').value='';message('草稿已更新，候选均待人工核对。');
    });
  }
  byId('intake-start').addEventListener('click',()=>{
    if(pending()||locked)return;
    if(link&&!window.confirm('新建会离开当前草稿。未保存原话不会自动恢复，仍要继续吗？'))return;
    run(async()=>{generation++;const data=await request('/api/intake/create',{});snapshot=data.snapshot;pendingFields.clear();link={id:snapshot.draft_id,capability:data.capability};persist();adopted=false;invalidated=false;form.reset();byId('intake-message').value='';byId('intake-reviewed').checked=false;byId('description').readOnly=false;message('请录入接报原话。字段式候选需逐项人工核对。');});
  });
  byId('intake-append').addEventListener('click',()=>act('append',{text:byId('intake-message').value}));
  byId('intake-extract').addEventListener('click',()=>act('extract'));
  byId('intake-refresh').addEventListener('click',()=>run(async()=>{snapshot=await request('/api/intake/current');adopted=false;invalidated=false;byId('intake-reviewed').checked=false;message('已读取当前草稿，请重新核对采用。');}));
  function updateAdopt(){byId('intake-adopt').disabled=pendingFields.size>0||!byId('intake-reviewed').checked||working||locked||Boolean(pending())||['registered','pending','expired','discarded'].includes(snapshot?.state)||!snapshot?.messages.length||Boolean(byId('intake-message').value.trim());}
  byId('intake-reviewed').addEventListener('change',updateAdopt);
  byId('intake-message').addEventListener('input',()=>{byId('intake-reviewed').checked=false;updateAdopt();});
  byId('intake-adopt').addEventListener('click',()=>run(async()=>{
    if(pendingFields.size)throw Error('候选字段仍有未确认修改，请先逐项确认后重新核对。');
    if(byId('intake-message').value.trim())throw Error('还有原话未追加，请先追加或明确清除后重新核对。');
    if(invalidated){
      for(const key of Object.keys(labels)){
        const input=byId(key);let value=input.value||null;
        if(key==='quantity')value=value===null?null:Number(value);
        if(key==='personnel_risk'&&value==='unknown')value=null;
        if(key==='observed_at'&&value)value+=':00+08:00';
        snapshot=await request('/api/intake/action',{action:'correct',expected_revision:snapshot.revision,request_id:crypto.randomUUID(),field:key,value,unknown:value===null});
      }
    }
    const preparedSnapshot=await request('/api/intake/action',{action:'prepare',expected_revision:snapshot.revision,request_id:crypto.randomUUID(),reviewed:byId('intake-reviewed').checked,reported_by:byId('reported_by').value.trim()||null});
    snapshot=await request('/api/intake/current');adopted=false;
    if(snapshot.revision!==preparedSnapshot.revision||snapshot.state!=='prepared')throw Error('采用结果已变化，请核对当前版本后继续。');
    for(const[key,value]of Object.entries(snapshot.prepared.payload)){const input=form.elements.namedItem(key);if(input)input.value=key==='observed_at'&&value?new Date(new Date(value).getTime()+8*3600000).toISOString().slice(0,16):(value??'');}
    byId('description').readOnly=true;adopted=true;invalidated=false;message('已带入登记表，尚未保存事件。');
    byId('description').dispatchEvent(new Event('input',{bubbles:true}));
  }));
  byId('intake-unlink').addEventListener('click',()=>{
    if(pending()||locked)return;if(!confirm('解除后转为人工登记，完整对话关联将取消，仍要继续吗？'))return;
    generation++;link=null;snapshot=null;pendingFields.clear();adopted=false;persist();byId('description').readOnly=false;render();message('已转人工登记。');
  });
  exportCopy.addEventListener('click',()=>{
    if(pendingFields.size||byId('intake-message').value.trim()||invalidated){message('还有未确认字段、未追加原话或登记表修改，请先确认并追加，再保存副本。');return;}
    run(async()=>{
      const documentCopy=await request('/api/intake/export',{});
      const text=JSON.stringify(documentCopy,null,2),blob=new Blob([text],{type:'application/json'});
      if(blob.size>16000)throw Error('副本超过大小限制，未下载。');
      const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='接报草稿副本.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
      message('已生成草稿副本下载，尚未登记事件。文件含接报原话，请自行妥善保管；恢复后须重新核对。');
    });
  });
  importCopy.addEventListener('click',()=>{if(!working&&!locked&&!pending())copyFile.click();});
  copyFile.addEventListener('change',async()=>{
    const file=copyFile.files[0];copyFile.value='';if(!file||working||locked||pending())return;
    if(file.size>16000){message('副本文件过大，未读取；当前草稿保持。');return;}
    if(!confirm('这会用副本内容新建草稿，离开当前未保存输入。副本可能来自后来已登记的事件；请确认没有结果待核对的原登记，且本次确需新建。恢复不会证明事实真实，也不会自动登记。继续吗？'))return;
    run(async()=>{
      const rawDocument=await file.text();
      const data=await request('/api/intake/import',{raw_document:rawDocument,confirmed_new:true});
      generation++;snapshot=data.snapshot;link={id:snapshot.draft_id,capability:data.capability};persist();
      pendingFields.clear();adopted=false;invalidated=false;form.reset();byId('description').readOnly=false;byId('intake-message').value='';byId('intake-reviewed').checked=false;
      message('已从副本新建草稿；副本内容未经核实，请重新核对、采用后再登记。');
    });
  });
  form.addEventListener('input',event=>{if(link&&adopted&&event.isTrusted){invalidated=true;byId('intake-reviewed').checked=false;message('登记字段已更改，请重新核对并采用。');}});
  window.addEventListener('beforeunload',event=>{if(link&&!locked&&!pending()&&(snapshot?.messages.length||byId('intake-message').value.trim())&&snapshot?.state!=='registered'){event.preventDefault();event.returnValue='';}});
  window.addEventListener('hashchange',()=>{if(link&&location.hash!=='#intake'&&snapshot?.state!=='registered'){if(pending())notice('本次登记结果待核对，原内容与提交标识已保留。',true);else notice('未保存的接报草稿仍保留在本页，返回接报登记继续。');}});
  window.intakeUI={
    async submission(payload){
      if(!link)return null;
      if(working||pendingFields.size||byId('intake-message').value.trim())throw Error('草稿仍在更新、候选字段未确认或还有原话未追加，请先核对当前草稿。');
      if(!adopted||invalidated||!snapshot?.prepared)throw Error('请先核对当前草稿并采用到登记表。');
      const current=await request('/api/intake/current');
      if(current.revision!==snapshot.revision||['registered','expired','discarded','pending'].includes(current.state))throw Error('草稿状态已变化，请重新读取并核对原结果。');
      // Use the frozen host payload, retaining exact seconds and original time zone.
      return {key:snapshot.prepared.submission_key,payload:snapshot.prepared.payload,intake:{...link}};
    },
    saved(id){locked=false;adopted=false;byId('description').readOnly=false;if(snapshot){snapshot.state='registered';snapshot.registered_event=id;}render();},
    pendingChanged(value,inFlight=false){locked=value;saving=inFlight;render();}
  };
  const original=pending();if(original?.intake){link=original.intake;locked=true;persist();}
  if(link)run(async()=>{snapshot=await request('/api/intake/current');message('已恢复草稿标识，未保存内容需重新核对；原待核对请求保持。');});else render();
})();
