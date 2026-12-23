(() => {
  'use strict';
  const select=document.querySelector('#maxVoiceSelect');
  if(!select) return;
  let selected='', voices=[], pending=false;
  const status=document.querySelector('#maxVoiceStatus');
  function notify(message,error=false){
    status.textContent=message;
    const node=document.createElement('div');
    node.className='toast '+(error?'error':'success');
    node.textContent=message;
    Object.assign(node.style,{position:'fixed',top:'max(12px,env(safe-area-inset-top))',left:'50%',transform:'translateX(-50%)',zIndex:'2000',maxWidth:'calc(100vw - 28px)',pointerEvents:'none'});
    document.body.append(node);setTimeout(()=>node.remove(),4000);
  }
  async function load(){
    try {
      const r=await fetch('/api/live/voices',{cache:'no-store'}), d=await r.json();
      if(!r.ok||!d.ok||!Array.isArray(d.voices))throw Error(d.error||'Voices unavailable');
      voices=d.voices;selected=d.selected;
      select.replaceChildren(...voices.map(v=>new Option(v,v,v===selected,v===selected)));
      select.disabled=false;
    } catch(e){select.disabled=true;select.title=e.message;status.textContent=e.message;}
  }
  select.addEventListener('change',async()=>{
    if(pending)return;
    const voice=select.value;if(!voices.includes(voice)||voice===selected)return;
    pending=true;select.disabled=true;
    try{
      const r=await fetch('/api/live/voice',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({voice})}),d=await r.json();
      if(!r.ok||!d.ok||!voices.includes(d.voice))throw Error(d.error||'Could not save voice');
      selected=d.voice;select.value=selected;notify(selected+' voice saved · applies to the next voice session.');
    }catch(e){select.value=selected;notify(e.message,true);}
    finally{pending=false;select.disabled=false;}
  });
  load();
})();
