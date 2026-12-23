(()=>{"use strict";
const project=()=>window.MaxProjects?.current?.(),local=["localhost","127.0.0.1","[::1]"].includes(location.hostname);
const sidebar=document.getElementById("sidebar"),scroll=sidebar?.querySelector(".sidebar-scroll");
if(!scroll)return;
const open=document.createElement("button");open.id="maxArtifactsOpen";open.type="button";open.className="side-action max-artifacts-open";
open.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M6 3h8l4 4v14H6zM14 3v5h4M9 13h6M9 17h6"/></svg>Artifacts &amp; editor';
scroll.append(open);
const dlg=document.createElement("dialog");dlg.id="maxArtifactsDialog";dlg.className="max-artifacts-dialog";dlg.setAttribute("aria-labelledby","maxArtifactsTitle");
dlg.innerHTML='<header class="ma-head"><div><strong id="maxArtifactsTitle">Artifacts &amp; editor</strong><small id="maProject"></small></div><button id="maClose" type="button" aria-label="Close editor">×</button></header><div class="ma-body"><div class="ma-toolbar"><select id="maFiles" aria-label="Project text file"><option value="">Choose a project file…</option></select><button id="maRefresh" type="button">Refresh files</button></div><div class="ma-toolbar"><button id="maPreview" type="button">Preview</button><button id="maDiff" type="button">View diff</button><button id="maSave" class="ma-primary" type="button">Save file</button><button id="maSnapshot" type="button">Save artifact</button></div><div id="maPath" class="ma-info">Choose a file to start editing.</div><textarea id="maText" spellcheck="false" aria-label="Text and code editor" disabled></textarea><div class="ma-toolbar"><button id="maAnnotate" type="button">Annotate selection</button><button id="maReplace" type="button">Revise selection</button><span id="maDirty" role="status"></span></div><div id="maRevisionBox" class="ma-note" hidden><strong>Revise selected text</strong><textarea id="maReplacement" aria-label="Replacement text" rows="3"></textarea><div class="ma-toolbar"><button id="maReplaceApply" class="ma-primary" type="button">Apply to draft</button><button id="maReplaceCancel" type="button">Cancel</button></div></div><div id="maAnnotationBox" class="ma-note" hidden><strong>Add annotation to saved selection</strong><textarea id="maAnnotationInput" aria-label="Annotation text" rows="3"></textarea><div class="ma-toolbar"><button id="maAnnotationSave" class="ma-primary" type="button">Add annotation</button><button id="maAnnotationCancel" type="button">Cancel</button></div></div><div id="maOutput" class="ma-output" hidden></div><h4>Annotations</h4><div id="maAnnotations" class="ma-records"></div><h4>Private artifacts</h4><div class="ma-toolbar"><input id="maArtifactName" placeholder="New artifact name, e.g. notes.md" aria-label="Artifact filename"><button id="maNewArtifact" type="button">New text artifact</button><button id="maArtifactRefresh" type="button">Refresh</button></div><div id="maNewBox" class="ma-note" hidden><textarea id="maNewText" rows="4" aria-label="New artifact content"></textarea><div class="ma-toolbar"><button id="maNewSave" class="ma-primary" type="button">Create</button><button id="maNewCancel" type="button">Cancel</button></div></div><div id="maArtifactRows" class="ma-records"></div><div id="maMessage" role="status" aria-live="polite"></div></div>';
document.body.append(dlg);
const $=id=>document.getElementById(id),select=$("maFiles"),text=$("maText"),output=$("maOutput");
let pid=null,selected=null,revision=null,original="",annotations=[],busy=false,anchor=null;
const info=t=>$("maMessage").textContent=t;
const dirty=()=>!!selected&&text.value!==original;
function editControls(){
 const valid=local&&!!selected&&!busy;
 for(const id of ["maPreview","maDiff","maSave","maSnapshot","maAnnotate","maReplace"])$(id).disabled=!valid;
 $("maSave").disabled=!valid||!dirty();
 $("maDirty").textContent=dirty()?"Unsaved draft":"";
 text.disabled=!valid;
}
async function api(path,body,params={}){
 if(!local)throw Error("Open Max on the Mac to access project files.");
 if(!pid||project()?.id!==pid)throw Error("Project changed. Reopen Artifacts & editor.");
 const query=new URLSearchParams({project_id:pid,...params});
 const options=body===undefined?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({project_id:pid,...body})};
 const r=await fetch(path+(body===undefined?"?"+query:""),options);let d;try{d=await r.json()}catch{throw Error("Editor backend unavailable.")}
 if(!r.ok||d.ok===false)throw Error(d.error||"Editor request failed.");
 return d.data||d;
}
function el(tag,cls,value){const n=document.createElement(tag);if(cls)n.className=cls;if(value!==undefined)n.textContent=value;return n}
function smallButton(label,fn){const b=el("button","",label);b.type="button";b.onclick=()=>act(fn);return b}
async function act(fn){if(busy)return;busy=true;editControls();try{await fn()}catch(e){info(e.message)}finally{busy=false;editControls()}}
function reset(){selected=revision=null;original="";annotations=[];anchor=null;text.value="";$("maPath").textContent="Choose a file to start editing.";output.hidden=true;$("maRevisionBox").hidden=$("maAnnotationBox").hidden=true;renderAnnotations();editControls()}
async function files(){
 const d=await api("/api/artifacts/editor/files");const previous=selected;
 select.replaceChildren(new Option("Choose a project file…",""),...(d.files||[]).map(f=>new Option(f.path,f.path)));
 if(previous&&[...select.options].some(x=>x.value===previous))select.value=previous;
 if(d.truncated)info("Large project: showing a bounded file list. Only supported visible text files are listed.");
}
function showFile(d){selected=d.path;revision=d.revision;original=d.text;text.value=original;annotations=d.annotations||[];$("maPath").textContent=selected;output.hidden=true;$("maRevisionBox").hidden=$("maAnnotationBox").hidden=true;renderAnnotations();editControls()}
function checkDiscard(){return !dirty()||confirm("Discard the unsaved draft?")}
select.addEventListener("change",()=>{
 const path=select.value;if(!checkDiscard()){select.value=selected||"";return;}
 act(async()=>{if(!path){reset();return}showFile(await api("/api/artifacts/editor/file",undefined,{path}));info("File opened. Edits remain in your draft until Save file.")})
});
text.addEventListener("input",editControls);
function previewMarkdown(value){
 output.replaceChildren();
 let code=null;
 for(const line of value.split("\n")){
  if(line.startsWith("\x60\x60\x60")){if(code){code=null}else{const pre=el("pre","ma-code");code=el("code");pre.append(code);output.append(pre)}continue}
  if(code){code.append(document.createTextNode(line+"\n"));continue}
  const h=line.match(/^(#{1,6})\s+(.*)$/),li=line.match(/^\s*[-*+]\s+(.*)$/),quote=line.match(/^>\s?(.*)$/);
  if(h){output.append(el("h"+h[1].length,"",h[2]));continue}
  if(li){output.append(el("div","ma-bullet","• "+li[1]));continue}
  if(quote){output.append(el("blockquote","",quote[1]));continue}
  output.append(el("p","",line||" "));
 }
}
function preview(value,path){output.hidden=false;output.replaceChildren();output.append(el("strong","","Preview · "+path));const section=el("div","ma-preview");
 if(/\.(md|markdown)$/i.test(path)){previewMarkdown(value);output.prepend(el("strong","","Markdown preview · "+path))}else output.append(el("pre","ma-code",value));
 output.scrollIntoView({block:"nearest"});
}
$("maPreview").onclick=()=>preview(text.value,selected);
$("maDiff").onclick=()=>act(async()=>{const d=await api("/api/artifacts/editor/diff",{path:selected,revision,text:text.value});output.replaceChildren(el("strong","","Unified diff"),el("pre","ma-code",d.diff||"No changes."));output.hidden=false;output.scrollIntoView({block:"nearest"});if(d.truncated)info("Diff was truncated for display.")});
$("maSave").onclick=()=>{if(!dirty()||!confirm("Save changes to "+selected+" in "+project().name+"?"))return;act(async()=>{showFile(await api("/api/artifacts/editor/save",{path:selected,revision,text:text.value}));info("File saved. The revision was checked before writing.")})};
function selection(){
 const s=text.selectionStart,e=text.selectionEnd;if(e<=s)throw Error("Select the text in the editor first.");
 return {start:s,end:e,quote:text.value.slice(s,e),draft:text.value};
}
$("maReplace").onclick=()=>{try{anchor=selection();$("maReplacement").value=anchor.quote;$("maRevisionBox").hidden=false;$("maAnnotationBox").hidden=true;$("maReplacement").focus()}catch(e){info(e.message)}};
$("maReplaceApply").onclick=()=>{if(!anchor||text.value!==anchor.draft){info("Selection changed; select text again.");return}const repl=$("maReplacement").value;text.value=text.value.slice(0,anchor.start)+repl+text.value.slice(anchor.end);text.focus();text.setSelectionRange(anchor.start,anchor.start+repl.length);$("maRevisionBox").hidden=true;anchor=null;editControls();info("Replacement applied to draft; review the diff before saving.")};
$("maReplaceCancel").onclick=()=>{$("maRevisionBox").hidden=true;anchor=null};
$("maAnnotate").onclick=()=>{try{if(dirty())throw Error("Save or discard the draft before anchoring annotations to the file.");anchor=selection();$("maAnnotationInput").value="";$("maAnnotationBox").hidden=false;$("maRevisionBox").hidden=true;$("maAnnotationInput").focus()}catch(e){info(e.message)}};
$("maAnnotationSave").onclick=()=>act(async()=>{if(!anchor||text.value!==anchor.draft||dirty())throw Error("Saved selection changed. Select text again.");const a=await api("/api/artifacts/editor/annotate",{path:selected,revision,start:Array.from(original.slice(0,anchor.start)).length,end:Array.from(original.slice(0,anchor.end)).length,quote:anchor.quote,note:$("maAnnotationInput").value});annotations.push(a);$("maAnnotationBox").hidden=true;anchor=null;renderAnnotations();info("Annotation saved.")});
$("maAnnotationCancel").onclick=()=>{$("maAnnotationBox").hidden=true;anchor=null};
function renderAnnotations(){
 const container=$("maAnnotations");container.replaceChildren();if(!annotations.length){container.append(el("small","ma-info","No annotations on this file."));return}
 for(const a of annotations){const row=el("div","ma-record"),data=el("div");data.append(el("strong","",a.stale?"Stale annotation":"Inline annotation"),el("q","",a.quote),el("p","",a.note));row.append(data);
 if(!a.stale){row.append(smallButton("Select",()=>{if(dirty())throw Error("Save or discard the draft before locating a saved annotation.");const chars=Array.from(original);text.focus();text.setSelectionRange(chars.slice(0,a.start).join("").length,chars.slice(0,a.end).join("").length)}))}
 row.append(smallButton("Remove",async()=>{if(!confirm("Remove this annotation?"))return;await api("/api/artifacts/editor/remove-annotation",{id:a.id});annotations=annotations.filter(x=>x.id!==a.id);renderAnnotations()}));container.append(row)}
}
function download(record){
 const url=URL.createObjectURL(new Blob([record.text],{type:"text/plain;charset=utf-8"}));const link=document.createElement("a");link.href=url;link.download=record.name;link.style.display="none";document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1500)
}
async function artifacts(){
 const d=await api("/api/artifacts/list"),box=$("maArtifactRows");box.replaceChildren();
 if(!d.artifacts?.length){box.append(el("small","ma-info","No private artifacts saved for this project."));return}
 for(const record of d.artifacts){const row=el("div","ma-record"),detail=el("div");detail.append(el("strong","",record.name),el("small","ma-info",record.size+" bytes · "+new Date(record.created*1000).toLocaleString()));row.append(detail);
 row.append(smallButton("Preview",async()=>{const item=await api("/api/artifacts/file",undefined,{id:record.id});preview(item.text,item.name)}),smallButton("Download",async()=>download(await api("/api/artifacts/download",undefined,{id:record.id}))),smallButton("Remove",async()=>{if(confirm("Remove private artifact "+record.name+"?")){await api("/api/artifacts/remove",{id:record.id});await artifacts()}}));box.append(row)}
}
$("maSnapshot").onclick=()=>act(async()=>{const basename=selected.split("/").pop(),name=$("maArtifactName").value.trim()||basename;const d=await api("/api/artifacts/create",{name,text:text.value,source_path:selected});$("maArtifactName").value="";info("Private snapshot saved: "+d.name+(!dirty()?"":" (includes draft; project file unchanged)"));await artifacts()});
$("maNewArtifact").onclick=()=>{$("maNewBox").hidden=false;$("maNewText").value="";$("maNewText").focus()};
$("maNewCancel").onclick=()=>{$("maNewBox").hidden=true};
$("maNewSave").onclick=()=>act(async()=>{const d=await api("/api/artifacts/create",{name:$("maArtifactName").value.trim()||"notes.md",text:$("maNewText").value});$("maNewBox").hidden=true;$("maArtifactName").value="";info("Private artifact created: "+d.name);await artifacts()});
$("maRefresh").onclick=()=>act(files);$("maArtifactRefresh").onclick=()=>act(artifacts);
$("maClose").onclick=()=>{if(checkDiscard()){reset();dlg.close()}};
dlg.addEventListener("cancel",e=>{if(!checkDiscard())e.preventDefault();else reset()});
dlg.addEventListener("close",reset);
async function show(){pid=project()?.id||null;reset();$("maProject").textContent=project()?.name||"No authorized project selected";dlg.showModal();if(!local){info("Open Max on the Mac to access project files.");return}if(!pid){info("Choose an authorized project first.");return}await act(async()=>{await files();await artifacts()})}
open.onclick=show;window.MaxArtifactEditor={open:show};
})();
