'use strict';
const $ = id => document.getElementById(id);
const icon = name => '<svg class="icon" aria-hidden="true"><use href="/icons.svg#'+name+'"/></svg>';
const usd = n => new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(n / 100);
const esc = x => String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const stamp = iso => new Date(iso).toLocaleTimeString('en-US',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});
const who = actor => ({jordan:'Jordan Lee',alice:'Alice Chen',agent:'Support agent'})[actor];
const outcome = {posted:['Posted','good'],declined:['Declined','bad'],blocked:['Blocked','bad'],unavailable:['Stopped','hold'],read:['Order found','good']};
const badge = (text,tone='') => '<span class="pill '+tone+'">'+esc(text)+'</span>';
const detailRow = (k,v) => '<div class="kv"><span>'+esc(k)+'</span><b>'+esc(v)+'</b></div>';
const raw = (name,obj) => '<details><summary>'+name+'</summary><pre>'+esc(JSON.stringify(obj,null,2))+'</pre></details>';
let preview=false;
let state, token, route='gateway', busy=false, show=null, step=-1, paused=false, timer, sequence=false;
const controls={
  refund:['Refund permission','Refunds allowed','Refunds revoked'],
  originator:['Check operator','Agent and operator must qualify','Only the agent is checked'],
  online:['Authority service','Online · local IdentityToken','Offline · listener stopped'],
  decline:['Force a decline','Processor rejects approved requests','Processor accepts valid refunds']
};
const labels = {
  refund:['Refund access revoked','Refund access granted'],
  online:['Authority stopped','Authority restored'],
  originator:['Operator check off','Operator check on'],
  writ:['Gateway only','Writ enabled'],
  decline:['Processor restored','Force declines on']
};
document.querySelectorAll('[data-i]').forEach(el=>el.outerHTML=icon(el.dataset.i));
$('controlrows').innerHTML=Object.entries(controls).map(([key,c])=>
 '<div class="toggle"><div><b>'+c[0]+'</b><small id="'+key+'Hint"></small></div><button id="'+key+'" role="switch" aria-label="'+c[0]+'" aria-checked="false" class="switch"></button></div>').join('');
