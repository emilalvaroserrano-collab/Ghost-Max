/* Report speech comes only from Max's scoped OpenCode milestone feed, not Gemini. */
(() => {
  "use strict";
  let ctx, current, request, queue=[], seen=new Set(), baseline=false, draining=false;
  const muted=()=>window.MaxLiveState?.speakerOn===false || localStorage.getItem("ghost.liveSpeaker")==="0";
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const key="max.operator.spoken.v1";
  function remembered(){try{return JSON.parse(localStorage.getItem(key)||"[]")}catch(_){return []}}
  function remember(id){try{localStorage.setItem(key,JSON.stringify([...remembered().filter(x=>x!==id),id].slice(-100)))}catch(_){}}
  function stop(){
    queue=[];request?.abort();request=null;
    if(current){try{current.stop()}catch(_){} current=null;}
  }
  function unlock(){
    if(!ctx)try{ctx=new (window.AudioContext||window.webkitAudioContext)()}catch(_){return}
    if(ctx.state!=="running")ctx.resume().catch(()=>{});
    drain();
  }
  document.addEventListener("pointerdown",unlock,{passive:true});
  document.addEventListener("keydown",unlock,{passive:true});
  window.addEventListener("max:live-state",()=>{if(muted())stop();else drain()});
  async function play(row){
    if(muted()||remembered().includes(row.id))return;
    const work=async()=>{
      if(muted()||remembered().includes(row.id))return;
      // Serialize reports across tabs in this browser profile.
      const controller=new AbortController();request=controller;
      try{
        const r=await fetch("/api/operator/report-audio",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:row.id}),signal:controller.signal,cache:"no-store"});
        if(!r.ok)throw Error("Ergo report audio unavailable");
        const buffer=await ctx.decodeAudioData(await r.arrayBuffer());
        // Keep spoken progress separate from Gemini's current utterance.
        for(let i=0;i<80&&window.MaxLiveAudioBusy?.()&&!muted();i++)await sleep(150);
        if(muted()||controller.signal.aborted)return;
        if(window.MaxLiveAudioBusy?.())return;
        const source=ctx.createBufferSource();source.buffer=buffer;source.connect(ctx.destination);current=source;
        await new Promise(resolve=>{source.onended=resolve;source.start();remember(row.id)});
        if(current===source)current=null;
      }catch(e){if(e.name!=="AbortError")window.dispatchEvent(new CustomEvent("max:operator-voice-error",{detail:{message:"Ergo voice unavailable; task status remains in chat."}}))}
      finally{if(request===controller)request=null}
    };
    if(navigator.locks)await navigator.locks.request("max-operator-speech",{ifAvailable:true},lock=>lock?work():undefined);
    else await work();
  }
  async function drain(){
    if(draining||!ctx||ctx.state!=="running"||muted())return;
    draining=true;
    try{while(queue.length&&!muted()){const row=queue.shift();if(Date.now()-row.at*1000<120000)await play(row)}}
    finally{draining=false}
  }
  async function poll(){
    try{
      const res=await fetch("/api/operator/report-feed",{cache:"no-store"});
      if(!res.ok)return;
      const data=await res.json();
      for(const row of data.reports||[]){
        if(!row.id||seen.has(row.id))continue;
        seen.add(row.id);
        if(baseline&&!muted()&&!remembered().includes(row.id))queue.push(row);
      }
      baseline=true;
      if(seen.size>300)seen=new Set([...seen].slice(-200));
      if(queue.length>6)queue=queue.slice(-6);
      drain();
    }catch(_){}
    finally{setTimeout(poll,1800)}
  }
  poll();
})();
