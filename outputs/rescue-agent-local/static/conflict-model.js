'use strict';
(() => {
  const $=id=>document.getElementById(id),object=$('object'),question=$('question'),run=$('run'),status=$('status');
  let sequence=0,controller=null,basisController=null,sourceController=null,sourceSequence=0,ready=false,remote=false;
  const toolNames={get_conflict_progress:'预警进度',get_conflict_closure_readiness:'结束条件',get_conflict_evidence:'依据与通知责任'};
  const kinds={observation:'原始观测',fact_review:'事实核实',evaluation:'规则评估',draft:'提醒草稿',notification:'模拟通知',feedback:'收到反馈',tracking:'现场跟踪',field_review:'现场复核',closure_action:'结束操作记录'};
  function clearSource(){sourceSequence++;sourceController?.abort();sourceController=null;$('source').replaceChildren();$('source-status').textContent='点击工具引用或记录编号查看。';}
  function clear(){sequence++;controller?.abort();basisController?.abort();controller=null;basisController=null;clearSource();$('answer').replaceChildren();$('basis').textContent='';$('basis-references').replaceChildren();$('usage').textContent='';status.textContent='尚未查询';status.dataset.state='idle';run.disabled=!ready;question.disabled=false;$('basis-run').disabled=!ready;}
  object.addEventListener('change',clear);question.addEventListener('change',clear);
  async function json(url,options){const response=await fetch(url,{cache:'no-store',...options});const body=await response.json();if(!response.ok)throw Error(body.error?.message||'请求未完成，请人工核对。');return body;}
  function usage(body){const calls=body.data?.trace?.api_calls||[];const known=calls.filter(c=>Number.isInteger(c.usage?.total_tokens));const tokens=known.reduce((s,c)=>s+c.usage.total_tokens,0);$('usage').textContent=`本次 ${calls.length} 次调用 · ${known.length?tokens+' tokens'+(known.length<calls.length?'（部分用量未知）':''):'用量未知'} · 会话 ${body.session_attempts}/${body.session_limit} 次。${remote?'实际费用以百炼账单为准。':'本地模拟，不产生百炼费用。'}`;}
  async function readReference(refs,alias){
    clearSource();const token=sequence,serial=sourceSequence,id=object.value,current=new AbortController();sourceController=current;
    $('source-status').textContent='正在读取 '+alias+'…';
    try{
      const body=await json('/api/conflict-model/'+id+'/references/'+refs.token+'/'+alias,{signal:current.signal});
      if(token!==sequence||serial!==sourceSequence)return;
      const view=body.data;
      if(view.object_id!==id||view.origin_request_id!==refs.origin_request_id||view.alias!==alias||view.local_only!==true)throw Error('引用与当前观测不匹配，请重新读取依据。');
      if(view.kind==='tool'){
        const pre=document.createElement('pre');pre.textContent=JSON.stringify(view.data,null,2);$('source').append(pre);
      }else if(view.kind==='record'&&view.data.read_only===true&&view.data.object_id===id&&Array.isArray(view.data.rows)){
        const title=document.createElement('p');title.textContent=alias+' · '+view.data.stage_title;
        const list=document.createElement('dl');
        for(const row of view.data.rows){const label=document.createElement('dt'),value=document.createElement('dd');label.textContent=row.label;value.textContent=row.value;list.append(label,value);}
        $('source').append(title,list);
      }else throw Error('引用格式无效，请人工核对。');
      $('source-status').textContent='已读取 '+id+' · '+alias+' · 仅本机资料；未调用模型。';
    }catch(error){if(token===sequence&&serial===sourceSequence){$('source').replaceChildren();$('source-status').textContent=error.name==='AbortError'?'回查已中止。':error.message;}}
    finally{if(token===sequence&&serial===sourceSequence)sourceController=null;}
  }
  function references(target,refs,citations=[]){
    if(refs.object_id!==object.value||!/^[a-f0-9]{32}$/.test(refs.token)||!Array.isArray(refs.tools)||!Array.isArray(refs.records))throw Error('引用格式无效，请重新查询。');
    const group=document.createElement('div');group.className='reference-list';
    const label=document.createElement('p');label.textContent='工具结果与当前观测原记录（原记录清单不表示模型逐条采用）。点击仅在本机回查。';group.append(label);
    function button(alias,text){const b=document.createElement('button');b.type='button';b.textContent=text;b.addEventListener('click',()=>readReference(refs,alias));group.append(b);}
    for(const row of refs.tools)if(citations.includes(row.id))button(row.id,row.id+' · '+(toolNames[row.name]||row.name));
    for(const row of refs.records)button(row.alias,row.alias+' · '+(kinds[row.kind]||row.kind)+' · v'+row.version);
    target.append(group);
  }
  run.addEventListener('click',async()=>{
    if(!ready||run.disabled)return;
    clear();const token=sequence,id=object.value,key=question.value,client=crypto.randomUUID(),current=new AbortController();controller=current;
    run.disabled=true;question.disabled=true;status.textContent='正在查询；不会自动重试…';status.dataset.state='loading';
    const timer=setTimeout(()=>current.abort(),22000);
    try{
      const body=await json('/api/conflict-model/'+id+'/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:key,client_request_id:client}),signal:current.signal});
      if(token!==sequence)return;
      const data=body.data;
      if(body.object_id!==id||body.question!==key||body.client_request_id!==client||body.request_id!==data?.trace?.request_id||data.trace.mode!==(remote?'remote_chat_completions':'mock_chat_completions'))throw Error('响应与当前观测不匹配，请人工核对。');
      usage(body);
      if(data.status!=='advisory'){status.textContent='查询已转人工核对：'+(data.stop||'UNKNOWN')+'。未自动重试。';status.dataset.state='error';return;}
      if(typeof data.answer!=='string'||!Array.isArray(data.citations))throw Error('响应格式无效，请人工核对。');
      const answer=document.createElement('p');answer.textContent=data.answer;
      const refs=document.createElement('p');refs.textContent='引用：'+data.citations.join('、')+'；工具：'+data.trace.tools.join('、');
      $('answer').append(answer,refs);references($('answer'),body.references,data.citations);status.textContent='查询完成 · '+id+' · '+body.request_id;status.dataset.state='success';
    }catch(error){if(token===sequence){$('answer').replaceChildren();status.dataset.state='error';status.textContent=error.name==='AbortError'?'等待已中止，服务端调用可能仍在完成；不会自动重试，请先等待再核对。':error.message;}}
    finally{clearTimeout(timer);if(token===sequence){run.disabled=!ready;question.disabled=false;controller=null;}}
  });
  $('basis-run').addEventListener('click',async()=>{
    const token=sequence,id=object.value,current=new AbortController();basisController?.abort();basisController=current;$('basis-run').disabled=true;
    clearSource();$('basis-references').replaceChildren();
    try{const body=await json('/api/conflict-model/'+id+'/basis',{signal:current.signal});if(token===sequence&&body.object_id===id){$('basis').textContent=JSON.stringify(body.data,null,2);references($('basis-references'),body.references);}}
    catch(error){if(token===sequence){$('basis').textContent='依据读取未完成，请人工核对。';$('basis-references').replaceChildren();}}
    finally{if(token===sequence){$('basis-run').disabled=false;basisController=null;}}
  });
  Promise.all([json('/api/conflict-model/health'),json('/api/conflict-model/observations')]).then(([health,list])=>{
    if(health.read_only!==true||health.synthetic_only!==true||!['remote_chat_completions','mock_chat_completions'].includes(health.model_mode)||health.model_usage_billed!==(health.model_mode==='remote_chat_completions')||health.model_pricing_known!==false)throw Error('演示模式校验失败。');
    remote=health.model_mode==='remote_chat_completions';$('mode').textContent=remote?'百炼真实模型 · 每次查询可能计费 · 仅合成数据；更改模式需重启服务。':'本地脚本模拟 · 不调用百炼；真实模式需显式启动并重启服务。';
    for(const scene of list.data){const option=document.createElement('option');option.value=scene.public_id;option.textContent=scene.public_id+' · '+scene.label;object.append(option);}
    ready=object.options.length>0;object.disabled=!ready;clear();
  }).catch(()=>{$('mode').textContent='无法校验合成演示，请重新启动服务。';ready=false;run.disabled=true;});
})();
