'use strict';
(() => {
 const host=document.querySelector('.case-context'),panel=document.createElement('section');
 panel.id='live-rescue-panel';panel.className='live-rescue';panel.hidden=true;
 panel.innerHTML='<h3>询问当前事件</h3><p>同事件已保存资料 · 脚本模拟，未调用真实模型</p><p id="live-saved-note">仅查询已保存记录；未保存的表单内容不会进入回答。</p><p id="live-urgent" class="live-rescue-alert" role="alert" hidden></p><form id="live-form" novalidate><label for="live-question">想了解什么？</label><textarea id="live-question" rows="3" maxlength="1000" placeholder="例如：队伍到了吗？动物移交到哪里？" aria-describedby="live-saved-note"></textarea><div class="live-rescue-actions"><button id="live-send" class="button primary" type="submit">查询已保存资料</button><button id="live-clear" class="button" type="button">清空</button></div></form><p id="live-status" data-live-state role="status" aria-live="polite"></p><div id="live-result"></div><section id="live-source" class="live-rescue-source" hidden><h3>本机原记录</h3><p>原文仅供本机核对，引用材料不代表外部验真。</p><div id="live-source-content"></div></section>';
 host.append(panel);const $=id=>document.getElementById('live-'+id);
 let eventId=null,key='',epoch=0,controller=null,busy=false,saved=null,sessionId=null;
 function text(tag,value,cls){const e=document.createElement(tag);e.textContent=value;if(cls)e.className=cls;return e;}
 function controls(){$('send').disabled=busy||!eventId||!$('question').value.trim();$('send').textContent=busy?'正在读取…':'查询已保存资料';$('question').disabled=busy;}
 function reset(message=''){epoch++;controller?.abort();controller=null;busy=false;saved=null;$('result').replaceChildren();$('source-content').replaceChildren();$('source').hidden=true;$('status').textContent=message;controls();}
 function context(data){const next=data?JSON.stringify(data):'';if(next===key)return;const previous=eventId;key=next;eventId=data?.public_id||null;panel.hidden=!eventId;reset(eventId?'已选 '+eventId+'，请查询最新保存资料。':'');if(previous!==eventId){$('question').value='';$('urgent').hidden=true;}controls();$('saved-note').textContent='仅查询已保存记录；未保存的表单内容不会进入回答。';}
 async function read(url,options,token){const active=new AbortController();controller=active;const timer=setTimeout(()=>active.abort(),30000);try{const r=await fetch(url,{...options,cache:'no-store',signal:active.signal}),b=await r.json();if(token!==epoch)return null;if(!r.ok)throw Error(b.error?.message||'读取失败，请重试。');return b;}finally{clearTimeout(timer);if(controller===active)controller=null;}}
 function validate(data,id){if(data.object_id!==id||data.domain!=='rescue'||data.mode!=='scripted_mock'||data.model_connected!==false||data.external_allowed!==false||data.environment!=='editable_synthetic_session'||typeof data.session_id!=='string'||(sessionId&&sessionId!==data.session_id))throw Error('回答归属校验失败，请重新打开本练习。');sessionId=data.session_id;}
 async function source(ref,answer){
  if(busy||saved!==answer)return;const id=eventId,token=++epoch;busy=true;controls();$('source-content').replaceChildren();$('source').hidden=false;$('status').textContent='正在读取本次回答的原记录…';
  try{const b=await read('/api/live-rescue/source?'+new URLSearchParams({event_id:id,request_id:answer.request_id,record_id:ref.record_id}),{},token);if(!b||id!==eventId||saved!==answer)return;const s=b.data;
   if(s.session_id!==answer.session_id||s.request_id!==answer.request_id||s.object_id!==id||s.basis!==answer.basis||s.record.record_id!==ref.record_id||s.record.record_version!==ref.record_version||!s.read_only||s.model_connected!==false)throw Error('原记录与本次回答不一致，请重新提问。');
   $('source-content').append(text('p',id+' · '+s.stage_title+' · '+s.record.record_id+' · 版本 '+s.record.record_version));const dl=document.createElement('dl');for(const row of s.rows)dl.append(text('dt',row.label),text('dd',row.value));$('source-content').append(dl);$('status').textContent='已读取原记录 · '+answer.request_id;
  }catch(error){if(token===epoch){$('result').replaceChildren();saved=null;$('source-content').replaceChildren();$('source').hidden=true;$('status').textContent=error.name==='AbortError'?'读取超时，请重新查询资料。':error.message;}}
  finally{if(token===epoch){busy=false;controls();}}
 }
 function show(data){
  const refs=new Map();for(const tool of data.tool_results){if(tool.request_id!==data.request_id||tool.object_id!==eventId||tool.basis!==data.basis||tool.session_id!==sessionId||tool.domain!=='rescue')throw Error('工具资料归属不符。');for(const ref of tool.citations){if(ref.request_id!==data.request_id||ref.object_id!==eventId||ref.domain!=='rescue'||ref.tool_result_id!==tool.tool_result_id)throw Error('引用归属不符。');refs.set([ref.request_id,ref.domain,ref.object_id,ref.tool_result_id,ref.citation_id].join('/'),ref);}}
  const nodes=[text('p',data.answer,'live-rescue-answer'),text('p','读取时点：'+data.generated_at+' · '+data.request_id),text('p',data.boundary)];
  const used=new Map();for(const claim of data.claim_citations)for(const id of claim.citations){const ref=refs.get(id);if(!ref)throw Error('回答缺少对应引用。');used.set(ref.record_id,ref);}
  const kinds={event:'原始报告',fact_review:'核实记录',task:'任务记录',task_action:'进度回报',handover:'交接记录',closure:'结案记录'};
  for(const ref of used.values()){const button=text('button','查看依据 · '+(kinds[ref.record_kind]||'业务记录')+' · 记录'+ref.record_id.split(':')[1],'button live-rescue-ref');button.type='button';button.addEventListener('click',()=>source(ref,data));nodes.push(button);}
  $('result').replaceChildren(...nodes);saved=data;
 }
 $('question').addEventListener('input',()=>{controls();const urgent=['正在追人','有人受伤','人员受伤','紧急危险'].some(w=>$('question').value.includes(w));$('urgent').hidden=!urgent;$('urgent').textContent='优先确保人员安全，按当地预案联系应急或专业人员；系统未代为呼叫。';});
 $('clear').addEventListener('click',()=>{reset('已清空本次问答。');$('question').value='';$('urgent').hidden=true;controls();});
 $('form').addEventListener('submit',async e=>{e.preventDefault();const message=$('question').value.trim();if(busy||!eventId)return;if(!message||Array.from(message).length>1000){$('status').textContent='请输入一至一千字的问题。';return;}reset();const token=epoch,id=eventId;busy=true;controls();$('status').textContent='正在读取 '+id+' 的已保存资料…';
  try{const b=await read('/api/live-rescue/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({event_id:id,message})},token);if(!b||id!==eventId)return;validate(b.data,id);if(b.request_id!==b.data.request_id)throw Error('请求标识不匹配。');show(b.data);$('status').textContent=b.data.status==='advisory'?'已读取当前已保存资料。':'本次需要人工处理，未执行任何业务操作。';}
  catch(error){if(token===epoch){$('result').replaceChildren();saved=null;$('status').textContent=error.name==='AbortError'?'读取超时，问题已保留，可重试。':error.message;}}
  finally{if(token===epoch){busy=false;controls();}}
 });
 document.querySelector('.page').addEventListener('input',e=>{if(!panel.contains(e.target)&&e.target.closest('form')){reset('业务输入尚未保存；如现在提问，仅读取此前已保存的资料。');$('saved-note').textContent='存在未保存业务输入；回答不会读取这些输入，请先保存或明确查询原记录。';}});
 window.liveRescueUI={context};
 // The initial detail request may already have completed before this deferred script.
 const match=location.hash.match(/^#events\/(E\d{6,})\//);if(match)window.stageUI?.openEvent(match[1],location.hash.split('/')[2]);
 controls();
})();
