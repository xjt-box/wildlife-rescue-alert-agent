'use strict';
(() => {
 const panel=document.createElement('div');panel.id='live-conflict-panel';panel.className='live-conflict';panel.hidden=true;panel.setAttribute('role','region');panel.setAttribute('aria-labelledby','lc-title');
 panel.innerHTML='<h2 id="lc-title">询问当前观测</h2><p>同观测已保存资料 · 脚本模拟，未调用真实模型</p><p id="lc-note">仅查询已保存记录；未保存的业务输入不会进入回答。</p><p id="lc-urgent" class="live-conflict-alert" role="alert" hidden></p><form id="lc-form" novalidate><label for="lc-question">想了解什么？</label><textarea id="lc-question" maxlength="1000" rows="3" placeholder="例如：通知收到了吗？为什么不能结束？" aria-describedby="lc-note"></textarea><div class="live-conflict-actions"><button id="lc-send" type="submit" class="button primary">查询已保存资料</button><button id="lc-clear" type="button" class="button">清空</button></div></form><p id="lc-status" role="status" aria-live="polite"></p><div id="lc-result"></div><div id="lc-source" class="live-conflict-source" hidden><h2>本机原记录</h2><p>来源仅供本机核对，不代表资料验真。</p><div id="lc-source-content"></div></div>';
 document.getElementById('conflict-explanation').after(panel);
 const $=name=>document.getElementById('lc-'+name);
 let selected='',objectId='',key='',epoch=0,controller=null,busy=false,locked=true,saved=null,sessionId=null,expiryTimer=null,expiresAt=0;
 function text(tag,value,cls){const node=document.createElement(tag);node.textContent=value;if(cls)node.className=cls;return node;}
 function controls(){$('question').disabled=busy||locked||!objectId;$('send').disabled=busy||locked||!objectId||!$('question').value.trim();$('send').textContent=busy?'正在读取…':'查询已保存资料';}
 function reset(message=''){epoch++;controller?.abort();controller=null;clearTimeout(expiryTimer);expiresAt=0;busy=false;saved=null;$('result').replaceChildren();$('source-content').replaceChildren();$('source').hidden=true;$('status').textContent=message;controls();}
 function expire(){if(expiresAt&&Date.now()>=expiresAt)reset('资料已到相关期限，旧回答已清除，请重新提问。');}
 function schedule(data){
  const instants=[];for(const tool of data.tool_results){const d=tool.data.deadlines;if(!d)continue;const checked=Date.parse(d.checked_at);for(const [field,flag,offset] of [['confirm_by','confirm_expired',0],['next_review_at','review_expired',0],['observation_valid_until','observation_expired',1]]){const at=Date.parse(d[field])+offset;if(!d[flag]&&Number.isFinite(at)&&at>=checked)instants.push(at);}}
  if(instants.length){expiresAt=Math.min(...instants);expiryTimer=setTimeout(expire,Math.min(2147483647,Math.max(0,expiresAt-Date.now())));}
 }
 function context(data,id,view,blocked){
  locked=blocked||!data;objectId=data?.public_id||'';panel.hidden=!objectId||['overview','register'].includes(view);
  const next=JSON.stringify(data);if(next!==key||id!==selected){const changed=id!==selected;key=next;selected=id;reset(objectId?'已选 '+objectId+'，请查询最新保存资料。':'');if(changed){$('question').value='';$('urgent').hidden=true;}$('note').textContent='仅查询已保存记录；未保存的业务输入不会进入回答。';}
  if(locked&&(saved||busy))reset('业务正在保存或核对，旧回答已清除。');controls();
 }
 async function read(url,options,token){const active=new AbortController();controller=active;const timer=setTimeout(()=>active.abort(),30000);try{const r=await fetch(url,{...options,cache:'no-store',signal:active.signal}),body=await r.json();if(token!==epoch)return null;if(!r.ok)throw Error(body.error?.message||'读取失败，请重试。');return body;}finally{clearTimeout(timer);if(controller===active)controller=null;}}
 function validate(data,id){if(data.domain!=='conflict'||data.object_id!==id||data.mode!=='scripted_mock'||data.model_connected!==false||data.external_allowed!==false||data.environment!=='editable_synthetic_session'||typeof data.session_id!=='string'||typeof data.time_basis!=='string'||(sessionId&&sessionId!==data.session_id))throw Error('回答归属校验失败，请重新打开本练习。');sessionId=data.session_id;}
 async function source(ref,answer){
  expire();if(busy||locked||saved!==answer)return;const id=objectId,token=++epoch;busy=true;controls();$('source-content').replaceChildren();$('source').hidden=false;$('status').textContent='正在读取本次回答的原记录…';
  try{const body=await read('/api/live-conflict/source?'+new URLSearchParams({observation_id:id,request_id:answer.request_id,record_id:ref.record_id}),{},token);if(!body||id!==objectId||saved!==answer)return;const s=body.data;
   if(s.domain!=='conflict'||s.session_id!==answer.session_id||s.object_id!==id||s.request_id!==answer.request_id||s.basis!==answer.basis||s.time_basis!==answer.time_basis||s.record.record_id!==ref.record_id||s.record.version!==ref.record_version||!s.read_only||s.model_connected!==false)throw Error('原记录与本次回答不一致，请重新提问。');
   $('source-content').append(text('p',id+' · '+s.stage_title+' · '+ref.record_id+' · 版本 '+ref.record_version));const dl=document.createElement('dl');for(const row of s.rows)dl.append(text('dt',row.label),text('dd',row.value));$('source-content').append(dl);$('status').textContent='已读取原记录 · '+answer.request_id;
  }catch(error){if(token===epoch)reset(error.name==='AbortError'?'读取超时，请重新查询资料。':error.message);}
  finally{if(token===epoch){busy=false;controls();}}
 }
 function show(data){
  const refs=new Map();for(const tool of data.tool_results){if(tool.request_id!==data.request_id||tool.domain!=='conflict'||tool.object_id!==objectId||tool.session_id!==sessionId||tool.basis!==data.basis||tool.time_basis!==data.time_basis)throw Error('工具资料归属不符。');for(const ref of tool.citations){if(ref.request_id!==data.request_id||ref.domain!=='conflict'||ref.object_id!==objectId||ref.tool_result_id!==tool.tool_result_id)throw Error('引用归属不符。');refs.set([ref.request_id,ref.domain,ref.object_id,ref.tool_result_id,ref.citation_id].join('/'),ref);}}
  const used=new Map();for(const claim of data.claim_citations)for(const id of claim.citations){const ref=refs.get(id);if(!ref)throw Error('回答缺少对应引用。');used.set(ref.record_id,ref);}
  const nodes=[text('p',data.answer,'live-conflict-answer'),text('p','读取时点：'+data.generated_at+' · '+data.request_id),text('p',data.boundary)];
  const kinds={observation:'原始报告',fact_review:'核实记录',evaluation:'评估记录',draft:'提醒记录',notification:'通知记录',feedback:'收到反馈',tracking:'跟踪记录',field_review:'现场复核',closure_action:'结束记录'};
  for(const ref of used.values()){const button=text('button','查看依据 · '+(kinds[ref.record_kind]||'业务记录')+' · '+ref.record_id,'button live-conflict-ref');button.type='button';button.addEventListener('click',()=>source(ref,data));nodes.push(button);}
  $('result').replaceChildren(...nodes);saved=data;schedule(data);
 }
 $('question').addEventListener('input',()=>{controls();$('urgent').hidden=!['正在追人','有人受伤','人员受伤','正在威胁','紧急危险'].some(w=>$('question').value.includes(w));$('urgent').textContent='优先确保人员安全，并联系当地应急或专业人员；系统未代为呼叫。';});
 $('clear').addEventListener('click',()=>{reset('已清空本次问答。');$('question').value='';$('urgent').hidden=true;controls();});
 $('form').addEventListener('submit',async event=>{event.preventDefault();const message=$('question').value.trim();if(busy||locked||!objectId)return;if(!message||Array.from(message).length>1000){$('status').textContent='请输入一至一千字的问题。';return;}reset();const id=objectId,token=epoch;busy=true;controls();$('status').textContent='正在读取 '+id+' 的已保存资料…';
  try{const body=await read('/api/live-conflict/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({observation_id:id,message})},token);if(!body||id!==objectId)return;validate(body.data,id);if(body.request_id!==body.data.request_id)throw Error('请求标识不匹配。');show(body.data);$('status').textContent=body.data.status==='advisory'?'已读取当前已保存资料。':'本次需要人工处理，未执行任何业务操作。';}
  catch(error){if(token===epoch)reset(error.name==='AbortError'?'读取超时，问题已保留，可重试。':error.message);}
  finally{if(token===epoch){busy=false;controls();}}
 });
 document.querySelector('.page').addEventListener('input',event=>{if(!panel.contains(event.target)&&event.target.closest('form')){reset('业务输入尚未保存；现在提问仅读取此前已保存的记录。');$('note').textContent='存在未保存业务输入，回答不会读取这些输入，请先保存或明确查询原记录。';}});
 window.addEventListener('focus',expire);document.addEventListener('visibilitychange',expire);
 window.liveConflictUI={context};window.refreshLiveConflict?.();controls();
})();
