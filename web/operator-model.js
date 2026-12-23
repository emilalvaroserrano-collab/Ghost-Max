/* Independent OpenCode operator model. Deliberately never emits ghost:live-model. */
(()=>{
  'use strict';
  const all=()=>[...document.querySelectorAll('[data-gx-operator-model]')];
  let selected=null, models=[], loading=false;
  const key=ref=>JSON.stringify([ref?.providerID,ref?.id||ref?.modelID,ref?.variant||'']);
  async function request(url,opts){const r=await fetch(url,opts);const d=await r.json();if(!r.ok||!d.ok)throw Error(d.error||'Operator model unavailable');return d;}
  function render(){for(const sel of all()){const opts=[];if(!selected){const o=document.createElement('option');o.textContent='Choose operator model';o.value='';o.disabled=true;o.selected=true;opts.push(o);}for(const m of models){const ref={providerID:m.providerID,id:m.modelID||m.id};const variants=[null,...(m.variants||[])];for(const v of variants){const value=v?{...ref,variant:v}:ref;const o=document.createElement('option');o.value=key(value);o.textContent=`${m.provider||m.providerID} · ${m.name||ref.id}${v?' · '+v:''}${m.vision?' · Vision':' · OCR'}${m.tools?'':' · No tools'}`;o.disabled=!m.tools;o.selected=key(value)===key(selected);opts.push(o);}}sel.replaceChildren(...opts);sel.title='OpenCode worker model — independent of Gemini Live voice';sel.disabled=!models.some(m=>m.tools);}}
  async function load(){if(loading)return;loading=true;try{const d=await request('/api/operator/models');models=d.data||[];selected=d.selected||null;render();document.dispatchEvent(new CustomEvent('ghost:operator-model',{detail:{model:selected}}));}catch(e){for(const s of all()){s.disabled=true;s.title=e.message;}}finally{loading=false;}}
  async function set(ref){const d=await request('/api/operator/model',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:ref})});selected=d.model;render();document.dispatchEvent(new CustomEvent('ghost:operator-model',{detail:{model:selected}}));return selected;}
  document.addEventListener('change',async e=>{const sel=e.target.closest('[data-gx-operator-model]');if(!sel)return;const [providerID,id,variant]=JSON.parse(sel.value);sel.disabled=true;try{await set({providerID,id,...(variant?{variant}:{})});}catch(e){alert(e.message);render();}finally{sel.disabled=false;}});
  window.MaxOperatorModel={load,set,current:()=>selected,models:()=>models};load();
})();
