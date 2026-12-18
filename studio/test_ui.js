// Exercise the actual dashboard handlers with an in-memory DOM and transport.
const assert=require('node:assert/strict')
const fs=require('node:fs')
const vm=require('node:vm')
class Element {
 constructor(tag){this.tagName=tag;this.children=[];this.value='';this.dataset={}}
 append(...items){this.children.push(...items)}
 replaceChildren(...items){this.children=items}
 click(){return this.onclick()}
}
const elements={}
for(const [,id] of fs.readFileSync(__dirname+'/ui/index.html','utf8').matchAll(/id="(.*?)"/g))elements[id]=new Element()
elements.model.value='qwen3.5:9b'
let source,requests=[]
const context={
 document:{getElementById:id=>elements[id],createElement:tag=>new Element(tag)},
 Option:Element,URL,Blob,setInterval(){},
 EventSource:class{constructor(url){source=this;this.url=url}close(){this.closed=true}},
 fetch:async(url,options)=>{
  requests.push({url,options})
  return {ok:true,json:async()=>url.endsWith('models')?{available:[]}:{id:'abc'}}
 }
}
vm.runInNewContext(fs.readFileSync(__dirname+'/ui/results.js','utf8'),context)
vm.runInNewContext(fs.readFileSync(__dirname+'/ui/app.js','utf8'),context)
const renderResults=vm.runInNewContext('RunResults.render',context)
const descendants=(node)=>[node,...node.children.flatMap(descendants)]
for(const [status,rendering,label] of [
 ['completed','normal','Completed'],['completed','degraded','Completed with Issues'],
 ['failed','failed','Failed'],['partial',null,'Partially Completed'],['cancelled',null,'Cancelled'],
 ['running',null,'Running']
]){
 const output=new Element()
 renderResults(output,{status,campaign:'fixture',result:{rendering,action_count:3,browser_ms:1500,inference_ms:0,
  actions:[{op:'extract',state:'passed',text:['Feature one']},{op:'click',state:'failed',error:'Button missing'}],
  action_plan:['extract','click','screenshot'],blocked_resources:{image:2}}},{campaign:true})
 const all=descendants(output)
 for(const message of [label,'1 / 3','1.500 s','0.000 s','Feature one','Button missing','Capture screenshot · Pending'])
  assert(all.some(el=>el.textContent===message),message)
 assert(all.some(el=>el.tagName==='summary'&&el.textContent==='Advanced Technical Details'))
 if(rendering==='degraded')assert(all.some(el=>el.textContent?.startsWith('2 unavailable resources')))
}
const failureOut=new Element()
renderResults(failureOut,{status:'failed',campaign:'fixture',result:{rendering:'normal',action_count:3,browser_ms:10,inference_ms:0,
 error:'Step 2 (click): Browser form validation failed: Country: Please select an item in the list.',
 failed_action:{step:2,op:'click',selector:'#save',category:'browser_validation',
  reason:'Browser form validation failed',expected:'The form passes browser validation and submits',observed:'Country: Please select an item in the list.'},
 action_plan:['visible','click','wait'],actions:[
  {step:1,op:'visible',state:'skipped',reason:'The visibility condition was not met.'},
  {step:2,op:'click',state:'failed',error:'Browser form validation failed: Country: Please select an item in the list.',
   failure_category:'browser_validation',expected:'The form passes browser validation and submits',observed:'Country: Please select an item in the list.'}
 ]}},{campaign:true})
const failureNodes=descendants(failureOut)
for(const message of ['Check visibility · Skipped','Click · Failed','Wait for condition · Pending',
 'Failure: browser form validation blocked submission',
 'Expected: The form passes browser validation and submits',
 'Observed: Country: Please select an item in the list.'])
 assert(failureNodes.some(el=>el.textContent===message),message)
const timeoutOut=new Element()
renderResults(timeoutOut,{status:'timed_out',campaign:'fixture',result:{action_count:1,actions:[]}},{campaign:true})
assert(descendants(timeoutOut).some(el=>el.textContent?.includes('campaign time limit was reached')))
const structured=new Element()
renderResults(structured,{status:'completed',execution_report:{extracted_information:[
 {format:'links',result:[['Fixture link','https://example.org/'],['Untrusted link','javascript:alert(1)']]},
 {format:'tables',result:[[['Item','Amount'],['Notebook',2]]]}
]}})
const structuredNodes=descendants(structured)
assert(structuredNodes.some(el=>el.tagName==='table'))
assert(structuredNodes.some(el=>el.tagName==='a'&&el.textContent==='Fixture link'))
assert(structuredNodes.some(el=>el.tagName==='summary'&&el.textContent==='Original Extracted Content'))
assert.deepEqual(structuredNodes.filter(el=>el.href).map(el=>el.href),['https://example.org/'])
const extract = "About Us\nA fixture for small teams.\n# Workspace Tools\n" +
 "Products and services: Shared workspace\nFeatures\n- Activity log\n- Activity log\n" +
 "Pricing: $12 per month\nContact Form\nEmail address"
