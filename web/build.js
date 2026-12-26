'use strict';
const $ = id => document.getElementById(id);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="/icons.svg#${name}"></use></svg>`;
document.querySelectorAll('[data-i]').forEach(n=>n.outerHTML=icon(n.dataset.i));
const escaped = value => String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const usd = value => value.toLocaleString('en-US',{style:'currency',currency:'USD',minimumFractionDigits:Number.isInteger(value)?0:2});
const orgName = {acme:'Acme',treasury:'Treasury',compliance:'Compliance'};
const tests = [
 ['base','Two approvals','Acme grants payment access and Treasury permits release. The gateway rechecks the request at execution.'],
 ['added','Add Compliance','The new condition requires a confirmed absence of a hold. Compliance should also receive a copy of the decision.'],
 ['hold','Active hold','The agent still has both approvals. Compliance reports an active hold. No payment should post.'],
 ['unknown','Hold lookup offline','The Compliance directory cannot answer. An unavailable check must never count as confirmation that no hold exists.'],
 ['revoked','Treasury revokes','Treasury withdraws its release grant. Each implementation must prevent the ledger write.'],
 ['silent','Audit publisher offline','The Treasury publisher is unavailable. Authorization can still succeed. Check what reached each inbox.']
];
const pathNames={custom:'Custom',writ:'Writ SDK'};
let token,suite,meta,selected=0,working=false;
const dataView = (title,value)=>`<details><summary>${title}</summary><pre>${escaped(JSON.stringify(value,null,2))}</pre></details>`;
async function api(path,payload){
 const options=payload?{method:'POST',headers:{'Content-Type':'application/json','X-Run-Key':token},body:JSON.stringify(payload)}:{cache:'no-store'};
 const res=await fetch('/api/'+path,options);
 const data=await res.json();
 if(!res.ok)throw Error(data.error||'Request failed');
 return data;
}
function problem(err){$('error').hidden=false;$('error').textContent=err.message}
function dialog(title,html){
 $('topic').textContent=title;$('detail').innerHTML=html;
 $('modal').showModal();$('modal').scrollTop=0;
}
$('close').onclick=()=>$('modal').close();
function tab(key){
 for(const k of ['tests','source','cost']){
  $(k).hidden=k!==key;
  $(k+'Tab').setAttribute('aria-pressed',String(k===key));
 }
 if(key==='cost')price();
}
for(const name of ['tests','source','cost'])$(name+'Tab').onclick=()=>tab(name);
$('toSource').onclick=()=>tab('source');$('toCost').onclick=()=>tab('cost');
function displayMeta(){
 $('customSource').textContent=meta.custom;
 $('writSource').textContent=meta.writ;
 $('transport').textContent=meta.transport;
 $('revision').textContent='The SDK supplies @secured_user. The application binds the verified wallet to this call and handles the SDK’s denial. Select SDK details to inspect the package versions and integration boundary.';
}
$('sdk').onclick=()=>{
 if(!meta)return;
 const base='https://github.com/weilliptic-public/wadk/blob/'+encodeURIComponent(meta.pinned)+'/';
 const link=(path,label)=>`<a target="_blank" rel="noreferrer" href="${base+path}">${label}</a>`;
 const version=Object.entries(meta.packages).map(([k,v])=>`<div class="dialogRow"><strong>${escaped(k)} ${escaped(v.version)}</strong><code>${escaped(v.revision?v.revision.slice(0,12):'local installation')}</code></div>`).join('');
 dialog('How Writ is integrated',`
 <h3>Running on this Mac</h3>
 <p>Python runs the gateway, rule comparison and SQLite ledgers. The browser uses HTML, CSS and JavaScript. Both paths use the same signed agent identity and gateway check for Jordan. The extra rule checks the agent.</p>
 ${version}
 <h3>What comes from Weilliptic</h3>
 <p>The Python wallet signs the request. The SDK verifies it. The demo binds the caller to <code>@secured_user</code>. The decorator evaluates the group expression, stops unauthorized calls and attempts to send a verdict to every organization in the rule.</p>
 <p>${link('adk/python/weil_ai/mcp.py','Python decorator')} &nbsp; / &nbsp; ${link('adk/python/weil_ai/secured_expr.py','Rule evaluator')} &nbsp; / &nbsp; ${link('adk/rust/weil_rs/src/secured.rs','Rust counterpart')}</p>
 <h3>What the sandbox supplies</h3>
 <p>Local HTTP services stand in for the identity and publisher applets. Each path uses the same memberships and failure conditions. The demo generates local wallet identities and separately signs snapshots for both paths. There is no Rust process, live WeilChain, production gateway or bank connection.</p>
 <p>The ${link('LICENSE','pinned WADK source is MIT-licensed')}. Using it, operating a compatible authority and paying for a service are different decisions. No paid service is called here.</p>`);
};
function testCell(key,index,r){
 if(!r)return `<td class="${key}"><span class="empty">${working?'Running…':'Ready'}</span></td>`;
 const p=r.paths[key],n=Object.keys(p.notices).length;
 return `<td class="${key}"><button data-show="${index}" aria-label="${tests[index][1]}, ${pathNames[key]}, inspect decision"><span class="decision ${p.allowed?'fine':'safe'}">${icon(p.allowed?'circle-check':'shield-check')}${p.allowed?'Paid':'Blocked'}</span><span class="count ${n!==r.orgs.length?'miss':''}">${n}/${r.orgs.length}</span></button></td>`;
}
function table(){
 $('list').innerHTML=tests.map(([key,name],i)=>`<tr class="${i===selected?'chosen':''}">
  <th scope="row"><button data-case="${i}" aria-pressed="${i===selected}"><span class="num">0${i+1}</span>${name}</button></th>
  ${testCell('custom',i,suite?.results[i])}${testCell('writ',i,suite?.results[i])}</tr>`).join('');
 document.querySelectorAll('[data-case]').forEach(b=>b.onclick=()=>{selected=Number(b.dataset.case);table()});
 document.querySelectorAll('[data-show]').forEach(b=>b.onclick=()=>{selected=Number(b.dataset.show);table();showRecord()});
 inspectCase();
}
function showRecord(){
 const r=suite.results[selected];
 const evidence=Object.keys(pathNames).map(key=>{
  const p=r.paths[key];
  return `<h3>${pathNames[key]} &nbsp; / &nbsp; ${usd(p.paid)} posted</h3>
  <p>${p.lookups.filter(x=>x.startsWith('publisher::')).length} publication attempts. ${Object.keys(p.notices).length} received.</p>
  ${dataView('Received verdicts',p.notices)}${dataView('Identity checks and service lookups',{checks:p.probes,lookups:p.lookups})}`;
 }).join('');
 dialog(tests[selected][1],`<p>${tests[selected][2]}</p><code>${escaped(r.rule)}</code>${evidence}
 <h3>Verified local ledgers</h3>
 <p>Each path started with a fresh copy of INV-123. The demo signs the ledger and event history separately. Verdict notices alone do not establish payment.</p>
 ${dataView('Payment records',r.bundle.books)}${dataView('Complete signed evidence',r.bundle)}`);
}
function inspectCase(){
 const [,name,desc]=tests[selected],r=suite?.results[selected];
 $('caseCount').textContent='0'+(selected+1)+' / 06';
 let body=`<h3>${name}</h3><p class="smaller">${desc}</p>`;
 if(!r){
  const phases=['Same verified agent and invoice','One reusable custom adapter','Real Python SDK checks'];
  body+=phases.map(t=>`<div class="preview">${icon('circle-check')}${t}</div>`).join('');
  body+='<p class="smallnote">The demo uses local identity and publisher services. It never calls a bank.</p>';
 }else{
  body+='<div class="metric">'+Object.keys(pathNames).map(k=>`<div><small>${pathNames[k]} posted</small><strong>${usd(r.paths[k].paid)}</strong></div>`).join('')+'</div>';
  for(const key of Object.keys(pathNames)){
   body+=`<h4>${pathNames[key]} notices</h4><div class="inboxes">`+r.orgs.map(o=>{
    const received=Boolean(r.paths[key].notices[o]);
    return `<span class="${received?'':'miss'}">${icon(received?'check':'triangle-alert')}${orgName[o]}${received?'':' missing'}</span>`;
   }).join('')+'</div>';
  }
  body+=`<button class="btn" id="raw">Inspect live records${icon('chevron-right')}</button>`;
 }
 $('inspection').innerHTML=body;
 if(r)$('raw').onclick=showRecord;
}
const same=(a,b)=>a.allowed===b.allowed&&a.paid===b.paid&&JSON.stringify(Object.keys(a.notices).sort())===JSON.stringify(Object.keys(b.notices).sort());
$('run').onclick=async()=>{
 if(working||!token)return;
 tab('tests');working=true;$('error').hidden=true;suite=null;
 $('run').disabled=true;$('download').disabled=true;$('run').textContent='Running…';
 $('progress').textContent='Running';$('suiteID').textContent='';table();
 try{
  suite=await api('suite',{});
  if(!suite.results.every((r,i)=>r.key===tests[i][0]))throw Error('Unexpected test order');
  const matches=suite.results.filter(r=>same(r.paths.writ,r.paths.custom)).length;
  meta=suite.sdk;displayMeta();
  selected=3;$('progress').textContent=matches+' of 6 matched';
  $('finding').innerHTML=matches===6?'<strong>Both paths produced the same results.</strong> Writ supplied the rule evaluator and notice delivery code. In the final test, both paths paid despite one missing notice.':'<strong>Inspect the differences.</strong> Compare amounts and notice recipients in each test.';
  $('suiteID').textContent='Run '+suite.suite;
  $('download').disabled=false;
 }catch(e){suite=null;$('progress').textContent='Stopped';problem(e)}
 finally{working=false;table();$('run').disabled=false;$('run').innerHTML=icon('rotate-cw')+'Run six checks'}
};
$('download').onclick=()=>{
 if(!suite)return;
 const url=URL.createObjectURL(new Blob([JSON.stringify(suite,null,2)],{type:'application/json'}));
 const a=document.createElement('a');a.href=url;a.download='writ-comparison-'+suite.suite+'.json';
 a.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
};

const models={custom:'Custom code',self:'Self-managed SDK',paid:'Paid service'};
const fields={setup:'Setup hours',monthly:'Monthly hours',other:'Other annual costs'};
const optionKeys=Object.keys(models),fieldKeys=Object.keys(fields);
$('options').innerHTML=optionKeys.map(k=>'<tr><th scope="row">'+models[k]+'</th>'+fieldKeys.map(f=>
 `<td><input type="number" aria-label="${models[k]} ${fields[f]}" min="0" step="1" id="${k}-${f}"></td>`).join('')+'</tr>').join('');
const options={
 same:[3,150,3000,80,6,0,30,5,0,30,5,0],
 managed:[3,150,3000,80,6,0,30,5,0,30,2,0],
 existing:[3,150,3000,0,1,0,30,5,0,30,2,0]
};
const costs=['years','rate','fee',...optionKeys.flatMap(k=>fieldKeys.map(f=>k+'-'+f))];
let current=0;
async function price(){
 const request=++current;if(!token)return;
 const invalid=costs.find(k=>!$(k).value||!$(k).checkValidity());
 if(invalid){$('forecast').textContent='Enter whole numbers for every estimate. Choose 1 to 10 years.';return}
 const amount=k=>Number($(k).value);
 const data={years:amount('years'),rate:amount('rate'),fee:amount('fee')};
 for(const k of optionKeys)data[k]=Object.fromEntries(fieldKeys.map(f=>[f,amount(k+'-'+f)]));
 try{
  const c=await api('costs',data);
  if(request!==current)return;
  const horizon=c.years===1?'1 year':c.years+' years';
  const alt=models[c.baseline],max=Math.max(...Object.values(c.totals),1);
  const bars=optionKeys.map(k=>`<div class="bar"><span>${models[k]}</span><strong>${usd(c.totals[k])}</strong></div><progress aria-label="${models[k]} total cost" max="${max}" value="${c.totals[k]}"></progress>`).join('');
  const net=usd(Math.abs(c.net_savings));
  const verdict=c.decision==='buy'?'Paid service saves '+net:c.decision==='tie'?'Both options cost the same':alt+' saves '+net;
  const reference=c.baseline==='self'?'the self-managed SDK':'custom code';
  const cap=c.best_alternative<c.totals.paid-c.years*c.annual_fee?'Even at a zero fee, the paid option costs more to run.':
   c.fee_ceiling===0?'With these costs, any positive fee favors '+reference+'.':'A lower annual fee beats '+reference+'.';
  $('forecast').innerHTML=`<div class="label">Annual break-even fee</div><div class="amount">${usd(c.fee_ceiling)}</div>
  <p>${cap}</p>${bars}<h3>${verdict} over ${horizon}</h3>
  <p class="example">Estimated totals at ${usd(c.annual_fee)} per year. Illustrative inputs only.</p>`;
  const delta=data[c.baseline].monthly-data.paid.monthly;
  const t=delta>0?'The paid option assumes your staff spends '+delta+' fewer hours per month than with '+reference+'. Verify which support and operational duties the vendor would take over.':'The paid option saves no monthly staff time against '+reference+' in this scenario. Any advantage must come from setup or other costs.';
  $('business').textContent=t+' The live comparison measures decisions, posted payments and notices. It does not measure those hours.';
 }catch(e){if(request===current)$('forecast').textContent=e.message}
}
function applyPreset(){
 const arr=options[$('preset').value];
 if(arr)costs.forEach((k,i)=>$(k).value=arr[i]);
 price();
}
$('preset').onchange=applyPreset;
costs.forEach(k=>$(k).oninput=()=>{$('preset').value='your';price()});
table();applyPreset();
(async()=>{try{
 const data=await api('lab');token=data.token;meta=data.sdk;displayMeta();$('run').disabled=false;
 if(!$('cost').hidden)price();
}catch(e){problem(e)}})();
