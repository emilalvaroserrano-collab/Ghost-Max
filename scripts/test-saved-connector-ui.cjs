const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const path=require('path');
const fs=require('fs'),assert=require('assert');
(async()=>{const b=await chromium.launch({headless:true,channel:'chrome'});try{
for(const width of [390,1150]){
 const p=await b.newPage({viewport:{width,height:844},isMobile:width===390,hasTouch:width===390});
 await p.route('**/mobile-plugins.js*',r=>r.fulfill({contentType:'application/javascript',body:fs.readFileSync(path.join(__dirname,'../web/mobile-plugins.js'),'utf8')}));
 let state='disabled',configured=true,requests=[];
 const mock=()=>({ok:true,id:'google-drive',status:state,configured,mode:'client',access:'read',choices:[{id:'read',label:'Read only'}],redirect_uri:'http://127.0.0.1:19876/callback',saved_clients:[{id:'google-gmail',label:'Saved Google credentials (Gmail)'}],auth:null});
 await p.route(/\/api\/connector-catalog(?:[/?]|$)/,async r=>{
  const url=new URL(r.request().url());
  if(url.pathname.endsWith('/details'))return r.fulfill({json:mock()});
  if(url.pathname.endsWith('/action')){const body=r.request().postDataJSON();requests.push(body);if(body.action==='reconnect'||body.action==='configure'){state='connected';configured=true;}return r.fulfill({json:mock()});}
  return r.fulfill({json:{ok:true,catalog:[{id:'google-drive',status:state}]}});
 });
 await p.goto('http://127.0.0.1:8765/operator.html',{waitUntil:"domcontentloaded"}); p.setDefaultTimeout(8000); console.log(width,"loaded");
 await p.evaluate(()=>document.querySelector('[data-nav=plugins]').click());
 await p.waitForSelector('[data-connector=google-drive]');
 await p.locator('[data-connector=google-drive]').first().click();
 await p.getByRole('button',{name:'Reconnect',exact:true}).waitFor();
 assert.equal(await p.locator('#maxPluginDetail input[placeholder="OAuth client ID"]').count(),0);
 await p.getByRole('button',{name:'Reconnect',exact:true}).click();
 await p.getByRole('button',{name:'Use plugin',exact:true}).waitFor();
 assert.equal(requests.at(-1).action,'reconnect');
 await p.click('#maxPluginBack');
 state='not_connected';configured=false;
 await p.locator('[data-connector=google-drive]').first().click();
 await p.locator('#maxPluginDetail select').nth(1).waitFor(); assert.equal(await p.locator('#maxPluginDetail select').nth(1).inputValue(),'google-gmail');
 assert.equal(await p.locator('#maxPluginDetail input[placeholder="OAuth client ID"]').isVisible(),false);
 await p.getByRole('button',{name:'Connect Google Drive',exact:true}).click();
 await p.getByRole('button',{name:'Use plugin',exact:true}).waitFor();
 assert.equal(requests.at(-1).savedClient,'google-gmail');assert.equal(requests.at(-1).clientSecret,undefined);
 console.log(width,'PASS: disabled reconnect, no credential re-entry; Google saved setup one click; secrets not sent');
 await p.close();
}
}finally{await b.close()}})().catch(e=>{console.error(e);process.exit(1)})
