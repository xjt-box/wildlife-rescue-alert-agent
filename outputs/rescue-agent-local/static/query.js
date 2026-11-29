'use strict';
(() => {
  const panel=document.createElement('details');panel.id='query-panel';panel.className='assistant-panel';panel.hidden=true;
  panel.innerHTML='<summary>合成问答 <span id="query-mode">正在检查模型</span></summary><p id="query-usage-note" class="query-usage-note"></p><label for="query-question">查询事项</label><select id="query-question"><option value="progress">救护进度</option><option value="destination">动物去向</option><option value="gaps">待核实事项</option></select><p id="query-message"></p><button id="query-run" type="button" class="button">查询</button><p id="query-status" role="status" aria-live="polite"></p><div id="query-result"></div>';
  document.querySelector('.case-context').append(panel);
  const select=panel.querySelector('select'),button=panel.querySelector('button'),status=panel.querySelector('#query-status'),result=panel.querySelector('#query-result');
  const questions={progress:'当前救护进展到哪一步？',destination:'动物移交到哪里，接收确认了吗？',gaps:'当前基础事实还有哪些需要核实？'};
  const tools={get_event_facts:'事件事实',get_rescue_progress:'救护进度',get_handover_destination:'交接去向'};
  let enabled=false,eventId=null,contextKey='',sequence=0,controller=null,modelMode='mock_chat_completions',remoteAvailable=false,usageBilled=false,pricingKnown=false;
  function applyMode(){
    const label=remoteAvailable?'百炼真实模型 · 合成只读':'本地模拟';
    panel.querySelector('#query-mode').textContent=label;
    panel.querySelector('#query-usage-note').textContent=usageBilled
      ?'每次查询会产生真实百炼调用；页面仅显示 tokens，费用请以百炼账单为准。切换模式需修改环境变量并重启服务。'
      :'当前为本地模拟，不调用百炼。切换到远程模式需修改环境变量并重启服务。';
    document.querySelector('.mode-badge').textContent=remoteAvailable?'合成验证 · 只读 · 百炼模型已配置':'合成验证 · 只读 · 本地模拟';
    document.querySelector('.stage-fineprint').textContent=remoteAvailable?'本地合成练习 · 百炼只读问答 · 不开放业务写入及外部通知':'本地合成练习 · 本地模拟问答 · 不开放外部通知';
  }
  function clear(){
    sequence++;controller?.abort();controller=null;result.replaceChildren();status.textContent='尚未查询';
    status.dataset.state='idle';button.disabled=!eventId;button.textContent='查询';select.disabled=false;
    panel.removeAttribute('aria-busy');
  }
  function context(data){
    const key=data?JSON.stringify([data.public_id,data.record_version,data.tasks.map(t=>[t.public_id,t.record_version]),data.handovers.map(h=>[h.public_id,h.record_version]),data.coordination]):'';
    if(key===contextKey)return;
    contextKey=key;eventId=data?.public_id||null;clear();panel.hidden=!enabled||!eventId;
  }
  function line(label,value){const p=document.createElement('p'),strong=document.createElement('strong');strong.textContent=label+'：';p.append(strong,document.createTextNode(value));result.append(p);}
  function message(){panel.querySelector('#query-message').textContent=questions[select.value];}
  select.addEventListener('change',()=>{clear();message();});message();
  button.addEventListener('click',async()=>{
    if(!enabled||!eventId||button.disabled)return;
    clear();const id=eventId,key=select.value,token=sequence,current=new AbortController();controller=current;
    button.disabled=true;select.disabled=true;status.textContent='正在查询 '+id+'…';status.dataset.state='loading';panel.setAttribute('aria-busy','true');
    const timer=setTimeout(()=>current.abort(),22000);
    try{
      const response=await fetch('/api/v1/events/'+id+'/assistant-query?question='+encodeURIComponent(key),{cache:'no-store',signal:current.signal});
      const body=await response.json();
      if(token!==sequence||eventId!==id)return;
      if(!response.ok)throw Error(body.error?.message||'查询失败，请重试。');
      if(body.event_id!==id||body.question!==key||body.request_id!==body.data?.trace?.request_id||body.data?.trace?.mode!==modelMode||body.data?.model_connected!==remoteAvailable)throw Error('响应资料不匹配，请重新查询。');
      const data=body.data;
      if(data.status!=='advisory')throw Error('模型问答未完成（'+(data.trace?.stop||'UNKNOWN')+'），请人工核对或重试。');
      if(typeof data.answer!=='string'||!Array.isArray(data.citations)||!Array.isArray(data.trace.tools)||!Array.isArray(data.trace.api_calls))throw Error('响应格式有误，请重试。');
      status.textContent='查询完成 · '+(remoteAvailable?'百炼真实模型':'本地模拟')+' · '+id+' · '+body.request_id;status.dataset.state='success';
      line('问题',questions[key]);line('答复',data.answer);line('依据',data.citations.join('、'));
      line('工具记录',data.trace.tools.map(t=>t.id+' '+(tools[t.name]||t.name)).join('；'));
      const usage=data.trace.api_calls.reduce((sum,item)=>sum+(item.usage?.total_tokens||0),0);
      line(remoteAvailable?'模型调用':'模拟协议',data.trace.api_calls.length+'次 · '+data.trace.elapsed_ms+'毫秒 · '+(usage?usage+' tokens':'用量未知'));
      line('资料指纹',data.basis.slice(0,12));line('核验状态','措辞未经专业核验；现场任务完成不代表康复。');
    }catch(error){if(token===sequence){result.replaceChildren();status.dataset.state='error';status.textContent=error.name==='AbortError'?'查询超时，请重试。':error.message;button.textContent='重试';}}
    finally{clearTimeout(timer);if(token===sequence){button.disabled=!eventId;select.disabled=false;controller=null;panel.removeAttribute('aria-busy');}}
  });
  window.queryUI={context};
  fetch('/api/v1/health',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json();}).then(data=>{
    enabled=data.synthetic_readonly===true;
    modelMode=data.model_mode;
    remoteAvailable=data.remote_transport_available===true;
    usageBilled=data.model_usage_billed;
    pricingKnown=data.model_pricing_known;
    if(!['mock_chat_completions','remote_chat_completions'].includes(modelMode)||remoteAvailable!==(modelMode==='remote_chat_completions')||typeof usageBilled!=='boolean'||pricingKnown!==false||usageBilled!==remoteAvailable)throw Error();
    applyMode();panel.hidden=!enabled||!eventId;
  }).catch(()=>{enabled=false;panel.hidden=true;});
})();