function message(text){
  $('error').hidden=!text; $('error').textContent=text||'';
}
async function api(path,data){
  const response=await fetch('/api/'+path,data===undefined ? {cache:'no-store'}:{
    method:'POST',headers:{'Content-Type':'application/json','X-Run-Key':token},
    body:JSON.stringify({run:state.run,version:state.events.length,...data})
  });
  const json=await response.json();
  if(!response.ok)throw new Error(json.error || 'The service did not respond.');
  return json;
}
async function pull(){
  const current=await api('state');if(busy&&state&&state.run===current.run&&state.events.length>current.events.length)return;state=current;token=state.token;
  if(state.pending){route=state.pending.route;$('actor').value=state.pending.actor;$('amount').value=(state.pending.cents/100).toFixed(2);}
  render();
}
async function post(path,data={}){
  state=await api(path,data);preview=false;
}
async function attempt(fn){
  if(busy)return;
  busy=true; message(''); lock();
  try{await fn();}
  catch(e){end();message(e.message);try{await pull();}catch{}}
  finally{busy=false;if(state)render();}
}
const setControl = (name,value) => post('control',{name,value});
function send(action,hold=false){
  const text=$('amount').value.trim();
  if(action==='refund' && !/^\d{1,3}(?:\.\d{0,2})?$/.test(text))throw Error('Enter dollars and up to two decimal places.');
  return post(route,{action,actor:$('actor').value,cents:Math.round(Number(text)*100),hold,order_id:state.order_id});
}
const resume = () => post('resume',{request_id:state.pending.request_id});
function lock(){
  const p=!!state?.pending, fixed=busy||sequence||!state;
  ['actor','amount','gateway','direct','writ','baseline','hold','new','lookup','originator'].forEach(k=>$(k).disabled=fixed||p);
  ['refund','online','decline','issue'].forEach(k=>$(k).disabled=fixed);
  $('reset').disabled=busy||sequence;
  $('play').disabled=busy||sequence||p;
  $('verify').disabled=$('ledger').disabled=!state||busy;
  $('next').disabled=busy;
  $('stop').disabled=busy;
  $('pause').disabled=busy;
}
function resultStatus(r){
  const [label,tone]=outcome[r.outcome];
  const amt=r.action==='refund'?usd(r.cents)+' ':'';
  if(r.outcome==='posted'&&!r.settings.writ&&r.held&&r.revision>r.start_revision&&!r.settings.refund)
    return ['Refund posted','The gateway approved earlier. No tool check stopped '+amt+'after revocation.','hold'];
  return [amt?amt+label.toLowerCase():label,r.reason,tone];
}
function flow(){
  const last=state.events.at(-1),p=state.pending;
  const r=last.kind==='result'&&!preview?last:null;
  const s=state.settings;
  const direct=(p||r)?.route==='direct'||(!p&&!r&&route==='direct');
  const g=(p||r)?.gateway;
  const ran=!!r&&r.stage!=='gateway';
  const stopped=ran&&['blocked','unavailable'].includes(r.outcome);
  const whoActed=(p||r)?.actor||$('actor').value;
  const nodes=[
    ['bot','Support agent','For '+who(whoActed).split(' ')[0],'blue'],
    ['network','Gateway',direct?'Skipped':g==='allowed'?'Approved':g==='blocked'?'Blocked':'$75 limit',
      direct?'skip':g==='allowed'?'good':g==='blocked'?'bad':''],
    [s.writ?'shield-check':'shield-off',s.writ?'Writ check':'Tool check',
      !s.writ?'Disabled':p?'On hold':r&&!ran?'Not reached':stopped?(r.outcome==='unavailable'?'Offline':'Blocked'):ran?(r.action==='lookup'?'Lookup allowed':'Allowed'):s.online?'At execution':'Offline',
      !s.writ?'skip':stopped?'bad':p?'hold':ran?'good':!s.online?'hold':'blue'],
    ['credit-card','Processor',!r?'Waiting':r.outcome==='posted'?usd(r.cents)+' posted':r.outcome==='declined'?'Declined':r.outcome==='read'?'No change':'Not called',
      r?.outcome==='posted'?'good':r?.outcome==='declined'?'bad':'']
  ];
  const hot=[!!(p||r)&&!direct,ran,ran&&r.stage==='processor'];
  $('nodes').innerHTML=nodes.map(([ic,name,info,cls],i)=>(i?'<div class="wire '+(hot[i-1]?'hot':'')+'"></div>':'')+
    '<div class="node '+cls+'"><div class="tile">'+icon(ic)+'</div><div><b>'+name+'</b><small>'+info+'</small></div></div>').join('');
  let m=['Ready','Run the live demo or issue a test refund. No real money moves.',''];
  if(last.kind==='control')m=[labels[last.name][+last.value],!s.writ?'The gateway checks at entry. Direct calls skip that check.':!s.online?'Try a direct refund to test the outage.':!s.refund?'Try a direct refund, then look up the order.':'The next request uses these settings.',''];
  if(!r&&!p&&last.kind!=='control'&&direct)m=['Direct route',s.writ?'This request skips the gateway. The merchant still checks permission.':'This test route has no gateway or merchant permission check.','hold'];
  if(r)m=resultStatus(r);
  if(p)m=['Refund on hold',s.refund?'Revoke refund permission, then finish the request.':s.writ?'Access revoked. Finish the refund to check again at the tool.':'Access revoked. The initial gateway decision still stands.','hold'];
  if(preview&&!p)m=['Ready',direct?(s.writ?'A direct call skips the gateway. The merchant still checks permission.':'A direct call skips the only permission check in this setup.'):'The gateway will check the request at entry.'+(s.writ?' Writ will check again at the tool.':''),''];
  if(show)m=show;
  $('status').innerHTML='<span class="chipstatus '+m[2]+'">'+esc(m[0])+'</span><span>'+esc(m[1])+'</span>';
}
function render(){
  const s=state.settings,p=state.pending;
  for(const key of Object.keys(controls)){
    $(key).setAttribute('aria-checked',String(s[key]));
    $(key+'Hint').textContent=controls[key][s[key]?1:2];
  }
  if(!s.writ){
    $('originatorHint').textContent=s.originator?'Checked only at gateway entry':'Operator check disabled';
    $('onlineHint').textContent=s.online?'Online · unused in this mode':'Offline · unused in this mode';
    $('refundHint').textContent=s.refund?'Allowed at gateway entry':'Revoked at gateway entry';
  }
  $('revision').textContent='Policy v'+state.revision;
  $('run').textContent='Run '+state.run;
  $('writ').setAttribute('aria-pressed',String(s.writ));
  $('baseline').setAttribute('aria-pressed',String(!s.writ));
  for(const k of ['direct','gateway'])$(k).setAttribute('aria-pressed',String(route===k));
  document.querySelector('.orderid').textContent=state.order_id;
  $('reqinfo').textContent=p?'Held at policy v'+p.start_revision+' · Current policy v'+state.revision:route==='direct'?s.writ?'Skips the gateway. Writ checks at the tool.':'Direct calls have no permission check in this mode.':'Gateway checks permissions and the $75 limit.';
  $('issue').innerHTML=(p?'Finish refund':'Issue refund')+icon('arrow-right');
  $('hold').hidden=!!p;
  const records=state.records.filter(e=>e.order_id===state.order_id);
  const posted=records.filter(e=>e.status==='posted');
  const total=posted.reduce((n,e)=>n+e.cents,0);
  $('balance').textContent=usd(total);
  $('gauge').value=total;$('room').textContent=usd(state.captured-total)+' remaining';
  $('posted').textContent=posted.length;
  $('declined').textContent=records.length-posted.length;
  $('blocked').textContent=state.events.filter(e=>e.kind==='result'&&e.action==='refund'&&e.order_id===state.order_id&&['blocked','unavailable'].includes(e.outcome)).length;
  $('stepper').hidden=!sequence;
  $('position').textContent=(step+1)+' / '+scenes.length;
  $('pause').innerHTML=icon(paused?'play':'pause');
  $('pause').title=paused?'Continue':'Pause';$('pause').setAttribute('aria-label',$('pause').title);
  $('play').innerHTML=icon('play')+(sequence?'Demo running':'Run live demo');
  $('verify').querySelector('span').textContent=state.verification.ok?'Verify evidence':'Check failed';
  flow();journal();compare();lock();
}
function compare(){
  const target=$('comparison');
  const held=state.events.filter(e=>e.kind==='result' && e.held && e.gateway==='allowed' && !e.settings.refund && e.start_revision!==e.revision);
  const right=held.findLast(e=>e.settings.writ);
  const left=held.findLast(e=>!e.settings.writ && e.cents===right?.cents && e.actor===right?.actor);
  target.hidden=!right||!left||!state.verification.ok;
  if(target.hidden)return;
  target.innerHTML=[left,right].map(e=>{
    const amount=state.records.find(r=>r.request_id===e.request_id&&r.status==='posted')?.cents||0;
    return '<button class="panel resultline" data-seq="'+e.seq+'"><span class="result-icon '+(amount?'warn':'pass')+'">'+
      icon(amount?'banknote-arrow-down':'shield-check')+'</span><span><b>'+(e.settings.writ?'With Writ':'Gateway only')+'</b><small>'+e.order_id+' · '+usd(e.cents)+' requested</small></span><strong>'+usd(amount)+' posted</strong>'+icon('chevron-right')+'</button>';
  }).join('');
}
$('comparison').onclick=e=>{
  const row=e.target.closest('[data-seq]');
  if(row)inspect(state.events.find(x=>x.seq===Number(row.dataset.seq)));
};
function journal(){
  const events=state.events.filter(e=>e.kind!=='request'||e.request_id===state.pending?.request_id).reverse();
  $('count').textContent=events.length;
  $('rows').innerHTML=events.map(e=>{
    let a=['radio-tower','Session started',e.order_id+' · '+usd(state.captured)+' captured','Ready',''];
    if(e.kind==='order')a=['credit-card','New test order',e.order_id+' · '+usd(state.captured)+' captured','Ready',''];
    if(e.kind==='control')a=['settings-2',labels[e.name][+e.value],'Policy v'+e.revision+' · Merchant','Updated',''];
    if(e.kind==='result'||e.kind==='request'){
      let status=e.kind==='request'?['On hold','hold']:outcome[e.outcome];
      a=[e.action==='lookup'?'search':'receipt-text',e.order_id+' · '+(e.action==='lookup'?'Lookup':usd(e.cents)+' refund'),
         (e.route==='direct'?'Direct':'Gateway')+' · '+(e.settings.writ?'With Writ':'Gateway only')+' · '+who(e.actor),...status];
    }
    return '<button class="entry" data-seq="'+e.seq+'"><span class="mono">'+stamp(e.at)+'</span><b>'+icon(a[0])+esc(a[1])+'</b><span>'+esc(a[2])+'</span>'+badge(a[3],a[4])+icon('chevron-right')+'</button>';
  }).join('');
}
function modal(title,html){
  $('dialog-title').textContent=title;$('detail').innerHTML=html;
  if(!$('dialog').open)$('dialog').showModal();
  $('dialog').scrollTop=0;
}
function inspect(event){
  const e=event;
  if(!['request','result'].includes(e.kind)){
    modal('Signed event '+e.seq,detailRow('Event time',stamp(e.at))+detailRow('Policy version',e.revision)+raw('Journal entry',e));return;
  }
  const pay=state.records.find(x=>x.request_id===e.request_id);
  const req=state.events.find(x=>x.request_id===e.request_id&&x.kind==='request');
  let info=(e.kind==='result'?badge(...outcome[e.outcome])+'<p>'+esc(e.reason)+'</p>':badge('On hold','hold'))+
    detailRow('Order',e.order_id)+detailRow('Operator',who(e.actor))+detailRow('Action',e.action==='refund'?'Refund '+usd(e.cents):'Look up order')+
    detailRow('Gateway',e.gateway)+detailRow('Policy at entry','v'+e.start_revision)+
    detailRow('Policy at execution',e.revision?'v'+e.revision:'Waiting');
  if(e.kind==='result'){
    info+='<h3>Merchant function</h3>';
    if(!e.checks.length)info+='<p>'+(e.stage==='gateway'?'Gateway stopped the request.':e.settings.writ?'The merchant limit applied before the SDK check.':'No tool-side check in gateway-only mode.')+'</p>';
    for(const c of e.checks) info+=detailRow(who(c.actor)+' · '+c.scope,c.allowed?'Allowed':c.reason==='offline'?'Unavailable':'No grant');
    info+=detailRow('Payment service',pay?pay.status+' · '+usd(pay.cents):'No payment record')+raw('Signed decision',e);
    if(pay)info+=raw('Signed processor response',pay);
  }
  modal('Request '+e.request_id.slice(0,8),info+raw('Signed request event',req));
}
$('rows').onclick=e=>{const row=e.target.closest('.entry');if(row)inspect(state.events.find(x=>x.seq===Number(row.dataset.seq)));};
$('close').onclick=()=>$('dialog').close();
$('dialog').onclick=e=>{if(e.target===$('dialog')&&e.clientX<$('dialog').getBoundingClientRect().left)$('dialog').close();};
$('ledger').onclick=()=>{
  modal('Processor records', '<p>All orders in this run. Only requests that reached the local payment service have a record. Each response has its own Ed25519 signature.</p>'+
    (state.records.length?[...state.records].reverse().map(r=>detailRow(r.order_id+' · '+stamp(r.at), usd(r.cents)+' · '+r.status)+raw('Receipt '+r.request_id.slice(0,8),r)).join(''):'<p>No refunds have reached the processor.</p>'));
};
$('about').onclick=()=>modal('What’s live?',
 '<h3>Real SDK, simulated transactions</h3><p>A scripted support agent runs on this Mac. The Weilliptic Python SDK signs and verifies temporary demo identities. Its @secured_user decorator checks grants against a local IdentityToken substitute. Operator verification is an extra application check. No cloud account, live WeilChain or payment network is connected.</p>'+
 '<h3>What to try</h3><p><b>Hold</b> a refund, revoke refund permission and finish the request. Repeat with Gateway only. The local gateway checks grants at entry. Writ adds a fresh check just before the protected operation. A gateway that also checks at execution could enforce the same rule.</p>'+
 '<p>Try a direct request with Alice while the agent is authorized. Stop the authority listener to test failure. Force a processor decline to separate permission from payment.</p>'+
 '<h3>Evidence</h3><p>The local merchant and test processor use separate signing keys and SQLite files on this Mac. The signed export checks a snapshot. It cannot prove that an independent operator or network witnessed every action. Reset opens a new run and leaves the previous local files intact.</p>');
