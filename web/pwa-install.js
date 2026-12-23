(()=>{
  'use strict';
  const mobile=matchMedia('(max-width: 760px), (pointer: coarse)').matches;
  if(!mobile)return;
  const standalone=()=>matchMedia('(display-mode: standalone)').matches||navigator.standalone===true;
  if(standalone())return;
  const storageKey='max.pwa.dismissed';
  let event=null, installed=false, dialog, manual, installBtn, menu;
  const ios=/iPad|iPhone|iPod/i.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
  const dismissed=()=>{try{return Date.now()-Number(localStorage.getItem(storageKey)||0)<7*24*3600*1000;}catch(_){return false}};
  function storeDismiss(){try{localStorage.setItem(storageKey,String(Date.now()));}catch(_){}}
  function liveActive(){return !!document.querySelector('#micButton.recording,#liveToggle[data-state="on"],#liveToggle[data-state="connecting"]');}
  function close(){if(dialog?.open)dialog.close();}
  function hideInstalled(){installed=true;close();if(menu)menu.hidden=true;}
  function show(manualOpen=false){
    if(installed||standalone()||!dialog||dialog.open||liveActive()||(!manualOpen&&dismissed()))return;
    if(document.querySelector('dialog[open]'))return;
    manual.hidden=true;
    installBtn.textContent='Install Max';
    dialog.showModal();
  }
  window.addEventListener('beforeinstallprompt',e=>{
    e.preventDefault();event=e;
    setTimeout(()=>show(),700);
  });
  window.addEventListener('appinstalled',()=>{event=null;hideInstalled();});
  function setup(){
    if(standalone()||installed)return;
    dialog=document.createElement('dialog');dialog.className='max-install-dialog';dialog.setAttribute('aria-labelledby','maxInstallTitle');
    dialog.innerHTML=`<div class="max-install-header"><img src="/max-app-192.png" alt=""><div><h2 id="maxInstallTitle">Install Max OS</h2><p>Put Max on your home screen.</p></div></div><p class="max-install-note">Open your workspace and live voice like a native app. No app store needed.</p><p class="max-install-manual" hidden></p><div class="max-install-actions"><button type="button" data-pwa-dismiss>Not now</button><button type="button" data-pwa-install>Install Max</button></div>`;
    document.body.append(dialog);
    manual=dialog.querySelector('.max-install-manual');
    installBtn=dialog.querySelector('[data-pwa-install]');
    dialog.querySelector('[data-pwa-dismiss]').onclick=()=>{storeDismiss();close()};
    dialog.addEventListener('cancel',()=>storeDismiss());
    installBtn.onclick=async()=>{
      if(event){
        const deferred=event;event=null;
        try{await deferred.prompt();const choice=await deferred.userChoice;if(choice.outcome==='accepted'){close();}else{storeDismiss();close()}}catch(_){manual.hidden=false;manual.textContent='Use your browser menu, then Add to home screen or Install app.';installBtn.textContent='Got it';}
      }else if(!manual.hidden){storeDismiss();close()}
      else{
        manual.hidden=false;
        manual.textContent=ios?'In Safari, tap Share, then Add to Home Screen.':'Tap your browser’s ⋮ menu, then Install app or Add to home screen.';
        installBtn.textContent='Got it';
      }
    };
    const footer=document.querySelector('.sidebar-save-footer');
    if(footer){menu=document.createElement('button');menu.type='button';menu.className='max-install-menu';menu.textContent='Install Max OS';menu.onclick=()=>show(true);footer.prepend(menu);}
    // Show a useful manual path even where the browser does not expose a native event.
    setTimeout(()=>show(),2200);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup,{once:true});else setup();
  if('serviceWorker' in navigator && location.protocol==='https:')navigator.serviceWorker.register('/max-install-sw.js',{scope:'/'}).catch(()=>{});
})();
