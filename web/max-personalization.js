(() => {
  'use strict';
  const KEY = 'max.personalization.v1';
  const defaults = Object.freeze({theme:'amber', accent:'', text:'', uiFont:'system', codeFont:'system', pet:'off'});
  const themes = ['amber', 'midnight', 'graphite', 'light'];
  const uiFonts = {
    system:'-apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", system-ui, sans-serif',
    humanist:'Avenir Next, Avenir, system-ui, sans-serif',
    serif:'Georgia, "Times New Roman", serif',
  };
  const codeFonts = {
    system:'"SF Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, monospace',
    menlo:'Menlo, Monaco, monospace',
    courier:'"Courier New", monospace'
  };
  const hex = x => typeof x === 'string' && /^#[0-9a-f]{6}$/i.test(x);
  function validate(v) {
    const x = v && typeof v==='object' ? v : {};
    return {
      theme: themes.includes(x.theme) ? x.theme : defaults.theme,
      accent:hex(x.accent)?x.accent:'',
      text:hex(x.text)?x.text:'',
      uiFont:Object.prototype.hasOwnProperty.call(uiFonts,x.uiFont)?x.uiFont:defaults.uiFont,
      codeFont:Object.prototype.hasOwnProperty.call(codeFonts,x.codeFont)?x.codeFont:defaults.codeFont,
      pet:['off','fox','cat'].includes(x.pet)?x.pet:'off'
    };
  }
  function load() { try {return validate(JSON.parse(localStorage.getItem(KEY)||'{}'));} catch (_) {return {...defaults};} }
  function apply(p) {
    const b=document.body;
    b.dataset.maxTheme=p.theme;
    b.dataset.maxPet=p.pet;
    b.style.setProperty('--max-ui-font',uiFonts[p.uiFont]);
    b.style.setProperty('--max-code-font',codeFonts[p.codeFont]);
    for(const [key, prop] of [['accent','--max-custom-accent'],['text','--max-custom-text']]) {
      if(p[key]) b.style.setProperty(prop,p[key]); else b.style.removeProperty(prop);
    }
    document.querySelector('meta[name=color-scheme]')?.setAttribute('content',p.theme==='light'?'light':'dark');
    const pet=document.querySelector('#maxPersonalizationPet');
    if(pet) {pet.hidden=p.pet==='off';pet.dataset.species=p.pet;}
  }
  function text(tag,value,attributes={}) {
    const n=document.createElement(tag);n.textContent=value;
    for(const [k,v] of Object.entries(attributes))n.setAttribute(k,v);
    return n;
  }
  function select(id, choices) {
    const node=document.createElement('select');node.id=id;
    for(const [value,label] of choices) {
      const o=document.createElement('option');o.value=value;o.textContent=label;node.append(o);
    }
    return node;
  }
  const svg = '<svg viewBox="0 0 56 56" aria-hidden="true" focusable="false"><g class="max-pet-body"><path class="max-pet-tail" d="M39 36q15 3 6 10q-6 3-10-4" fill="#d18a56" stroke="#754526" stroke-width="1.5"/><path d="M14 36q0-12 14-12t14 12q0 13-14 13t-14-13" fill="#e9ae7a"/><path class="max-pet-ears" d="M14 23 11 7 25 15 31 15 45 7 42 23" fill="#d18a56" stroke="#754526" stroke-width="1.5"/><path d="M11 25q0-13 17-13t17 13q0 15-17 15T11 25" fill="#e9ae7a"/><path d="M14 31q14 18 28 0q-14-10-28 0" fill="#fff2df"/><circle cx="21" cy="25" r="2" fill="#2e2019"/><circle cx="35" cy="25" r="2" fill="#2e2019"/><path d="m25 31 6 0-3 3z" fill="#38241d"/></g></svg>';
  function mount() {
    if(document.querySelector('#maxPersonalizationDialog'))return;
    let current=load(), personality='friendly', selection='friendly', customPrompt='', serverReady=false, promptReady=false;
    const dialog=document.createElement('dialog');dialog.id='maxPersonalizationDialog';dialog.className='max-personalization-dialog';dialog.setAttribute('aria-labelledby','maxPersonalizationTitle');
    const header=document.createElement('header');header.append(text('h2','Personalization',{id:'maxPersonalizationTitle'}));
    const close=text('button','×',{type:'button','aria-label':'Close personalization'});close.className='max-personalization-close';header.append(close);
    const fields=document.createElement('form');fields.className='max-personalization-form';
    function row(label,control,note='') {
      const item=document.createElement('div');item.className='max-personalization-row';
      const l=text('label',label,{for:control.id});item.append(l,control);if(note)item.append(text('small',note));fields.append(item);
      return control;
    }
    const personalitySelect=row('Personality',select('maxPersonality',[['friendly','Friendly'],['pragmatic','Pragmatic']]),'Saved on Max; takes effect in the next voice session.');
    const promptInput=document.createElement('textarea');promptInput.id='maxCustomPrompt';promptInput.rows=5;promptInput.maxLength=4000;promptInput.placeholder='Preferred language, communication style, or workflow preferences…';
    row('Custom instructions',promptInput,'Optional system prompt supplement. Cannot override permissions, safety or tool routing. Applies next voice session.');promptInput.parentElement.classList.add('max-personalization-prompt');
    const theme=row('Theme',select('maxTheme',[['amber','Amber (default)'],['midnight','Midnight'],['graphite','Graphite'],['light','Light']]));
    const c1=document.createElement('input');c1.type='color';c1.id='maxAccentColor';
    const accent=row('Accent color',c1,'Custom interactive colors; reset restores the theme accent.');
    const c2=document.createElement('input');c2.type='color';c2.id='maxTextColor';
    const textColor=row('Text color',c2,'Choose text with sufficient contrast against your theme.');
    const uiFont=row('Interface font',select('maxUIFont',[['system','System'],['humanist','Avenir'],['serif','Serif']]));
    const codeFont=row('Code font',select('maxCodeFont',[['system','System mono'],['menlo','Menlo'],['courier','Courier']]));
    const petSelect=row('Animated pet',select('maxPet',[['off','Off'],['fox','Fox'],['cat','Cat']]),'Decorative, non-interactive; respects Reduce Motion.');
    const status=text('div','',{role:'status',id:'maxPersonalizationStatus','aria-live':'polite'});status.className='max-personalization-status';
    const footer=document.createElement('footer');
    const reset=text('button','Reset appearance',{type:'button'});reset.className='max-personalization-secondary';
    const save=text('button','Save',{type:'submit'});save.className='max-personalization-save';
    footer.append(reset,save);fields.append(status,footer);dialog.append(header,fields);document.body.append(dialog);
    const pet=document.createElement('div');pet.id='maxPersonalizationPet';pet.hidden=true;pet.setAttribute('aria-hidden','true');pet.innerHTML=svg;document.body.append(pet);
    const button=text('button','Personalization',{type:'button',id:'maxPersonalizationOpen'});button.className='side-action max-personalization-open';
    const sidebar=document.querySelector('.sidebar-scroll');
    if(sidebar) sidebar.insertBefore(button,document.getElementById('mobileHistory')||null);
    else document.body.append(button);
    function themeColors(t) {return {amber:['#ffac73','#f5e8dd'],midnight:['#7cb5ff','#eaf2ff'],graphite:['#c0bbff','#f3f4f6'],light:['#9a4a18','#262221']}[t];}
    function populate(p) {
      theme.value=p.theme; accent.value=p.accent||themeColors(p.theme)[0]; textColor.value=p.text||themeColors(p.theme)[1];
      uiFont.value=p.uiFont;codeFont.value=p.codeFont;petSelect.value=p.pet; personalitySelect.value=selection;
    }
    function read() {return validate({theme:theme.value,accent:current.accent,text:current.text,uiFont:uiFont.value,codeFont:codeFont.value,pet:petSelect.value});}
    function live() {saved=false;current=read();apply(current);}
    for (const control of [uiFont,codeFont,petSelect])control.addEventListener('change',live);
    theme.addEventListener('change',()=>{ current.accent='';current.text='';current.theme=theme.value;populate(current);live();});
    accent.addEventListener('input',()=>{current.accent=accent.value;live();});
    textColor.addEventListener('input',()=>{current.text=textColor.value;live();});
    personalitySelect.addEventListener('change',()=>{saved=false;selection=personalitySelect.value;});
    reset.addEventListener('click',()=>{saved=false;current={...defaults};populate(current);apply(current);status.textContent='Appearance reset. Save to keep it.';});
    async function fetchPersonality() {
      serverReady=false;promptReady=false;personalitySelect.disabled=true;promptInput.disabled=true;
      try {
        const res=await fetch('/api/personality',{cache:'no-store'});const j=await res.json();
        if(!res.ok||!['friendly','pragmatic'].includes(j.personality))throw Error('Unavailable');
        personality=selection=j.personality;customPrompt=typeof j.custom_prompt==='string'?j.custom_prompt:'';personalitySelect.value=selection;promptInput.value=customPrompt;serverReady=true;personalitySelect.disabled=false;promptReady=typeof j.custom_prompt==='string';promptInput.disabled=!promptReady;if(!promptReady)status.textContent='Custom instructions become available after Max updates.';
      } catch (_) {status.textContent='Voice personality unavailable. Appearance settings still work.';}
    }
    function open() {
      if(dialog.open)return;
      current=load();selection=personality;populate(current);promptInput.value=customPrompt;status.textContent='';
      dialog.showModal();fetchPersonality();
    }
    let saved=false;
    close.addEventListener('click',()=>dialog.close());
    dialog.addEventListener('close',()=>{ if(!saved)apply(load());saved=false;});
    button.addEventListener('click',open);
    document.addEventListener('click', e=>{const nav=e.target.closest('#maxPersonalizationNav,[data-nav=personalization]');if(nav){e.preventDefault();e.stopPropagation();open();}},true);
    promptInput.addEventListener('input',()=>{saved=false;});
    fields.addEventListener('submit',async e=>{
      e.preventDefault();save.disabled=true;status.textContent='Saving…';
      try {
        current=read();localStorage.setItem(KEY,JSON.stringify(current));apply(current);
        if(serverReady&&(selection!==personality||(promptReady&&promptInput.value.trim()!==customPrompt))){
          const res=await fetch('/api/personality',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(promptReady?{personality:selection,custom_prompt:promptInput.value}:{personality:selection})});
          const j=await res.json();
          if(!res.ok||j.ok!==true||j.personality!==selection)throw Error(j.error||'Voice preference could not be saved.');
          if(promptReady&&(typeof j.custom_prompt!=='string'||j.custom_prompt!==promptInput.value.trim()))throw Error('Custom instructions could not be saved.');
          personality=j.personality;if(promptReady){customPrompt=j.custom_prompt;promptInput.value=customPrompt;}
        }
        status.textContent=serverReady?'Saved. Personality applies to your next voice session.':'Appearance saved on this device. Voice personality unavailable.';
        saved=true;
      } catch(err){status.textContent='Could not save all preferences: '+err.message;} finally{save.disabled=false;}
    });
    apply(current);populate(current);
    window.MaxPersonalization={open, read:()=>load(), apply: prefs=>apply(validate(prefs))};
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});else mount();
})();
