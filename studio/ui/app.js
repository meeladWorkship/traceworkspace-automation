'use strict'
const $=id=>document.getElementById(id)
const editor=$('json'), pretty=o=>JSON.stringify(o,null,2)
const samples={
 'Local QA · authorize first':{url:'http://127.0.0.1:8765/',instructions:'Search for the query and verify the result.',query:'Notebook',expected:['Search results for: Notebook']},
 'Public research':{url:'https://example.org/',instructions:'Extract page text and links. Explain the purpose of the domain using this evidence.'}
}
let templates={}, stream, current, valid=false, busy=false, scope='', historyStatuses=new Map()
function error(e){$('error').hidden=!e;$('error').textContent=e?.message||String(e||'')}
async function api(path,method='GET',body){
 const r=await fetch('/api/'+path,{method,headers:{'Content-Type':'application/json','X-Studio':'1'},body:JSON.stringify(body)})
 const o=await r.json()
 if(!r.ok)throw Error(Array.isArray(o.detail)?o.detail.map(x=>x.loc.join('.')+' '+x.msg).join(', '):o.detail||r.statusText)
 return o
}
function bind(id,fn,event='onclick'){$(id)[event]=async()=>{error();try{await fn()}catch(e){error(e)}}}
function node(tag,text,cls=''){const n=document.createElement(tag);n.textContent=text;n.className=cls;return n}
function validate(){
 const src=editor.value, pre=$('color')
 pre.replaceChildren()
 let i=0
 for(const m of src.matchAll(/"(?:\\.|[^"\\])*"\s*:?|true|false|null|-?\d+(?:\.\d+)?/g)){
  pre.append(src.slice(i,m.index),node('span',m[0],m[0].endsWith(':')?'key':m[0][0]==='"'?'string':'num'));i=m.index+m[0].length
 }
 pre.append(src.slice(i)+'\n');editor.onscroll()
 try{
  const task=JSON.parse(src)
  if(!task?.url||Array.isArray(task))throw Error('Provide a JSON object with a URL and task data')
  const sites=[task.url,...(task.sites||[])].map(u=>{const url=new URL(u);if(!/^https?:$/.test(url.protocol))throw Error('Use HTTP or HTTPS');return url.origin}).join(', ')
  if(scope!==sites){$('auth').checked=false;scope=sites}
  $('origins').textContent=sites
  if(task.model)$('model').value=task.model
  $('valid').textContent='✓ Valid JSON';valid=true
 }catch(e){$('valid').textContent=e.message;valid=false}
 $('valid').className=valid?'':'bad';$('run').disabled=!valid||busy
}
editor.onscroll=()=>{$('color').scrollTop=editor.scrollTop;$('color').scrollLeft=editor.scrollLeft}
editor.oninput=validate
function load(o){editor.value=pretty(o);$('auth').checked=false;validate()}
function task(){return {...JSON.parse(editor.value),model:$('model').value}}
bind('model',()=>load(task()),'onchange')
bind('format',()=>load(JSON.parse(editor.value)))
bind('import',()=>$('file').click())
bind('file',async()=>{editor.value=await $('file').files[0].text();validate();$('file').value=''},'onchange')
bind('export',()=>{const a=node('a','');a.href=URL.createObjectURL(new Blob([pretty(task())],{type:'application/json'}));a.download='task.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)})
async function refresh(){
 templates={...samples,...await api('templates')}
 $('templates').replaceChildren(new Option('Load template…',''),...Object.keys(templates).map(k=>new Option(k,k)))
}
bind('templates',()=>{if($('templates').value)load(templates[$('templates').value]);$('templates').value=''},'onchange')
bind('save',async()=>{const name=prompt('Template name');if(name){await api('templates/'+encodeURIComponent(name),'PUT',task());await refresh();$('templates').value=name}})
async function health(){
 const o=await api('models'),ok=!o.error
 $('health').textContent=ok?'● Ollama online':'○ Ollama offline'
 $('health').className=ok?'online':'bad'
 $('health').title=o.error||'Available models · '+o.available.join(', ')
}
bind('health',health)
function clock(){
 if(!current)return
 const s=Math.max(0,Math.floor((current.end||Date.now()/1000)-(current.start||current.created)))
 $('elapsed').textContent=[Math.floor(s/60),s%60].map(v=>String(v).padStart(2,'0')).join(':')
}
function render(o){
 const ended=(!current||current.id!==o.id||current.status!==o.status)&&!['queued','running','paused'].includes(o.status)
 current=o;clock()
 busy=['queued','running','paused'].includes(o.status)
 if(!busy)stream?.close()
 $('status').dataset.state=o.status
 $('status').textContent=RunResults.status(o.status)
 const savedStatus=historyStatuses.get(o.id);if(savedStatus)savedStatus.textContent=RunResults.status(o.status)
 $('stop').disabled=!busy;$('run').disabled=busy||!valid
 $('resume').hidden=$('prompt').hidden=o.status!=='paused'
 $('prompt').textContent=o.prompt||''
 $('progress').max=o.task.max_steps;$('progress').value=o.step
 $('steps').textContent=o.step+' / '+o.task.max_steps
 $('ai').textContent=(o.model_ms/1000).toFixed(1)+'s';$('browser').textContent=(o.browser_ms/1000).toFixed(1)+'s'
 $('current').textContent=o.error||o.review?.summary||o.logs.at(-1)?.[1]||""
 const logs=$('logs')
 logs.replaceChildren(...o.logs.map(([t,msg])=>{const n=node('div','');n.append(node('time',new Date(t*1000).toLocaleTimeString([], {hour12:false})),node('span',msg));return n}))
 logs.scrollTop=logs.scrollHeight
 const gallery=$('gallery')
 gallery.replaceChildren()
 RunResults.render(gallery,o,{
  evidence:o.images.map(([id,label],index)=>{
   const step=Number(label?.match(/^(\d+) · /)?.[1])
   const fallback=label==='_final'?'Final Screenshot':label==='Initial'?'Initial Page Screenshot':
    label==='Vision'?'Page Inspection Screenshot':'Screenshot · '+(Number.isFinite(step)?step:index+1)
   const title=RunResults.screenshotTitle(o.actions||[],step,fallback)
   return {title,render:tile=>RunResults.screenshot(tile,'/api/images/'+encodeURIComponent(id),title,id)}
  }),
  exportText:text=>RunResults.downloadText(text,'qa-report.txt'),
  exportJson:(target)=>{
   const link=node('a','Export run report');link.id='report';link.href='/api/runs/'+o.id;link.download='report.json';target.append(link)
  }
 })
 if(ended)$('proof').click()
}
function watch(id){
 stream?.close()
 stream=new EventSource('/api/runs/'+id+'/events')
 stream.onmessage=e=>render(JSON.parse(e.data))
 stream.onerror=()=>error(Error('Live updates disconnected. Reconnecting…'))
 stream.onopen=()=>error()
}
bind('run',async()=>{
 $('run').disabled=true
 try{const o=await api('runs?interactive='+$('auth').checked,'POST',task());watch(o.id);$('live').click()}
 catch(e){$('run').disabled=false;throw e}
})
for(const id of ['resume','stop'])bind(id,()=>api('runs/'+current.id+'/'+id,'POST'))
function tabs(a,b){$(a).className='active';$(b).className=''}
bind('live',()=>{tabs('live','proof');$('logs').hidden=false;$('gallery').hidden=true})
bind('proof',()=>{tabs('proof','live');$('logs').hidden=true;$('gallery').hidden=false})
bind('workspace',()=>{tabs('workspace','history');$('archive').hidden=true;$('work').hidden=false})
bind('history',async()=>{
 const rows=await api('runs')
 tabs('history','workspace');$('archive').hidden=false;$('work').hidden=true
 historyStatuses.clear()
 $('rows').replaceChildren(...rows.map(r=>{
  const label=node('strong',RunResults.status(r.status));historyStatuses.set(r.id,label)
  const btn=node('button','');btn.append(node('time',new Date(r.created*1000).toLocaleString()),node('span',r.url),label)
  btn.onclick=async()=>{try{const o=await api('runs/'+r.id);stream?.close();load(o.task);render(o);if(busy)watch(r.id);$('workspace').click()}catch(e){error(e)}}
  return btn
 }))
 if(!rows.length)$('rows').append(node('p','No runs yet.'))
})
load(Object.values(samples)[0]);refresh().catch(error);health().catch(error);setInterval(clock,500);setInterval(()=>health().catch(error),30000)
