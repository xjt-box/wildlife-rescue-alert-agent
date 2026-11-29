'use strict';
(() => {
  const host=document.querySelector('.case-context');
  const panel=document.createElement('details');panel.id='assistant-panel';panel.className='assistant-panel';
  panel.innerHTML='<summary>辅助梳理 <span>离线</span></summary><p>本地规则摘要 · 非模型生成</p><button id="assistant-load" class="button" type="button">读取当前资料</button><p id="assistant-status" role="status"></p><div id="assistant-result"></div>';
  host.append(panel);
  const button=document.getElementById('assistant-load'),status=document.getElementById('assistant-status'),result=document.getElementById('assistant-result');
  const names={location_label:'地点',observed_at:'观察时间',animal_description:'动物描述',quantity:'动物数量',personnel_risk:'人员安全'};
  const states={unknown:'未知',no_injury_reported:'报告称无人受伤',possible_danger:'记录紧迫危险',draft:'草稿',pending_acceptance:'待接单',accepted:'已接单',on_site:'已到场',completed:'现场任务完成',cancelled:'已取消',rejected:'已拒接',cancellation_pending:'等待停止确认',pending:'待核实 / 审阅',confirmed:'人工已确认',voided:'已作废',withdrawn:'已撤回',reopened:'已重新处理'};
  let contextKey='',eventId=null,sequence=0,controller=null;
  function context(data){
    window.queryUI?.context(data);
    const key=data?JSON.stringify([data.public_id,data.record_version,data.tasks.map(t=>[t.public_id,t.record_version]),data.handovers.map(h=>[h.public_id,h.record_version]),data.coordination]):'';
    if(key===contextKey)return;
    contextKey=key;eventId=data?.public_id||null;sequence++;controller?.abort();controller=null;
    result.replaceChildren();status.textContent='';button.disabled=!eventId;button.textContent='读取当前资料';
  }
  function line(title,value){const p=document.createElement('p'),strong=document.createElement('strong');strong.textContent=title+'：';p.append(strong,document.createTextNode(value));result.append(p);}
  button.addEventListener('click',async()=>{
    if(!eventId)return;
    const id=eventId,token=++sequence;button.disabled=true;status.textContent='正在读取 '+id+'…';result.replaceChildren();
    controller=new AbortController();const currentController=controller,timer=setTimeout(()=>currentController.abort(),10000);
    try{
      const response=await fetch('/api/v1/events/'+id+'/assistant-briefing',{cache:'no-store',signal:controller.signal});
      const body=await response.json();if(!response.ok)throw new Error(body.error?.message||'读取失败，请重试。');
      if(token!==sequence||id!==eventId)return;
      const data=body.data,snapshot=data.snapshot;
      if(snapshot.event_id!==id)throw new Error('事件资料不匹配，请重新读取。');
      status.textContent=id+' · 截至 '+data.generated_at.replace('T',' ')+' · '+body.request_id;
      for(const [key,label] of Object.entries(names))line(label,(states[snapshot.facts[key]]||snapshot.facts[key]||'未知')+'（'+(snapshot.verified_fields.includes(key)?'本次已核实':'待核实')+'）');
      line('最近核实记录',snapshot.latest_review_recorded_at?snapshot.latest_review_recorded_at.replace('T',' ')+'（记录保存时间，非观察时间）':'尚无核实记录');
      line('待核实项',data.needs_verification.map(k=>names[k]).join('、')||'基础字段已有本次核实标记');
      line('救护进度',snapshot.tasks.length?snapshot.tasks.map(t=>t.public_id+' '+(states[t.status]||t.status)+' · 任务依据 v'+t.based_event_version+' / 当前 v'+snapshot.event_version+(t.facts_stale?'（依据已过时，须重新核对；该状态为历史记录）':'（依据版本一致）')).join('；'):'尚无内部任务记录');
      line('交接去向',snapshot.handovers.length?snapshot.handovers.map(h=>h.public_id+' '+(states[h.status]||h.status)+' · '+(h.institution_name||'接收机构待补充')+(h.facts_stale?'（事实已变化，需重新核对）':'')).join('；'):'尚无交接记录，去向未知');
      line('协调结案',snapshot.closures.length?snapshot.closures.map(c=>c.public_id+' '+(states[c.status]||c.status)).join('；'):'尚无结案记录');
      line('资料版本',snapshot.basis.slice(0,12));line('边界',data.limitations.join(' '));
    }catch(error){if(token===sequence){status.textContent=error.name==='AbortError'?'读取超时，请重试。':error.message;button.textContent='重新读取资料';}}
    finally{clearTimeout(timer);if(token===sequence){button.disabled=false;controller=null;}}
  });
  button.disabled=true;window.assistantUI={context};
})();