$('verify').onclick=()=>{
  modal('Verify evidence','<div id="verdict">Verifying this run…</div><p>Checks the signed journal, its checkpoint and the processor records using this session’s two public keys.</p>'+
    '<div class="actions"><button class="btn" id="recheck">Verify current run</button><button class="btn" id="tamper">Test an altered copy</button></div>'+
    '<label>Verify a JSON export from this session<input type="file" accept=".json" id="upload"></label>'+
    '<p>Altering a copy leaves the real journal and payment records untouched. A valid earlier export can still pass. Use the offline verifier for a different session.</p>'+
    raw('Public verification keys',{journal_key:state.journal_key,processor_key:state.processor_key}));
  const box=$('verdict');
  async function check(mode){
    try{
      let b=mode==='upload'?JSON.parse(await $('upload').files[0].text()):await api('export');
      if(mode==='tamper'){
        const event=b.events.find(x=>x.kind==='result')||b.events[0];
        event.cents=(event.cents||0)+100;
      }
      const v=await api('verify',{bundle:b});
      box.className=v.ok?'':'fail';
      box.textContent=v.ok?'Verified · '+b.events.length+' signed events · '+b.records.length+' processor records reconciled.':
        (mode==='tamper'?'Altered copy detected. ':'Verification failed. ')+v.errors.slice(0,2).join('. ');
    }catch(e){box.className='fail';box.textContent=e.message;}
  }
  $('recheck').onclick=()=>check('live');$('tamper').onclick=()=>check('tamper');
  $('upload').onchange=()=>{if($('upload').files.length)check('upload');};check('live');
};
function manual(fn){show=null;return attempt(fn);}
for(const name of Object.keys(controls))$(name).onclick=()=>manual(()=>setControl(name,!state.settings[name]));
for(const name of ['writ','baseline'])$(name).onclick=()=>manual(()=>setControl('writ',name==='writ'));
for(const r of ['gateway','direct'])$(r).onclick=()=>{route=r;preview=true;show=null;render();};
$('actor').onchange=()=>{preview=true;show=null;render();};
$('issue').onclick=()=>manual(()=>state.pending?resume():send('refund'));
$('hold').onclick=()=>manual(()=>send('refund',true));
$('lookup').onclick=()=>manual(()=>send('lookup'));
$('new').onclick=()=>manual(()=>post('order'));
function defaults(){route='gateway';$('actor').value='jordan';$('amount').value='24.00';}
function confirmReset(begin){
  if(state.events.length===1)return begin();
  modal('Start a fresh run?', '<p>The current run will close. Export its signed records first if you want to keep a copy handy. No real payments are involved.</p>'+
   '<div class="actions"><a class="btn" href="/api/export" download>Export JSON</a><button id="fresh" class="btn primary">Start fresh</button></div>');
  $('fresh').onclick=()=>{$('dialog').close();begin();};
}
$('reset').onclick=()=>confirmReset(()=>manual(async()=>{defaults();await post('reset');}));
const scenes=[
  ['Gateway only','The gateway approves $24. Hold the refund before the processor receives it.','blue',
    async()=>{defaults();if(state.events.length>1)await post('reset');await setControl('writ',false);await send('refund',true);}],
  ['Access revoked','The merchant revokes permission while the refund is on hold.','hold',()=>setControl('refund',false)],
  ['Refund posted','The earlier approval still stands. The processor records $24 on order 1042.','hold',resume],
  ['With Writ','Repeat on a fresh order. The same $24 request passes the gateway.','blue',
    async()=>{await post('order');await setControl('writ',true);await setControl('refund',true);await send('refund',true);}],
  ['Access revoked','The merchant revokes the same permission before execution.','hold',()=>setControl('refund',false)],
  ['Refund blocked','Writ checks the current permission at the tool. No payment request leaves the merchant.','good',resume],
  ['Direct call blocked','The agent skips the gateway. The protected function still refuses the refund.','good',
    async()=>{route='direct';await send('refund');}],
  ['Lookup allowed','The same agent can still read the order. Refunds remain disabled.','good',()=>send('lookup')]
];
function end(){clearTimeout(timer);sequence=false;paused=false;step=-1;show=null;}
function complete(){
  const orders=state.events.filter(x=>['session','order'].includes(x.kind)).map(x=>x.order_id);
  const totals=orders.map(o=>state.records.filter(r=>r.order_id===o&&r.status==='posted').reduce((n,r)=>n+r.cents,0));
  const res=state.events.filter(e=>e.kind==='result');
  const expected=res.map(e=>e.outcome).join(',')==='posted,blocked,blocked,read' && totals[0]===2400&&totals[1]===0&&state.verification.ok;
  end();
  show=expected?['Demo complete','After revocation, gateway only posted '+usd(totals[0])+'. With Writ, '+usd(totals[1])+' posted and lookup still worked.','good']:
    ['Unexpected result','Inspect the signed decisions and the payment ledger.','bad'];
  render();
}
function schedule(){clearTimeout(timer);if(!paused&&sequence)timer=setTimeout(advance,step===2||step===5?4200:3400);}
async function advance(){
  clearTimeout(timer);
  if(busy||!sequence)return;
  if($('dialog').open){paused=true;render();return;}
  if(step===scenes.length-1){complete();return;}
  ++step;
  const scene=scenes[step];
  await attempt(async()=>{
    await scene[3]();
    const r=state.events.at(-1);
    const expected=['request','control','posted','request','control','blocked','blocked','read'][step];
    if((r.outcome||r.kind)!==expected||!state.verification.ok)throw Error('The live result differed from the expected comparison. Inspect the activity records.');
    show=scene.slice(0,3);
  });
  schedule();
}
$('play').onclick=()=>confirmReset(()=>{end();sequence=true;advance();});
$('stop').onclick=()=>{end();render();};
$('pause').onclick=()=>{paused=!paused;render();schedule();};
$('next').onclick=()=>{paused=true;advance();};
async function init(){
  lock();try{await pull();}catch(e){message('Cannot open the sandbox. '+e.message);}
}
window.addEventListener('focus',()=>{if(!sequence&&!busy&&!$('dialog').open)pull().catch(e=>message(e.message));});
init();
