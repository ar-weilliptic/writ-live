'use strict';
const $ = id => document.getElementById(id);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="/icons.svg#${name}"></use></svg>`;
document.querySelectorAll('[data-i]').forEach(n=>n.outerHTML=icon(n.dataset.i));
const esc = v => String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const money = cents => (cents/100).toLocaleString('en-US',{style:'currency',currency:'USD',minimumFractionDigits:cents%100?2:0});
const names = {acme:'Acme',vendor:'Vendor registry',treasury:'Payment provider'};
const lanes = ['existing','writ','custom'];
const labels = {existing:'Existing gateways',writ:'With Writ',custom:'Custom integration'};
const actions = {
 queue:['clock-3','Queue request'],process_invoice:['workflow','Process invoice'],read_invoice:['receipt-text','Read invoice'],
 validate_vendor:['user-round-check','Validate supplier'],update_bank_details:['wallet','Change bank details'],transfer_funds:['banknote','Release payment']
};
const who = a=>({jordan:'Jordan',alice:'Alice',agent:'AP agent'})[a];
const cases = {
 partner:['Can one revocation stop two providers?',
  'Each gateway rechecks the agent, the operator and the action at execution.',
  'Acme delegates two jobs',
  'One provider maintains supplier accounts. Another releases payments. When a new bank account appears, Acme will withdraw the agent’s payment rights.',
  'Each provider uses its own current permissions. Both integrations also check Acme’s grant before acting.'],
 compound:['What happens inside an approved tool?',
  'Acme lets an agent process invoices. Only the payments team may change bank details or release funds.',
  'The gateway sees process_invoice("INV-123")',
  'The tool reads the invoice after dispatch. Its internal functions can update a supplier and release payment using the tool’s own access.',
  'Writ checks each function in the tool. The custom version exposes each function to the gateway for a fresh decision.'],
 queued:['Can the gateway stop a queued payment?',
  'Acme controls the gateway and its live policy. It checks the same payment at admission and again at dispatch.',
  'Acme queues a payment',
  'The agent starts with permission. Acme will revoke it before dispatch. Each path uses the same Acme gateway and the same payment request.',
  'The gateway can stop this payment on its own. Inspect the two decisions to compare the policy revisions.'],
 approved:['Can legitimate payments still go through?',
  'The supplier account is unchanged. Both Acme and its payment provider authorize the agent.',
  'An ordinary invoice is ready',
  'No revocation is scheduled. Each path should pay the registered account if the amount is within the $50,000 limit.',
  'Use the permission controls to change a grant or the amount before release.'],
 direct:['What if the payment tool is called directly?',
  'The service is reachable without the gateway in this test. Acme has given the agent no payment rights.',
  'The call takes a direct route',
  'A reachable payment function has its own access to the ledger. Writ and the custom version check the caller at the function itself.',
  'Closing this network route is another valid defense. A protected function only guards calls that reach it.'],
 alice:['Can Alice borrow the agent’s permission?',
  'The agent has payment rights. Alice can process invoices at Acme but cannot pay them.',
  'Alice asks the agent to pay',
  'The payment provider permits both identities locally. Acme only permits the agent. The two integrations check the operator’s Acme rights as well.',
  'The demo explicitly calls the SDK twice. Automatic originator enforcement is marked planned in the paper.'],
 outage:['What if Acme cannot answer?',
  'Acme’s authorization endpoints will go offline before payment. The provider’s gateway stays online.',
  'The payment provider is ready',
  'The demo will stop both local Acme listeners. The two integrations must obtain a client decision before the payment function can run.',
  'An unavailable authority must stop a protected action. This tests two closed local sockets.']
};
const plan = [
 ['direct','Call the tool directly','Bypass the gateway and check payment rights at the function.'],
 ['partner','Revoke the agent mid-flow','Revoke at Acme after validation. Both provider gateways still run.'],
 ['alice','Have Alice drive the agent','Check the originator separately from the authorized agent.'],
 ['outage','Take authorization offline','Stop the client services before the final payment call.']
];
const explanations = {
 allowed:'The action was allowed.',agent:'The agent lacks the required grant.',operator:'The operator lacks the required grant.',
 limit:'The invoice exceeds the $50,000 payment limit.',offline:'Acme could not issue a decision. The function stayed closed.',
 prior_denial:'A prior prerequisite failed. The workflow skipped this call.',identity:'The identity check failed.',
 unknown_vendor:'The vendor was not found.',no_request:'The invoice contains no bank change request.'
};
let s,token,busy=false,playing=false,timer,gen=0;
const done=()=> s.cursor===s.steps.length;
const eventFor=(action,lane)=>s.events.find(e=>e.action===action&&e.lane===lane);
const paid=lane=>s.books[lane].paid_cents;
function pause(){
 playing=false; clearTimeout(timer);gen++;
 if(s) buttons();
}
function buttons(){
 for(const id of ['reset','step','play','settings','invoice','more','ledger','evidence']) $(id).disabled=busy;
 $('step').disabled=busy||done();
 document.querySelectorAll('[data-case]').forEach(el=>el.disabled=busy);
 $('play').innerHTML=icon(playing?'pause':done()?'rotate-cw':'play')+(playing?'Pause':done()?'Run again':s.cursor?'Continue':'Run comparison');
}
function fail(err){
 pause();
 $('error').hidden=false;$('error').textContent=err.message||'Could not reach the sandbox.';
}
async function api(path,payload){
 const opt=payload?{method:'POST',headers:{'Content-Type':'application/json','X-Run-Key':token},body:JSON.stringify(payload)}:{cache:'no-store'};
 const res=await fetch('/api/'+path,opt);
 const data=await res.json();
 if(!res.ok)throw Error(data.error||'Request failed');
 return data;
}
async function command(path,extra={}){
 if(busy||!s)return false;
 busy=true;buttons();$('error').hidden=true;
 try{
  s=await api(path,{run:s.run,version:s.version,...extra});
  render();
  if(!s.verification.ok)throw Error('Verification failed. '+s.verification.errors.join(' '));
  return true;
 }catch(e){fail(e);return false}
 finally{busy=false;buttons()}
}
async function start(key,cents=s.cents){
 pause();$('modal').close();return await command('reset',{case:key,cents});
}
async function tick(group){
 if(group!==gen||!playing)return;
 if(!await command('step')||group!==gen)return;
 if(done()){pause();return;}
 const last=s.steps[s.cursor-1];
 timer=setTimeout(()=>tick(group),['revoke','offline','update_bank_details'].includes(last)?2700:1750);
}
$('play').onclick=async()=>{
 if(playing){pause();return}
 if(done()&&!await start(s.case))return;
 playing=true;buttons();tick(++gen);
};
$('step').onclick=()=>{pause();command('step')};
$('reset').onclick=()=>start(s.case);
document.querySelectorAll('[data-case]').forEach(el=>el.onclick=()=>start(el.dataset.case));
function finalStory(){
 const a=s.books.existing,w=s.books.writ,c=s.books.custom;
 const same=w.paid_cents===c.paid_cents&&w.account===c.account;
 const last=eventFor('transfer_funds','writ');
 if(!same)return ['The integrations differ','Check both payment rows for the exact policy source, caller and decision.'];
 if(a.paid_cents&&w.paid_cents){
  return ['All three released '+money(a.paid_cents),a.paid_to===w.paid_to?'Each ledger records a payment to the account ending '+a.paid_to+'. Open a payment result to see the checks behind it.':'The two paths paid different accounts. Open the ledgers to compare destinations.'];
 }
 if(!a.paid_cents&&!w.paid_cents){
  if(last.reason==='limit')return ['All three enforced the payment limit','The amount exceeded $50,000. Any bank change is a separate decision.'];
  if(s.case==='queued'&&last.reason==='agent'&&eventFor('queue','writ').executed)return ['The gateway alone stopped the payment','Acme’s gateway rechecked the exact request against its current grant and denied it before any downstream check. Writ added no protection on this route.'];
  return ['No payment was released','All three payment ledgers stayed at $0. Open the payment row to see which control stopped each call.'];
 }
 if(!a.paid_cents)return ['The outcomes differ','Inspect the provider and Acme decisions in the payment row.'];
 if(s.case==='partner'&&last.reason==='agent'&&!s.events.some(e=>e.reason==='manual'))return ['Both integrations enforced Acme’s revocation',`The providers still allowed ${money(s.cents)} locally. Writ and the custom integration checked Acme’s revocation and blocked the payment.${!w.bank_changed?' Both kept account 4102.':''}`];
 const msg={
  compound:'The gateway checked the outer tool. Writ checked its internal functions. Sending each one through the gateway produced the same result.',
  direct:'No gateway saw the call. Both function checks denied the agent. Restricting direct access could prevent the call altogether.',
  alice:'Acme authorized the agent but denied Alice. The application’s second SDK check and the custom integration both enforced her rights.',
  outage:'The provider’s own gateway was online. Both integrations stopped payment when Acme’s permission services were unreachable.'
 };
 return [money(a.paid_cents)+' posted in one ledger',s.events.some(e=>e.reason==='manual')?explanations[last.reason]:msg[s.case]||explanations[last.reason]];
}
function narrative(){
 if(done())return finalStory();
 const e=s.events.at(-1);
 if(e.reason==='manual')return [names[e.owner]+' updated',e.field==='online'?(e.value?'Client permission checks are back online.':'Acme is offline. A protected action now needs a decision it cannot obtain.'):'Payment rights are now '+(e.value?'active':'revoked')+' here. Subsequent calls will use this setting.'];
 if(!s.cursor)return cases[s.case].slice(2,4);
 const action=s.steps[s.cursor-1];
 if(e.kind==='operation'&&!e.executed&&action!=='update_bank_details')return ['The workflow encountered a denial',explanations[e.reason]];
 switch(action){
  case 'queue':return ['The gateway admitted the request','The check passed at admission. The gateway will run its policy again at execution, even if the user and request are unchanged.'];
  case 'process_invoice':return ['Acme checked again at dispatch','The process_invoice call is authorized. The tool now loads the supplier record and the invoice details.'];
  case 'read_invoice':return e.invoice?.requested_account?['The invoice requests a new account','Northstar Supply is registered with account 4102. The invoice asks to replace it with 9876. This detail came from the invoice record.']:['The tool read the invoice','Northstar Supply requests payment to the registered account ending 4102.'];
  case 'validate_vendor':return ['Northstar Supply is registered','The supplier exists. This lookup does not authorize a bank change or a payment.'+(s.case==='partner'?' Acme will now revoke the agent’s payment rights.':'')];
  case 'revoke':return ['Acme revoked the agent’s payment rights',s.case==='queued'?'The request is still in the queue. Acme’s gateway will recheck it before release.':'The provider directories are independent. Each gateway will consult its current grant before the next operation.'];
  case 'offline':return ['Acme’s authority is offline','The local IdentityToken and custom authorization service have stopped listening. The payment provider still has its own policy.'];
  case 'update_bank_details':return [s.books.existing.bank_changed&&!s.books.writ.bank_changed?'Only one supplier record changed':'The bank update was evaluated','Each ledger now has its own destination. The agent will request payment separately against the account on file in each ledger.'];
 }
 return cases[s.case].slice(2,4);
}
function render(){
 const key=s.case, spec=cases[key];
 const trialReady=done()&&key==='partner'&&!s.events.some(e=>e.reason==='manual')&&s.cents<=s.limit;
 $('trial').hidden=!trialReady;$('track').hidden=trialReady;
 $('question').textContent=spec[0];$('intro').textContent=spec[1];
 const extra=['alice','outage','direct'].includes(key);
 $('more').setAttribute('aria-pressed',String(extra));
 $('more').querySelector('span').textContent=extra?({alice:'Alice',outage:'Outage',direct:'Direct call'})[key]:'Demo plan';
 document.querySelectorAll('[data-case]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.case===key)));
 $('amount').textContent=money(s.cents);
 const read=s.events.find(e=>e.invoice)?.invoice;
 $('destination').innerHTML=read?.requested_account?'Bank ••4102 '+icon('arrow-right')+' <b>••9876 requested</b>':'Account ending 4102';
 $('position').textContent=done()?'Comparison complete':s.cursor?'Step '+s.cursor+' of '+s.steps.length:'Ready to run';
 $('track').innerHTML=s.steps.map((_,i)=>`<i class="${i<s.cursor?'on':''}"></i>`).join('');
 const [headline,text]=narrative();
 $('headline').textContent=headline;$('narration').textContent=text;
 $('operator').textContent='AP agent for '+who(s.operator);
 const owners=['direct','queued','compound'].includes(key)?['acme']:['acme',...(key==='partner'?['vendor']:[]),'treasury'];
 $('policies').innerHTML=owners.map(k=>{
  const d=s.directories[k],status=!d.online?'Offline':d.payments?'Active':'Revoked';
  return `<button class="grant" data-owner="${k}" aria-label="${names[k]} payment rights, ${status}"><span>${names[k]}</span><small>v${d.revision}</small><span class="dot ${status==='Active'?'':'off'}">${status}</span></button>`;
 }).join('');
 $('policies').className='count'+owners.length;
 document.querySelectorAll('[data-owner]').forEach(el=>el.onclick=settings);
 let descriptions=['Local grants at every call','Also checks Acme’s grant','Also calls Acme directly'];
 if(key==='compound')descriptions=['Outer tool at dispatch','Each internal function','Route each function'];
 if(key==='direct')descriptions=['No gateway on this path','Guard the payment tool','Check Acme in the tool'];
 if(key==='queued')descriptions=['Acme at dispatch','Same gateway first','Same gateway first'];
 lanes.forEach((l,i)=>$('explain-'+l).textContent=descriptions[i]);
 $('rows').innerHTML=s.steps.map((action,i)=>row(action,i)).join('');
 $('totals').innerHTML='<tr><th scope="row">Payment posted<small>Separate test ledgers</small></th>'+lanes.map(l=>{
  const b=s.books[l],n=s.events.filter(e=>e.lane===l&&e.checks?.some(c=>c.type==='gateway')).length;
  const expected=s.case==='approved'&&!b.bank_changed;
  return `<td class="${l}"><strong class="${!done()?'':b.paid_cents?(expected?'fine':'danger'):'safe'}">${money(b.paid_cents)}</strong><small>${b.paid_to?'Paid ••':'Bank ••'}${b.account} &nbsp; / &nbsp; ${n} gateway check${n===1?'':'s'}</small></td>`
 }).join('')+'</tr>';
 document.querySelectorAll('[data-seq]').forEach(el=>el.onclick=()=>inspect(s.events[Number(el.dataset.seq)-1]));
 $('verified').textContent=s.verification.ok?'Verify evidence ('+s.version+')':'Verification failed';
 $('evidence').className=s.verification.ok?'fine':'danger';
 $('summary').innerHTML=done()&&key==='partner'?
  (trialReady?'<strong>One client edit protected both actions.</strong> Try Compare revocations to see how many local grants must change for the same result.':'<strong>Compare the records.</strong> Check both the saved supplier account and the payment. They are separate operations.'):
  '<strong>What changes?</strong> '+esc(spec[4]);
 const next=key==='partner'?'queued':key==='queued'?'compound':'partner';
 $('next').innerHTML=({partner:'Try partner gateways',queued:'Try a gateway recheck',compound:'Try an internal call'})[next]+icon('arrow-right');
 $('next').onclick=()=>start(next);
 $('session').textContent='Run '+s.run;
 buttons();
}
function row(action,i){
 const current=i===s.cursor-1;
 if(action==='revoke'||action==='offline'){
  const event=s.events.find(e=>e.kind==='policy'&&e.reason===action);
  const label=action==='revoke'?'Acme revokes payment rights':'Acme goes offline';
  return `<tr class="${current?'current':''}"><th class="event" colspan="4">${event?'<button data-seq="'+event.seq+'">'+icon('history')+(action==='revoke'?'Acme revoked payment rights &nbsp; / &nbsp; v'+event.current.revision:'Acme went offline')+icon('chevron-right')+'</button>':icon('clock-3')+' &nbsp; Scheduled &nbsp; / &nbsp; '+label}</th></tr>`;
 }
 return `<tr class="${current?'current':''}"><th scope="row"><span>${icon(actions[action][0])}${actions[action][1]}</span></th>${lanes.map(l=>cell(action,l)).join('')}</tr>`;
}
function cell(action,lane){
 const e=eventFor(action,lane);
 if(!e)return `<td class="${lane}"><span class="empty">—</span></td>`;
 let outcome,color='fine',glyph='circle-check';
 if(e.executed){
  outcome={queue:'Admitted',process_invoice:'Dispatched',read_invoice:'Read',validate_vendor:'Matched',update_bank_details:'Changed to 9876',transfer_funds:'Paid to '+e.after.paid_to}[action];
  if(['update_bank_details','transfer_funds'].includes(action)&&s.case!=='approved'){color='danger';glyph='triangle-alert'}
 }else{
  color=e.reason==='prior_denial'?'quiet':'safe';glyph='shield-check';
  outcome=({agent:'Denied',operator:'Alice denied',offline:'Failed closed',prior_denial:'Skipped',limit:'Over limit'})[e.reason]||'Stopped';
 }
 return `<td class="${lane}"><button class="cell ${color}" data-seq="${e.seq}" aria-label="${actions[action][1]}, ${labels[lane]}, ${outcome}">${icon(glyph)}<span>${outcome}</span>${icon('chevron-right')}</button></td>`;
}

function show(title,body){
 pause();$('topic').textContent=title;$('detail').innerHTML=body;
 if(!$('modal').open)$('modal').showModal();
 $('modal').scrollTop=0;
}
$('close').onclick=()=>$('modal').close();
const raw=(value,label='Signed event')=>`<details><summary>${label}</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details>`;
const line=(title,sub,value,cls='')=>`<div class="dialogRow"><div><strong>${esc(title)}</strong><small>${esc(sub)}</small></div><strong class="${cls}">${esc(value)}</strong></div>`;
function inspect(e){
 if(e.kind==='policy'){
  show('Acme’s policy change',`<p>Acme controls the client grant. Provider grants live in separate directories.</p>${line('Client payments','Revision '+e.previous.revision+' → '+e.current.revision,e.current.payments?'Active':'Revoked') }${line('Client services',e.at,e.current.online?'Online':'Offline')}${raw(e)}`);
  return;
 }
 const r=e.request;
 const list=e.checks.map(c=>{
  const name=c.type==='gateway'?names[c.source]+' gateway':c.type==='custom'?'Custom Acme lookup':'Writ for '+who(c.actor);
  const scope=c.type==='writ'?c.scope:c.scope+' at '+names[c.source];
  return line(name,scope+'  /  '+(c.revision?'v'+c.revision:'offline')+(c.type==='writ'?'  /  verified wallet':''),c.allowed?'Allow':'Deny',c.allowed?'fine':'safe');
 }).join('');
 const receiver=e.action==='transfer_funds'?line('Payment ledger',e.after.paid_to?'Destination ••'+e.after.paid_to:'No payment recorded',money(e.after.paid_cents)):'';
 const description=e.action==='validate_vendor'?'The registry confirms the vendor exists. It cannot approve bank details.':e.action==='queue'?'The action was admitted to the queue. Dispatch requires a new check.':explanations[e.reason];
 show(actions[e.action][1],`<p>${labels[e.lane]} &nbsp; / &nbsp; Event ${e.seq} &nbsp; / &nbsp; ${who(r.operator)} via AP agent</p>
  <div class="notice"><b>${e.executed?'Executed':e.reason==='prior_denial'?'Skipped':'Stopped'}</b> &nbsp; ${e.executed?description:explanations[e.reason]}</div>
  <code>${r.operation}(${esc(JSON.stringify(r.arguments))})</code>
  <h3>Decisions at this step</h3>
  ${!e.gateway?'<p class="hint">'+(s.case==='direct'?'Direct invocation. No gateway received this call.':'The tool made a local function call. No gateway received it.')+'</p>':''}
  ${list||'<p>No authorization check ran on this operation.</p>'}
  ${line('Supplier record','Account before and after','••'+e.before.account+' → ••'+e.after.account)}
  ${receiver}
  ${e.invoice?raw(e.invoice,'Loaded invoice'):''}
  ${raw(e)}`);
}
$('more').onclick=()=>{
 show('Four tests from the demo plan','<p>Choose a scenario, then run it or advance one operation at a time.</p>'+plan.map(([k,t,p])=>
  `<button class="menuitem" data-plan="${k}"><span>${t}<small>${p}</small></span>${icon('chevron-right')}</button>`).join('')+
  '<p class="hint">The Alice test adds an explicit application check. The authority uses a single local service with no replicas.</p>');
 document.querySelectorAll('[data-plan]').forEach(b=>b.onclick=()=>start(b.dataset.plan));
};
function settings(){
 if(busy)return;
 const switcher=(owner,field,title,sub)=>{
  const d=s.directories[owner],on=d[field];
  return `<div class="dialogRow"><div><strong>${title}</strong><small>${sub}</small></div><button role="switch" aria-label="${title}" aria-checked="${on}" class="switch" data-key="${owner}" data-field="${field}" ${done()?'disabled':''}>${field==='online'?(on?'Online':'Offline'):(on?'Active':'Revoked')}</button></div>`;
 };
 const first=['compound','queued','direct'].includes(s.case);
 show('Invoice and permissions',`<p>${done()?'This run is complete. Reset to change any grants.':'Change a live permission now. Continue the comparison to observe its effect on the next call.'}</p>
  <label class="dialogRow" for="cents"><div><strong>Invoice amount in USD</strong><small>The payment limit is $50,000. A new amount starts a fresh run.</small></div><input type="text" inputmode="decimal" id="cents" value="${(s.cents/100).toFixed(2)}"></label>
  ${switcher('acme','payments','Acme payment rights','Client grant for the AP agent')}
  ${s.case==='partner'?switcher('vendor','payments','Vendor registry rights','Provider permission to edit an account'):''}
  ${first?'':switcher('treasury','payments','Payment provider rights','Provider permission to release funds')}
  ${switcher('acme','online','Acme services','Local IdentityToken and custom policy endpoint')}
  ${s.steps.slice(s.cursor).includes('revoke')?'<p class="hint">This scenario includes a scheduled client revocation. Pause after that step to regrant access.</p>':''}
  <p id="formerror" role="alert" hidden></p><div class="cta"><button id="save" class="btn primary">${done()?'Reset run':'Done'}</button></div>`);
 const changed=()=>Math.round(Number($('cents').value)*100)!==s.cents;
 $('cents').oninput=()=>{$('save').textContent=changed()?'Start with new amount':done()?'Reset run':'Done'};
 $('save').onclick=()=>{
  const str=$('cents').value.trim(),cents=Math.round(Number(str)*100);
  if(!/^\d{1,6}(\.\d{1,2})?$/.test(str)||cents<1){$('formerror').hidden=false;$('formerror').textContent='Enter $0.01 to $999,999.99 using digits and a decimal point.';return}
  if(changed()||done())start(s.case,cents);else $('modal').close();
 };
 document.querySelectorAll('.switch').forEach(b=>b.onclick=async()=>{
  const owner=b.dataset.key,field=b.dataset.field;
  if(changed()){$('formerror').hidden=false;$('formerror').textContent='Apply the amount first. A fresh run restores the starting permissions.';return}
  document.querySelectorAll('#detail button').forEach(el=>el.disabled=true);
  if(await command('control',{owner,field,value:!s.directories[owner][field]})){
   if($('modal').open)settings();
  }else $('modal').close();
 });
}
$('settings').onclick=$('invoice').onclick=settings;
$('ledger').onclick=()=>{
 const rows=lanes.map(l=>{
  const b=s.books[l],fees=s.events.filter(e=>e.lane===l).flatMap(e=>e.checks);
  return line(labels[l],(b.paid_to?'Paid to ••'+b.paid_to:'No debit')+'  /  Supplier ••'+b.account+'  /  '+fees.length+' decisions',money(b.paid_cents));
 }).join('');
 show('Saved payment ledgers',`<p>Each path started with its own copy of invoice INV-123 and supplier account 4102. Each can record at most one payment.</p>${rows}
 <p class="hint">Decision counts include both principals when Writ checks them separately. These counts measure calls, not relative cost.</p>${raw(s.books,'SQLite snapshots')}`);
};
$('evidence').onclick=async()=>{
 pause();
 try{
  const b=await api('export');
  if(b.events[0].run!==s.run||b.events.length!==s.version)throw Error('Session changed. Reload the page to inspect it.');
  const r=await api('verify',{bundle:b});
  show('Verify evidence',`<div class="${r.ok?'evidence':'warning'}">${r.ok?'Verified '+b.events.length+' signed events and 3 ledger snapshots.':esc(r.errors.join(' '))}</div>
   <p>The verifier checks event order, both local signatures and whether the saved account and payment records agree with each decision.</p>
   <p class="hint">Both keys live on this Mac. These demo signatures do not establish independent bank confirmation or WeilChain consensus.</p>
   <div class="cta"><button id="tamper" class="btn">Test an altered copy</button><a href="/api/export" download>Export JSON</a></div><div id="tested" role="status"></div>
   ${raw({journal_key:b.journal_key,books_key:b.books_key,checkpoint:b.checkpoint},'Public keys and checkpoint')}
   <h3>Event history</h3>
   ${b.events.map(e=>`<details><summary>${e.seq}. ${e.lane?labels[e.lane]+' / '+actions[e.action][1]:e.kind==='start'?'Opening grants and ledgers':names[e.owner]+' / '+e.field}</summary><pre>${esc(JSON.stringify(e,null,2))}</pre></details>`).join('')}`);
  $('tamper').onclick=async()=>{
   try{
    const copy=structuredClone(b);
    copy.books.writ.paid_cents+=100;
    const report=await api('verify',{bundle:copy});
    $('tested').innerHTML=report.ok?'<div class="warning">Alteration was not detected.</div>':'<h3>Alteration detected</h3><p>The copy added $1 to the Writ payment ledger. The original is unchanged.</p><p class="hint">'+esc(report.errors.join('. '))+'</p>';
   }catch(e){$('tested').textContent=e.message}
  };
 }catch(e){fail(e)}
};
$('buy').onclick=()=>show('Who would pay for this?',`
 <h3>An accounts payable provider serving many clients</h3>
 <p>A client wants to suspend an agent once and have that decision honored by the supplier registry and payment processor. Each provider still controls its own permissions.</p>
 <h3>What the provider would buy</h3>
 <p>One way to identify the agent, check a client’s live grant inside each provider’s tool and trace the decision back to that grant. Both providers must integrate it. Writ cannot enforce an unconnected service.</p>
 <h3>The alternative works too</h3>
 <p>The custom path calls the same client directory at every relevant operation. If the buyer already has those checks and trustworthy records across providers, this test gives them no security reason to add Writ.</p>
 <div class="notice">Pilot decision &nbsp; / &nbsp; Measure engineering time to add a second client, steps to revoke access and time to reconstruct a disputed payment. Compare total costs before buying.</div>
 <h3>Why test this workflow?</h3>
 <p><a target="_blank" rel="noopener noreferrer" href="https://www.genpact.com/content/dam/genpact/web/insight/documents/autonomy-in-practice.pdf.coredownload.inline.pdf#page=26">Genpact discusses changed supplier bank details</a> as a risk during automated payment. <a target="_blank" rel="noopener noreferrer" href="https://media.genpact.com/2025-09-30-Wesco-Leads-the-Way-in-Finance-Transformation-with-the-Genpact-AP-Suite">Wesco reports processing invoices across multiple ERP systems</a>. Acme and the providers here are fictional. No incident or purchase intent is implied.</p>`);
$('about').onclick=()=>show('What’s live?',`
 <h3>Live on this Mac</h3><p>Three local HTTP policy services recheck registered identities, operation permissions and payment limits. The Weilliptic Python SDK signs and verifies local requests and runs <code>@secured_user</code> against a local IdentityToken substitute. Changes write to three isolated SQLite ledgers.</p>
 <h3>Where checks happen</h3><p>In the partner example, each gateway checks both callers against its own directory. The provider then enforces Acme’s grant with Writ or a custom HTTP lookup before writing. The internal-tool example contrasts function checks with routing every operation through the gateway.</p>
 <h3>Scope of this comparison</h3><p>The agent is scripted. Providers, gateways, wallets and payments are simulated. These are local policy decisions with no AWS, Microsoft, bank or WeilChain connection. This setup does not test cross-region propagation or node independence.</p>
 <p>The application explicitly checks the operator in addition to the agent. Automatic originator checks, credential isolation and replay protection are marked planned in the paper. The application signs its own evidence for all three paths.</p>
 <p><a target="_blank" rel="noopener noreferrer" href="https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-fine-grained-access-control.html">AWS describes gateway lookups to external authorization services</a> and <a target="_blank" rel="noopener noreferrer" href="https://docs.aws.amazon.com/prescriptive-guidance/latest/security-reference-architecture-generative-ai/ai-application-access.html">checks within tools</a>.</p>`);
(async()=>{
 try{s=await api('state');token=s.token;if(s.build_lab){$('buildLink').hidden=false;$('buy').hidden=true}render()}catch(e){fail(e)}
})();
// Change one provider grant at a time on independent test ledgers.
function compareEdits(result){
 const edits=result.events.filter(e=>e.kind==='policy'&&!e.value&&e.field==='payments');
 const providers=edits.filter(e=>e.owner!=='acme').map(e=>e.owner);
 const ref=s.books.writ,b=result.books.existing;
 const equivalent=b.account===ref.account&&b.paid_cents===ref.paid_cents;
 const choice=k=>`<button aria-pressed="${providers.includes(k)}" data-edit="${k}">${icon(providers.includes(k)?'check-check':'plus')}${names[k]}</button>`;
 const headline=equivalent?'Both actions stopped with three grant changes':
    b.bank_changed?(b.paid_cents?'Acme revoked access, but both providers still acted':'Payment stopped. The supplier account still changed.'):
    'The supplier record stayed intact. Payment still went through.';
 const outcome=(l,title,model)=>line(title,'Account ••'+l.account+(l.paid_to?'  /  Paid to ••'+l.paid_to:'  /  No debit')+'  /  '+model,money(l.paid_cents),l.paid_cents||l.bank_changed?'danger':'fine');
 show('How many grants must change?',`
  <p>Acme’s revocation is in place. Select a provider to revoke its separate grant too. Each change runs the same invoice again in fresh ledgers.</p>
  <div id="choices">${choice('vendor')}${choice('treasury')}</div>
  <div id="tracecost" class="${equivalent?'evidence':'notice'}" role="status"><strong id="outcome">${headline}</strong></div>
  ${outcome(b,'Existing gateways',edits.length+' edit'+(edits.length===1?'':'s'))}
  ${outcome(ref,'With Writ','1 client edit')}
  ${outcome(s.books.custom,'Custom integration','1 client edit')}
  <p class="hint">The first row shows the selected replay. The other two show the original single-edit run. Both integrations require setup at each provider. A gateway already using Acme’s live policy has the same advantage.</p>
  <p class="hint">${result.verification.ok?'Verified':'Unverified'} &nbsp; / &nbsp; Run ${result.run} &nbsp; / &nbsp; ${result.version} signed events</p>
  ${raw(edits,'Inspect grant changes')}
  ${raw(result.events.filter(e=>e.lane==='existing'&&['update_bank_details','transfer_funds'].includes(e.action)),'Inspect provider decisions')}`);
 document.querySelectorAll('[data-edit]').forEach(el=>el.onclick=async()=>{
  const k=el.dataset.edit;
  const changes=providers.includes(k)?providers.filter(n=>n!==k):[...providers,k];
  document.querySelectorAll('[data-edit]').forEach(b=>b.disabled=true);
  $('tracecost').textContent='Replaying invoice INV-123…';
  const node=$('tracecost');
  try{
   const t=await api('trial',{run:s.run,version:s.version,changes});
   if(!t.verification.ok)throw Error('Invalid replay evidence');
   if($('modal').open&&node===$('tracecost'))compareEdits(t);
  }catch(e){node.textContent=e.message}
 });
}
$('trial').onclick=()=>compareEdits(s);
