'use strict';
const $=id=>document.getElementById(id);
const SOURCE_URL='https://www.forestry.gov.cn/c/www/gkbmgz/300093.jhtml';
const labels={'ORDER47-A02':'第二条','ORDER47-A03':'第三条','ORDER47-A04':'第四条',
 'ORDER47-A06':'第六条','ORDER47-A08':'第八条','ORDER47-A09':'第九条',
 'ORDER47-A11':'第十一条','ORDER47-A16':'第十六条'};
const reasons={not_covered:'本批资料未覆盖这个问题，请人工核实。',
 article_not_covered:'该条号未纳入本批资料，请查阅完整法规并核实。',
 no_contact_data:'本批资料没有本市机构地址或电话，请向当地主管部门核实。',
 no_medical_instructions:'本批资料不提供用药、剂量或自行处置方法，请联系专业人员。',
 no_national_basis_local_news_not_norm:'本批资料没有这项全国性依据，地方报道不能作为全国规范。',
 current_validity_unverified:'本批资料尚未完成现行效力审核，无法确认今天是否有效。',
 source_filtered:'资料状态或复核期限不满足查询条件，请人工核实。',
 CORPUS_INVALID:'资料校验未通过，请人工查阅原始来源。',
 CORPUS_CHANGED:'资料刚刚发生变化，请重新查询。'};