for(const campaign of [false,true]){
 const output=new Element()
 let downloaded
 const run=campaign ? {result:{actions:[{op:'extract',state:'passed',text:[extract,'x'.repeat(2000)]}]}} :
  {execution_report:{extracted_information:[{format:'text',result:extract},{format:'text',result:'x'.repeat(5000)}]}}
 renderResults(output,{status:'completed',...run},{campaign,exportText:text=>{downloaded=text}})
 const nodes=descendants(output)
 for(const label of ['Website Overview','Main Headings and Descriptions','Products and Services','Key Features',
  'Pricing and Offers','Forms and Available Fields','Other Relevant Information'])
  assert(nodes.some(el=>el.tagName==='h3'&&el.textContent===label),label)
 assert(!nodes.some(el=>el.tagName==='h3'&&el.textContent==='Navigation Links'))
 assert.equal(nodes.filter(el=>el.tagName==='li'&&el.textContent==='Activity log').length,1)
 assert(nodes.some(el=>el.tagName==='pre'&&el.textContent.includes(extract)))
 assert(nodes.some(el=>el.textContent?.includes('An extraction limit was reached')))
 nodes.find(el=>el.tagName==='button'&&el.textContent==='Download QA report').onclick()
 assert(downloaded.includes('Key Features\n• Activity log'))
 assert(!downloaded.includes('Original Extracted Content'))
}
const semantic=new Element()
let semanticReport
renderResults(semantic,{status:'completed',result:{actions:[{op:'extract',state:'passed',
 text:['About Us\nNavigation content that must stay in the original.'],
 structure:{groups:[
  {level:1,title:'Fixture Workspace',descriptions:['A workspace for teams.','An extra paragraph.']},
  {level:2,title:'Tracking',sectionLabel:'Features',descriptions:['A timer for shared projects.'],detailItems:['Project totals']},
  {level:2,title:'Trusted across industries',industries:['Design','Design'],descriptions:[]}
 ],navigation:[['Resources','']],forms:[{fields:['Team size','Role','Role']}],truncated:true}
}]}},{campaign:true,exportText:text=>{semanticReport=text}})
const semanticNodes=descendants(semantic)
assert(semanticNodes.some(el=>el.tagName==='h3'&&el.textContent==='Supported Industries'))
assert(!semanticNodes.some(el=>el.tagName==='h3'&&el.textContent==='Products and Services'))
assert.equal(semanticNodes.filter(el=>el.tagName==='li'&&el.textContent==='Role').length,1)
semanticNodes.find(el=>el.tagName==='button'&&el.textContent==='Download QA report').onclick()
assert(semanticReport.includes('Key Features\nTracking\nA timer for shared projects.\n• Project totals'))
assert(!semanticReport.includes('An extra paragraph.'))
assert(!semanticReport.includes('Navigation content that must stay in the original.'))
const screenshotTitle=vm.runInNewContext('RunResults.screenshotTitle',context)
const actions=[{step:1,op:'scroll',state:'passed',position:{boundary:'bottom'}},
 {step:2,op:'screenshot',state:'passed'}, {step:3,op:'open',state:'passed'},
 {step:4,op:'screenshot',state:'passed'}]
assert.equal(screenshotTitle(actions,2,'Screenshot 2'),'Bottom of Page')
assert.equal(screenshotTitle(actions,4,'Screenshot 4'),'Screenshot 4')
assert.equal(screenshotTitle([{step:1,action:'scroll',outcome:'verified',result:{boundary:'top'}}],1,'Screenshot 1'),'Top of Page')
async function test(){
 const ui=elements
 const initial=ui.json.value
 ui.json.value='{';ui.json.oninput()
 assert(ui.run.disabled)
 ui.json.value=initial;ui.json.oninput()
 assert(!ui.run.disabled)
 await ui.format.click()
 ui.auth.checked=true
 await ui.run.click()
 assert.equal(requests.at(-1).url,'/api/runs?interactive=true')
 assert.equal(source.url,'/api/runs/abc/events')
 const data={id:'abc',status:'paused',created:100,task:{max_steps:15},step:2,
  model_ms:50,browser_ms:100,logs:[[101,'Paused']],images:[],evidence:[{result:'visible'}]}
 source.onmessage({data:JSON.stringify(data)})
 assert(!ui.resume.hidden)
 await ui.resume.click()
 assert.equal(requests.at(-1).url,'/api/runs/abc/resume')
 await ui.proof.click()
 assert.equal(ui.gallery.children.length,1)
 await ui.stop.click()
 assert.equal(requests.at(-1).url,'/api/runs/abc/stop')
 source.onmessage({data:JSON.stringify({...data,status:'cancelled',end:105})})
 assert(source.closed && ui.stop.disabled && !ui.run.disabled)
 assert.equal(ui.gallery.children[0].children.at(-1).children.at(-1).href,'/api/runs/abc')
 console.log('Dashboard handler checks passed')
}
test().catch(e=>{console.error(e);process.exitCode=1})
