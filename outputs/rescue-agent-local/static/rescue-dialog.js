'use strict';
const $=id=>document.getElementById(id);
let current='',epoch=0,controller=null,busy=false,saved=null;
const stages={review:'事实核实',progress:'救护进度',handover:'动物交接',closure:'协调结案'};
const kinds={event:'事件',fact_review:'核实记录',task:'任务',task_action:'任务动作',handover:'交接',closure:'结案记录'};
const recordName=r=>(kinds[r.record_kind]||'记录')+' '+r.record_id.split(':').slice(1).join(':');
function controls(){$('send').disabled=busy||!current||!$('question').value.trim();$('question').disabled=!current||busy;$('clear').disabled=busy;$('counter').textContent=Array.from($('question').value).length+' / 1000';}
function cancel(){epoch++;if(controller)controller.abort();controller=null;busy=false;controls();}
function screen(source=false){$('dialog-screen').hidden=source;$('source-screen').hidden=!source;$('nav-dialog').classList.toggle('active',!source);$('nav-source').classList.toggle('active',source);$('title').textContent=source?'阶段记录':'救护问答';}
function reset(){cancel();saved=null;$('question').value='';$('result').replaceChildren();$('source-content').replaceChildren();$('source-meta').textContent='';$('nav-source').disabled=true;$('urgent').hidden=true;screen();controls();}
async function request(url,options={}){const response=await fetch(url,options);const body=await response.json();if(!response.ok)throw Error(body.error?.message||'读取失败，请重试。');return body;}
function text(tag,value,cls){const e=document.createElement(tag);e.textContent=value;if(cls)e.className=cls;return e;}
async function source(ref){
 cancel();const token=epoch,id=current,basis=saved?.basis;screen(true);$('nav-source').disabled=false;$('source-content').replaceChildren();$('source-meta').textContent='';$('status').textContent='正在读取原记录…';
 controller=new AbortController();const active=controller,timer=setTimeout(()=>active.abort(),30000);
 try{const b=await request('/api/readonly-dialog/rescue/'+id+'/sources/'+encodeURIComponent(ref.record_id),{signal:active.signal});if(token!==epoch)return;const d=b.data;
 if(d.object_id!==id||d.basis!==basis||d.record.record_id!==ref.record_id||d.record.record_version!==ref.record_version||d.record.local_stage!==ref.local_stage||!stages[d.record.local_stage]||d.read_only!==true||d.model_connected!==false)throw Error('引用记录与当前事件或依据不一致。');
 $('title').textContent=d.stage_title;$('source-meta').textContent=id+' · '+recordName(d.record)+' · v'+d.record.record_version+' · '+d.record.recorded_at;const dl=document.createElement('dl');for(const row of d.rows){const item=document.createElement('div');item.append(text('dt',row.label),text('dd',row.value));dl.append(item);}$('source-content').append(dl);$('status').textContent='当前事件的合成原记录 · 只读';
 }catch(e){if(token===epoch)$('status').textContent=e.name==='AbortError'?'读取超时，请返回问答后重试。':e.message;}finally{clearTimeout(timer);if(token===epoch)controller=null;}
}
function show(d){
 $('result').replaceChildren();$('result').append(text('div',d.object_id+' · '+d.generated_at+' · '+d.skills.map(s=>s.id+' v'+s.version).join(' / '),'result-meta'));
 if(d.boundary)$('result').append(text('p',d.boundary,'result-boundary'));
 if(d.status!=='advisory'){$('result').append(text('p',d.answer));return;}
 const refs=new Map();for(const tool of d.tool_results){if(tool.request_id!==d.request_id||tool.object_id!==current||tool.domain!=='rescue'||tool.basis!==d.basis)throw Error('返回工具资料与当前事件不一致。');for(const r of tool.citations){if(r.request_id!==d.request_id||r.object_id!==current||r.domain!=='rescue'||r.tool_result_id!==tool.tool_result_id||!stages[r.local_stage])throw Error('引用归属校验失败。');refs.set([r.request_id,r.domain,r.object_id,r.tool_result_id,r.citation_id].join('/'),r);}}
 for(const claim of d.claim_citations){const section=text('div','','claim');section.append(text('p',claim.text));const links=text('div','','refs');for(const key of claim.citations){const r=refs.get(key);if(!r)throw Error('引用不属于本次回答。');const button=text('button',r.tool_result_id+'/'+r.citation_id+' · '+stages[r.local_stage]+' · '+recordName(r),'ref');button.type='button';button.addEventListener('click',()=>source(r));links.append(button);}if(claim.citations.length>3){const details=document.createElement('details');details.append(text('summary','查看 '+claim.citations.length+' 条依据'),links);section.append(details);}else section.append(links);$('result').append(section);}
}
$('question').addEventListener('input',()=>{controls();$('urgent').hidden=!['正在追人','有人受伤','人员受伤','正在威胁','紧急危险'].some(w=>$('question').value.includes(w));$('urgent').textContent='优先确保人员安全，并联系当地应急或专业处置人员；系统未代为呼叫。';});
$('picker').addEventListener('change',()=>{current=$('picker').value;reset();$('status').textContent=current?'已选事件，尚未提问。':'请先选择事件。';});
$('clear').addEventListener('click',()=>{reset();$('status').textContent=current?'已清空。':'请先选择事件。';});
function back(){if($('picker').disabled)return;cancel();screen();$('status').textContent=saved?'已返回本事件的问答结果。':'尚未提问。';}
$('back').addEventListener('click',back);$('nav-dialog').addEventListener('click',back);$('nav-source').addEventListener('click',()=>screen(true));
$('question-form').addEventListener('submit',async e=>{
 e.preventDefault();if(busy||!current)return;const message=$('question').value.trim();if(!message||Array.from(message).length>1000){$('status').textContent='请输入一至一千字的问题。';return;}
 cancel();const token=epoch,id=current,client='WEB_'+crypto.randomUUID().replaceAll('-','');controller=new AbortController();const active=controller,timer=setTimeout(()=>active.abort(),30000);busy=true;saved=null;$('result').replaceChildren();$('source-content').replaceChildren();$('nav-source').disabled=true;controls();$('status').textContent='正在读取资料…';
 try{const b=await request('/api/readonly-dialog/rescue/'+id+'/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message,client_request_id:client}),signal:active.signal});if(token!==epoch)return;const d=b.data;if(b.client_request_id!==client||b.request_id!==d.request_id||d.object_id!==id||d.domain!=='rescue'||d.mode!=='scripted_mock'||d.model_connected!==false||d.external_allowed!==false)throw Error('返回资料与当前事件或请求不一致。');show(d);saved=d;$('status').textContent=d.status==='advisory'?'已读取该时点资料，后续变化需重新提问。':'需人工处理 · '+(d.error_code||'未知原因');
 }catch(error){if(token===epoch){$('result').replaceChildren();$('status').textContent=error.name==='AbortError'?'读取超时，请重新发送。':error.message;}}finally{clearTimeout(timer);if(token===epoch){busy=false;controller=null;controls();}}
});
async function load(){current='';reset();const token=epoch;busy=true;controls();$('picker').replaceChildren(text('option','选择事件'));$('picker').firstChild.value='';$('picker').disabled=true;$('reload').disabled=true;$('status').textContent='正在读取事件…';controller=new AbortController();const active=controller,timer=setTimeout(()=>active.abort(),30000);
 try{const b=await request('/api/readonly-dialog/events',{signal:active.signal});if(token!==epoch)return;for(const row of b.data){const option=text('option',row.event_id+' · '+row.label);option.value=row.event_id;$('picker').append(option);}$('status').textContent='请先选择事件。';}catch(e){if(token===epoch)$('status').textContent=e.name==='AbortError'?'列表读取超时，请刷新重试。':e.message;}finally{clearTimeout(timer);if(token===epoch){controller=null;busy=false;$('picker').disabled=false;$('reload').disabled=false;controls();}}}
$('reload').addEventListener('click',load);load();controls();