let capability=null,epoch=0,sourceEpoch=0,pageTimer=null,resultTimer=null,currentRequest=null;
const controllers=new Map();
function text(tag,value,cls){const node=document.createElement(tag);node.textContent=value;if(cls)node.className=cls;return node;}
function validInput(){const value=$('question').value;return value.trim().length>0&&Array.from(value).length<=300;}
function controls(){$('count').textContent=Array.from($('question').value).length+' / 300';$('search').disabled=!capability||!validInput();}
function state(message,error=false){$('state').textContent=message;$('state').classList.toggle('error',error);}
function closeSource(){sourceEpoch++;controllers.get('source')?.abort();$('source').hidden=true;$('source-body').replaceChildren();$('source-state').textContent='';}
function clearResults(){currentRequest=null;clearTimeout(resultTimer);closeSource();$('hits').replaceChildren();$('support').replaceChildren();$('context').hidden=true;$('answer').hidden=true;$('result-boundary').hidden=true;$('result-count').textContent='';$('empty').hidden=false;$('empty').textContent='暂无查询结果';}
function invalidate(disconnect=false){epoch++;for(const controller of controllers.values())controller.abort();controllers.clear();clearResults();if(disconnect){capability=null;clearTimeout(pageTimer);}$('connect').disabled=false;if(!capability)$('connect').hidden=false;controls();return epoch;}
async function call(action,payload,kind,cap=capability){
 const controller=new AbortController();controllers.get(kind)?.abort();controllers.set(kind,controller);
 const timer=setTimeout(()=>controller.abort(),10000);
 try{
  const response=await fetch('/api/references/'+action,{method:'POST',headers:{'Content-Type':'application/json',...(cap?{'X-Reference-Capability':cap}:{})},body:JSON.stringify(payload),signal:controller.signal});
  const body=await response.json();
  if(!response.ok){const error=Error(body.error?.message||'查询失败，请重试。');error.code=body.error?.code;throw error;}
  return body.data;
 }catch(error){if(error.name==='AbortError')throw Error('请求超时，请重试。');if(error instanceof TypeError)throw Error('连接中断，请保留问题后重试。');throw error;}
 finally{clearTimeout(timer);if(controllers.get(kind)===controller)controllers.delete(kind);}
}
function checkCitation(citation,request){
 if(!citation||!labels[citation.article_id]||citation.citation_id!==request+':'+citation.article_id||
    citation.url!==SOURCE_URL||typeof citation.quote!=='string'||!citation.quote.length||
    citation.quote.length>6000||citation.current_validity!=='pending_authoritative_recheck')
  throw Error('引用内容校验未通过，请重新查询。');
}
async function connect(){
 const token=invalidate(true),started=performance.now();$('connect').disabled=true;state('正在连接…');
 try{
  const data=await call('open',{},'open',null);if(token!==epoch)return;
  if(typeof data?.capability!=='string'||data.page_ttl_seconds!==1800)throw Error('连接信息无效，请重试。');
  capability=data.capability;$('connect').hidden=true;state('已连接');controls();
  const captured=capability;pageTimer=setTimeout(()=>{if(capability===captured){invalidate(true);state('页面连接已过期，请重新连接。',true);}},Math.max(0,data.page_ttl_seconds*1000-(performance.now()-started)));
 }catch(error){if(token===epoch){state(error.message,true);$('connect').hidden=false;}}
 finally{if(token===epoch)$('connect').disabled=false;}
}
async function showSource(citation,request){
 const token=epoch;closeSource();const sourceToken=sourceEpoch;
 $('source').hidden=false;$('source-state').textContent='正在核对原文…';
 try{
  const data=await call('source',{request_id:request,citation_id:citation.citation_id},'source');
  if(token!==epoch||sourceToken!==sourceEpoch||request!==currentRequest)return;
  checkCitation(data,request);
  if(data.quote!==citation.quote||data.basis!==citation.basis||data.snapshot_sha256!==citation.snapshot_sha256||
     data.start!==citation.start||data.end!==citation.end)throw Error('引用依据已变化，请重新查询。');
  $('source-state').textContent='原文核对成功 · 现行效力待核';
  const link=text('a','国家林业和草原局原始网页');link.href=SOURCE_URL;link.target='_blank';link.rel='noopener noreferrer';
  $('source-body').replaceChildren(text('h3',data.title+' · '+labels[data.article_id]),
    text('p','公布：'+data.promulgated_at+' / 施行：'+data.effective_from,'metadata'),text('blockquote',data.quote),link);
  $('source-title').focus({preventScroll:true});$('source').scrollIntoView({block:'nearest'});
 }catch(error){
  if(token!==epoch||sourceToken!==sourceEpoch)return;
  invalidate(error.code==='REFERENCE_PAGE_EXPIRED'||error.code==='LIVE_SESSION_CLOSED');state(error.message,true);
 }
}
function excerpt(citation,request){
 const article=text('article','','excerpt');article.dataset.article=citation.article_id;
 const button=text('button','核对引用');button.type='button';button.addEventListener('click',()=>showSource(citation,request));
 article.append(text('h3',labels[citation.article_id]),text('blockquote',citation.quote),button);return article;
}
$('question').addEventListener('input',()=>{if(!capability&&controllers.has('open')){controls();return;}invalidate();state(capability?'输入已更新，请查询。':'请重新连接。');});
$('query-form').addEventListener('submit',async event=>{
 event.preventDefault();if(!capability||!validInput())return;
 const question=$('question').value,token=invalidate(),started=performance.now();$('search').disabled=true;state('正在查询…');
 try{
  const data=await call('query',{message:question},'query');if(token!==epoch)return;
  if(!data||!['dated_excerpt','no_basis','unavailable','invalid_query'].includes(data.status)||
     !/^ref-[a-f0-9]{32}$/.test(data.request_id)||!Array.isArray(data.hits)||data.hits.length>3||
     !Array.isArray(data.context)||data.context.length>2||typeof data.boundary!=='string')throw Error('查询结果校验未通过，请重试。');
  for(const citation of [...data.hits,...data.context])checkCitation(citation,data.request_id);
  if(data.status==='dated_excerpt'&&data.hits.length){
   if(!Number.isFinite(data.reference_ttl_seconds)||data.reference_ttl_seconds<=0||data.reference_ttl_seconds>600)throw Error('引用期限无效，请重试。');
   const remaining=data.reference_ttl_seconds*1000-(performance.now()-started);
   if(remaining<=0)throw Error('本次引用已过期，请重新查询。');
   currentRequest=data.request_id;$('empty').hidden=true;$('answer').hidden=false;$('answer').textContent=data.answer;
   $('result-boundary').hidden=false;$('result-boundary').textContent=data.boundary;$('result-count').textContent=data.hits.length+' 条';
   $('hits').replaceChildren(...data.hits.map(c=>excerpt(c,data.request_id)));
   $('support').replaceChildren(...data.context.map(c=>excerpt(c,data.request_id)));$('context').hidden=false;
   state('查询完成 · 现行效力待核');
   resultTimer=setTimeout(()=>{if(token===epoch){invalidate();state('本次引用已过期，请重新查询。',true);}},remaining);
  }else{$('empty').textContent=reasons[data.reason]||data.answer;state(data.status==='no_basis'?'未找到适用依据':'本次查询未完成',data.status!=='no_basis');}
 }catch(error){if(token===epoch){invalidate(error.code==='REFERENCE_PAGE_EXPIRED'||error.code==='LIVE_SESSION_CLOSED');state(error.message,true);}}
 finally{if(token===epoch)controls();}
});
$('connect').addEventListener('click',connect);$('close-source').addEventListener('click',closeSource);
document.addEventListener('visibilitychange',()=>{if(document.hidden){invalidate();state('查询已暂停，请重新查询。');}});
window.addEventListener('pagehide',()=>{
 const cap=capability;invalidate(true);
 if(cap)fetch('/api/references/release',{method:'POST',headers:{'Content-Type':'application/json','X-Reference-Capability':cap},body:'{}',keepalive:true}).catch(()=>{});
});
window.addEventListener('pageshow',event=>{if(event.persisted)connect();});
controls();connect();
