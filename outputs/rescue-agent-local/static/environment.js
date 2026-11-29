'use strict';
(() => {
  fetch('/api/v1/health',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json();}).then(data=>{
    if(!data.synthetic_readonly)return;
    document.querySelector('.mode-badge').textContent=data.remote_transport_available===true?'合成验证 · 只读 · 百炼模型已配置':'合成验证 · 只读 · 本地模拟';
    document.title='合成验证 · '+document.title;
    for(const id of ['new-case','overview-create'])document.getElementById(id).hidden=true;
    function disableForms(){for(const node of document.querySelectorAll('.stage-view form input,.stage-view form textarea,.stage-view form select,.stage-view form button'))if(!node.disabled)node.disabled=true;}
    disableForms();new MutationObserver(disableForms).observe(document.querySelector('.page'),{subtree:true,childList:true,attributes:true,attributeFilter:['disabled']});
    document.addEventListener('submit',event=>{event.preventDefault();event.stopImmediatePropagation();},true);
  }).catch(()=>{});
})();
