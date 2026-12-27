'use strict';

const el = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const html = (id, value) => { el(id).innerHTML = value; };
const text = (id, value) => { el(id).textContent = value; };
const show = (id, visible) => { el(id).hidden = !visible; };
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
const icon = name => `<svg aria-hidden="true"><use href="/icons.svg#${name}"></use></svg>`;
const tag = (label, tone = '', symbol = '') =>
  `<span class="tag ${tone}">${symbol ? icon(symbol) : ''}${escapeHTML(label)}</span>`;
const details = (label, content) => `<details><summary>${escapeHTML(label)}</summary>${content}</details>`;
const json = (label, value) => details(label, `<pre>${escapeHTML(JSON.stringify(value, null, 2))}</pre>`);
const fields = pairs => `<dl>${pairs.filter(([, v]) => v != null && v !== '').map(([label, value]) =>
  `<dt>${escapeHTML(label)}</dt><dd><code>${escapeHTML(value)}</code></dd>`).join('')}</dl>`;
const ratio = (n, total) => `${n} / ${total}`;
const money = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD', minimumFractionDigits:0});
let state = null;
let verification = null;
let drill = null;
let refreshing = false;
let running = false;
let liveAction = '';
let liveSource = 'saved';
let recoveryReport = null;
let recoverySaved = false;
let policyReport = null;
let verifying = false;
let imported = [];
let readIndex = 0;
let reading = false;

all('[data-icon]').forEach(node => node.outerHTML = icon(node.dataset.icon));
function navigate() {
  const section = ['#network', '#drill', '#decision'].includes(location.hash) ? location.hash : '#network';
  all('main section').forEach(node => node.hidden = '#' + node.id !== section);
  all('nav a').forEach(link => {
    if (link.hash === section) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  const target = networkTarget();
  if (target) target.scrollIntoView();
  else window.scrollTo(0, 0);
}
function networkTarget() {
  return ['#recovery-test','#policy-test'].includes(location.hash) ? el(location.hash.slice(1)) : null;
}
window.addEventListener('hashchange', navigate);
navigate();

function errorMessage(id, error) {
  text(id, error?.message || '');
  show(id, !!error);
}

async function api(path, data) {
  const controller = new AbortController();
  const timeout = {live:120000, recover:120000, policy:180000};
  const timer = setTimeout(() => controller.abort(), timeout[path] || 45000);
  try {
    const options = {signal:controller.signal, cache:'no-store'};
    if (data) {
      if (!state?.token) throw new Error('Refresh the network to reconnect to the Rust console.');
      options.method = 'POST';
      options.headers = {'Content-Type':'application/json', 'X-Run-Key':state.token};
      options.body = JSON.stringify(data);
    }
    const response = await fetch('/api/' + path, options);
    const answer = await response.json().catch(() => null);
    if (!response.ok || !answer || answer.error) {
      throw new Error(answer?.error || `Could not read the console response (HTTP ${response.status}).`);
    }
    return answer;
  } catch (error) {
    if (path === 'policy' && (error.name === 'AbortError' || error instanceof TypeError)) {
      throw new Error('No permission test result arrived. The run may still be active. Check the local grants before retrying.');
    }
    if (path === 'recover' && (error.name === 'AbortError' || error instanceof TypeError)) {
      throw new Error('No recovery result arrived. The new release may have completed. Check the console before starting another case.');
    }
    if (path === 'live' && (error.name === 'AbortError' || error instanceof TypeError)) {
      throw new Error('No confirmation arrived from the chain. Refresh the network and check the saved case before retrying.');
    }
    if (error.name === 'AbortError') throw new Error('The Rust console timed out. Check its status and retry.');
    if (error instanceof TypeError) throw new Error('Cannot reach the Rust console. Check the local server and retry.');
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

function controls() {
  const busy = refreshing || running || verifying || !!liveAction;
  all('[data-refresh]').forEach(button => button.disabled = busy);
  all('[data-run]').forEach(button => {
    button.disabled = busy || !state?.token;
    button.innerHTML = icon(running ? 'clock-3' : button.closest('#network') ? 'flask-conical' : 'play') +
      (running ? 'Running drill…' : drill ? 'Run again' : 'Run dispute drill');
  });
  const canRun = state?.applet.can_run === true && !!state.token && !busy;
  const canRecover = state?.applet.can_recover === true && !!state.token;
  el('policy').disabled = !canRun || reading;
  el('policy').innerHTML = liveAction === 'policy' ? icon('clock-3') + 'Testing permissions…' : icon('play') + 'Run live permission tests';
  if (liveAction !== 'policy') {
    show('policy-progress',state?.applet.can_run !== true && !refreshing);
    text('policy-progress','Live tests are unavailable. Check the local network and refresh.');
  }
  el('recover').disabled = !canRecover || busy || reading;
  el('recover').innerHTML = liveAction === 'recover' ? icon('clock-3') + 'Testing recovery…' : icon('play') + 'Test recovery via second Sentinel';
  if (liveAction !== 'recover') {
    show('recovery-progress', !canRecover && !refreshing);
    text('recovery-progress', canRecover ? '' : 'Recovery needs two configured local Sentinels and an audit wallet. Check the network and refresh.');
  }
  el('release').disabled = !canRun;
  el('reread').disabled = !canRun || !state?.applet.local_release;
  el('release').innerHTML = liveAction === 'release' ? icon('clock-3') + 'Releasing…' : icon('send') + 'Release test invoice';
  el('reread').innerHTML = liveAction === 'reread' ? icon('clock-3') + 'Reading…' : icon('rotate-cw') + 'Read again via Sentinel';
  const ready = imported.length || el('records').value.trim();
  show('verify-actions', ready || reading || verifying);
  el('verify').disabled = !ready || !state?.token || busy || reading;
  el('verify').innerHTML = icon('shield-check') + (verifying ? 'Verifying…' : 'Verify reports');
  for (const id of ['records', 'paste', 'select-files', 'clear-reports', 'files']) {
    el(id).disabled = verifying || !!liveAction;
  }
}

function completeReceipt(release) {
  const receipt = release?.receipt;
  return !!(receipt?.case_id && receipt.txn_id && receipt.block_height != null);
}

function receiptBlock(receipt) {
  return `<div class="chain-receipt">
    <div><small>Case</small><code>${escapeHTML(receipt.case_id)}</code></div>
    <div><small>Block</small><code>${escapeHTML(receipt.block_height)}</code></div>
    <div><small>Transaction</small><code class="txn">${escapeHTML(receipt.txn_id)}</code></div>
    </div>`;
}

function renderApplet(applet) {
  const release = applet.local_release;
  const receipt = completeReceipt(release) ? release.receipt : null;
  const fresh = receipt && ['release','reread'].includes(liveSource);
  const status = liveSource === 'release' ? 'Released' : 'Read via Sentinel';
  const older = liveSource === 'previous' ? 'Previous result' : 'Saved evidence';
  html('release-status', !receipt ? tag('No receipt') : fresh
    ? tag(status,'good','circle-check') : tag(older,'','history'));
  let note = applet.info || (receipt ? 'Saved local evidence.' : 'No saved receipt for this applet.');
  if (liveSource === 'previous') note = 'This receipt predates the last attempt.';
  if (fresh) {
    note = liveSource === 'release' ? 'New test release recorded on the local chain.' :
      'Sentinel returned the same case, transaction and block. No new release was submitted.';
  }
  if (applet.can_run !== true) note += ' Live controls are unavailable. Check the local network and refresh.';
  const proof = receipt ? receiptBlock(receipt) : '';
  html('applet', `${proof}<div class="chain-info">
    <p>${escapeHTML(note)}</p>
    ${release ? json('View local release JSON',release)
      : details('Applet details',fields([['Wasm digest',applet.digest || 'Unavailable']]))}
  </div>`);
}

async function live(action) {
  if (el(action).disabled || state?.applet.can_run !== true || liveAction) return;
  const previous = state.applet.local_release;
  if (action === 'reread' && !previous) return;
  liveAction = action;
  controls();
  errorMessage('live-error',null);
  show('live-progress',true);
  text('live-progress',action === 'release'
    ? 'Submitting the test case and waiting for a local chain receipt. This can take up to two minutes.'
    : 'Reading the saved case through Sentinel and checking the transaction and block…');
  try {
    const release = await api('live',{action});
    if (!completeReceipt(release) || !release.digest || !release.contract) {
      throw new Error('Incomplete chain receipt. Refresh the network to check the current case.');
    }
    if (state.applet.digest && release.digest !== state.applet.digest) {
      throw new Error('The applet digest changed. Refresh the network before checking this receipt.');
    }
    if (action === 'reread' && (previous.contract !== release.contract ||
      ['txn_id','case_id','block_height'].some(key => previous.receipt?.[key] !== release.receipt[key]))) {
      throw new Error('Sentinel returned a different contract, case, transaction or block. The previous result is shown below.');
    }
    state.applet.local_release = release;
    liveSource = action;
    renderApplet(state.applet);
    renderVerification(null);
  } catch (error) {
    if (previous) {
      liveSource = 'previous';
      renderApplet(state.applet);
      renderEvidence();
    }
    errorMessage('live-error',error);
  } finally {
    liveAction = '';
    show('live-progress',false);
    controls();
  }
}
el('release').onclick = () => live('release');
el('reread').onclick = () => live('reread');

function renderRecovery(report, saved = false) {
  if (!completeReceipt(report) || report.receipt.case_id !== report.case_id || !report.contract ||
      !report.primary || !report.standby || report.primary === report.standby || !report.auditor ||
      typeof report.deleted !== 'boolean' || typeof report.recovered !== 'boolean' ||
      !Number.isFinite(report.elapsed_ms) || report.elapsed_ms < 0 || !report.proof ||
      (report.recovered && report.proof.original_sha256 !== report.proof.restored_sha256)) {
    throw new Error('Incomplete or inconsistent recovery evidence. Check the two Sentinel endpoints and the test case.');
  }
  const {primary, standby, deleted, recovered, receipt, elapsed_ms} = report;
  const passed = deleted && recovered;
  const time = elapsed_ms < 1000 ? `${elapsed_ms} ms` : `${(elapsed_ms / 1000).toFixed(2)} s`;
  const label = (saved ? 'Saved · ' : '') + (passed ? `Recovered · ${time}` : 'Incomplete');
  html('recovery-status',tag(label,passed ? saved ? '' : 'good' : 'warn',saved ? 'history' : passed ? 'check-check' : 'triangle-alert'));
  const fingerprint = hash => hash ? `<code class="fingerprint">SHA-256 · ${escapeHTML(hash)}</code>` : '';
  html('primary-result',`<code>${escapeHTML(primary)}</code>${deleted
    ? tag('Temporary file deleted','','check') : tag('Deletion unconfirmed','warn')}
    ${fingerprint(report.proof.original_sha256)}`);
  html('standby-result',`<code>${escapeHTML(standby)}</code>${recovered
    ? tag('Identical receipt','good','shield-check') : tag('No match','bad','shield-x')}
    ${fingerprint(report.proof.restored_sha256)}`);
  html('recovery-result',`${receiptBlock(receipt)}
    <div class="notice ${passed ? 'good' : 'warn'}"><div>${passed
      ? '<b>The self-run SDK recovered it too.</b> A buyer who needs evidence outside the processor’s control still needs an independent operator.'
      : 'This run did not demonstrate recovery of an identical receipt after deleting the temporary file. Inspect the evidence below.'}</div></div>
    ${details('Inspect recovery proof',fields([['Contract',report.contract],['Audit wallet',report.auditor],
      ['Read ticket',report.read_ticket],['Elapsed',`${elapsed_ms} ms`]]) +
      `<pre>${escapeHTML(JSON.stringify(report.proof,null,2))}</pre>`)}`);
  show('recovery-links',true);
  recoveryReport = report;
  recoverySaved = saved;
}

function clearRecovery() {
  recoveryReport = null;
  recoverySaved = false;
  show('recovery-links',false);
  for (const id of ['primary-result','standby-result','recovery-result','recovery-status']) html(id,'');
}

async function recover() {
  if (el('recover').disabled || state?.applet.can_recover !== true || liveAction) return;
  const previous = recoveryReport;
  liveAction = 'recover';
  clearRecovery();
  controls();
  renderEvidence();
  errorMessage('recovery-error',null);
  html('recovery-status',tag('In progress','','clock-3'));
  show('recovery-progress',true);
  text('recovery-progress','Testing a new release and recovery through the second Sentinel. Allow up to two minutes.');
  try {
    renderRecovery(await api('recover',{}));
  } catch (error) {
    if (previous) renderRecovery(previous,true);
    else html('recovery-status',tag('Unconfirmed','warn','triangle-alert'));
    errorMessage('recovery-error',error);
  } finally {
    liveAction = '';
    controls();
    renderEvidence();
  }
}
el('recover').onclick = recover;

function renderPolicy(report, saved = false) {
  const {tests, checked_at_ms, digest, contract} = report;
  const checked = new Date(checked_at_ms);
  if (!Array.isArray(tests) || tests.length === 0 || !contract || !digest ||
      !Number.isFinite(checked_at_ms) || !Number.isFinite(checked.getTime()) ||
      tests.some(test => !test?.name || typeof test.allowed !== 'boolean' || !test.release || !test.query)) {
    throw new Error('The permission report is incomplete. Check the local console for transaction details.');
  }
  const allowed = tests.filter(test => test.allowed).length;
  html('policy-status',saved ? tag('Saved results','','history') : tag('Live run complete','good','check-check'));
  const rows = tests.map(test => {
    const {release, query} = test;
    const meta = fields([['Expected',test.expected], ['Release ticket',release.txn_ticket],
      ['Release status',release.status], ['Query ticket',query.txn_ticket], ['Query status',query.status]]);
    return `<details class="permission">
      <summary><span>${escapeHTML(test.name)}</span>
        <span class="txn-status">${escapeHTML(release.status || 'Status unavailable')}</span>
        ${test.allowed ? tag('Allowed','good','check') : tag('Denied','','ban')}${icon('chevron-down')}
      </summary>
      ${meta}
      <pre>${escapeHTML(JSON.stringify({release,query},null,2))}</pre>
    </details>`;
  }).join('');
  html('policy-result',`<div class="policy-summary">
    <time datetime="${checked.toISOString()}">${escapeHTML(checked.toLocaleString())}</time>
    <b>${allowed} allowed · ${tests.length - allowed} denied</b></div>${rows}`);
  policyReport = report;
  show('export-policy',true);
}

function clearPolicy() {
  policyReport = null;
  show('export-policy',false);
  html('policy-status','');
  html('policy-result','');
}

async function runPolicy() {
  if (el('policy').disabled || state?.applet.can_run !== true || liveAction) return;
  const previous = policyReport;
  liveAction = 'policy';
  clearPolicy();
  controls();
  errorMessage('policy-error',null);
  html('policy-status',tag('In progress','','clock-3'));
  show('policy-progress',true);
  text('policy-progress','Testing permissions on the local chain. Other live actions are paused until the run finishes.');
  try {
    const result = await api('policy',{});
    if (state.applet.digest && result.digest !== state.applet.digest) {
      throw new Error('The applet digest changed. Refresh the network to review the new deployment.');
    }
    renderPolicy(result);
  } catch (error) {
    if (previous) renderPolicy(previous,true);
    else html('policy-status',tag('Unconfirmed','warn','triangle-alert'));
    errorMessage('policy-error',error);
  } finally {
    liveAction = '';
    controls();
  }
}
el('policy').onclick = runPolicy;
el('export-policy').onclick = () => downloadReport('permission-tests',policyReport?.checked_at_ms,policyReport);

function savedRuns(applet) {
  clearRecovery();
  clearPolicy();
  errorMessage('policy-error',null);
  errorMessage('recovery-error',null);
  try {
    if (applet.saved_recovery) renderRecovery(applet.saved_recovery,true);
  } catch (error) {
    errorMessage('recovery-error',error);
  }
  try {
    if (applet.policy_run) renderPolicy(applet.policy_run,true);
  } catch (error) {
    errorMessage('policy-error',error);
  }
}

function renderNetwork({network, applet, operators}) {
  const nodes = network.nodes;
  const validators = nodes.filter(n => n.role === 'validator');
  const ready = list => list.filter(n => n.ready).length;
  text('ready', validators.length ? ratio(ready(validators), validators.length) : '—');
  text('admins', '1');
  const roles = {validator:'Validators', senate:'Senate', idempod:'Idempods', sentinel:'Sentinels'};
  const totals = Object.entries(roles).map(([role,label]) => {
    const subset = nodes.filter(node => node.role === role);
    return `<div><strong>${subset.length ? ratio(ready(subset),subset.length) : '—'}</strong>${label}</div>`;
  }).join('');
  const nodeList = nodes.map(node => `<div class="line"><code>${escapeHTML(node.name)}</code>
    ${node.ready ? tag('Ready','good') : tag('Not ready','warn')}</div>`).join('');
  const observed = new Date(network.observed * 1000);
  html('local', `
    <div class="line"><b>Multipass · ${escapeHTML(network.vm || 'Local VM')}</b>
      ${network.online ? tag('Online','good','circle-check') : tag('Offline','warn','power-off')}</div>
    <p class="meta">${escapeHTML([network.host,network.disk,network.observed && 'Checked ' + observed.toLocaleTimeString()].filter(Boolean).join(' · '))}</p>
    ${network.error ? `<div class="notice warn">${escapeHTML(network.error)}</div>` : ''}
    ${nodes.length ? `<div class="group">${totals}</div>
      ${details(`Node readiness (${ready(nodes)} of ${nodes.length})`,nodeList)}` : '<p class="meta">No node readiness data available.</p>'}
    <p class="meta">One administrator controls this VM and all its local nodes.</p>`);
  liveSource = 'saved';
  renderApplet(applet);
  savedRuns(applet);
  const pins = operators.map(item => `<div class="row"><div><b>${escapeHTML(item.name)}</b>
    ${fields([['Public key',item.public_key],['Sentinel',item.sentinel]])}</div></div>`).join('');
  html('pins', pins ? fields([['Operator case',applet.case_id],['Contract',applet.contract]]) +
    details(`Pinned operator keys (${operators.length})`,pins)
    : '<div class="notice warn">No operator keys pinned. Configure public keys at console startup to verify signed reports.</div>');
}

async function refresh() {
  if (refreshing || running || verifying || liveAction) return;
  refreshing = true;
  controls();
  show('connection',false);
  errorMessage('live-error',null);
  try {
    const next = await api('state');
    if (!next.token || !Array.isArray(next.network?.nodes) || !next.applet || !Array.isArray(next.operators)) {
      throw new Error('Incomplete network response from the Rust console.');
    }
    renderNetwork(next);
    state = next;
  } catch (error) {
    savedRuns({saved_recovery:recoveryReport, policy_run:policyReport});
    state = null;
    text('connection-error',error.message);
    show('connection',true);
    text('ready','—');
    text('admins','—');
    text('local','Network diagnostics unavailable.');
    text('release-status','');
    text('applet','Applet status unavailable.');
    text('pins','');
  } finally {
    refreshing = false;
    renderVerification(null);
    controls();
  }
}
all('[data-refresh]').forEach(button => button.addEventListener('click',refresh));

function renderVerification(result) {
  verification = result;
  const matched = result?.matched === true;
  text('agreement',result ? matched ? 'Matched' : 'Unconfirmed' : 'Unverified');
  el('agreement').classList.toggle('positive',matched);
  html('report-status', !result ? tag('Unverified') :
    matched ? tag('Matched','good','check-check') : tag('Unconfirmed','warn'));
  html('verification',result ? `
    <div class="notice ${matched ? 'good' : 'warn'}"><div>
      <b>${escapeHTML(result.count)} of ${escapeHTML(result.required)} required</b><br>
      ${escapeHTML(result.message)}</div></div>
    ${result.results.map(row => `<div class="row">
      <div><b>${escapeHTML(row.name)}</b><p>${escapeHTML(row.reason)}</p></div>
      ${row.valid ? tag('Valid','good') : tag('Rejected','bad')}</div>`).join('')}
    ${result.receipt ? json('View signed receipt',result.receipt) : ''}` : '');
  renderEvidence();
}

function envelopes(value) {
  const list = Array.isArray(value) ? value : Array.isArray(value?.records) ? value.records : [value];
  if (!list.length || list.some(record => !record || typeof record !== 'object' || Array.isArray(record))) {
    throw new Error('Provide a signed JSON object or a non-empty array of signed reports.');
  }
  return list;
}

function parse(source, label) {
  try { return envelopes(JSON.parse(source)); }
  catch (error) {
    if (error instanceof SyntaxError) throw new Error(`${label} is not valid JSON. Check the report and try again.`);
    throw error;
  }
}

async function addFiles(files) {
  if (!files.length || verifying || reading || liveAction) return;
  const index = ++readIndex;
  reading = true;
  renderVerification(null);
  errorMessage('verify-error',null);
  controls();
  try {
    const batch = [];
    for (const file of files) {
      if (file.size > 2 * 1024 * 1024) throw new Error(`${file.name} exceeds 2 MB. Select a smaller JSON file.`);
      batch.push(...parse(await file.text(),file.name));
    }
    if (index === readIndex) {
      imported.push(...batch);
      text('file-count', `${imported.length} signed report${imported.length === 1 ? '' : 's'} loaded from files.`);
    }
  } catch (error) {
    if (index === readIndex) errorMessage('verify-error',error);
  } finally {
    reading = false;
    controls();
  }
}

el('select-files').onclick = () => el('files').click();
el('files').onchange = event => {
  addFiles([...event.target.files]);
  event.target.value = '';
};
el('drop').ondragover = event => {
  event.preventDefault();
  el('drop').classList.add('dragging');
};
el('drop').ondragleave = () => el('drop').classList.remove('dragging');
el('drop').ondrop = event => {
  event.preventDefault();
  el('drop').classList.remove('dragging');
  addFiles([...event.dataTransfer.files]);
};
function pasteMode(open) {
  show('records',open);
  el('paste').setAttribute('aria-expanded',String(open));
  text('paste',open ? 'Hide JSON' : 'Paste JSON');
  if (open) el('records').focus();
}
el('paste').onclick = () => pasteMode(el('records').hidden);
el('records').oninput = () => {
  errorMessage('verify-error',null);
  renderVerification(null);
  controls();
};
el('clear-reports').onclick = () => {
  readIndex++;
  imported = [];
  el('records').value = '';
  text('file-count','Drop JSON files here or select them below.');
  errorMessage('verify-error',null);
  renderVerification(null);
  pasteMode(false);
  controls();
};
el('verify-form').onsubmit = async event => {
  event.preventDefault();
  if (el('verify').disabled) return;
  verifying = true;
  controls();
  renderVerification(null);
  errorMessage('verify-error',null);
  try {
    const raw = el('records').value.trim();
    const records = imported.concat(raw ? parse(raw,'Pasted report') : []);
    const result = await api('verify',{records});
    if (!Array.isArray(result.results) || typeof result.matched !== 'boolean') throw new Error('Invalid verification response.');
    renderVerification(result);
  } catch (error) {
    renderVerification(null);
    errorMessage('verify-error',error);
  } finally {
    verifying = false;
    controls();
  }
};

function renderDrill(result) {
  const {tests, copies, receipt, recovered} = result;
  text('allows',ratio(tests.filter(item => item.allowed).length,tests.length));
  text('survived',ratio(copies.filter(item => item.available && item.valid).length,copies.length));
  text('recovery',recovered ? 'Recovered' : 'Failed');
  el('recovery').className = 'word ' + (recovered ? 'positive' : 'negative');
  html('tests',tests.map(item => `<div class="row">
    <div><b>${escapeHTML(item.name)}</b>
      <p>${escapeHTML(item.checks)} check${item.checks === 1 ? '' : 's'}${item.reason ? ' · ' + escapeHTML(item.reason) : ''}</p>
      ${item.replay_blocked == null ? '' : `<p>${item.replay_blocked ? tag('Replay blocked','good','shield-check') : tag('Replay allowed','bad','triangle-alert')}</p>`}
      ${item.receipt ? json('View authorization receipt',item.receipt) : ''}</div>
    ${item.allowed ? tag('Allowed','good','check') : tag('Denied','','ban')}</div>`).join(''));
  html('copies',copies.map(item => `<div class="row">
    <div><b>${escapeHTML(item.name)}</b><p>${escapeHTML(item.detail)}</p></div>
    ${!item.available ? tag('Missing','warn','triangle-alert') :
      item.valid ? tag('Valid','good','shield-check') : tag('Invalid','bad','shield-x')}</div>`).join('') +
    `<div class="notice ${recovered ? 'good' : 'bad'}">${recovered
      ? 'The remaining valid copy preserved the release record. A single administrator still controls all three copies.'
      : 'Recovery failed. Inspect the signed copies and the original receipt in the exported JSON.'}</div>`);
  html('proof', `<div class="heading">
      <h2>${icon('receipt-text')}Case evidence</h2>${tag('Local test')}</div>
    ${fields([['Run',result.id],['Case',receipt?.case_id],['Transaction',receipt?.txn_id],
      ['Policy',receipt?.policy],['Wasm digest',result.digest]])}
    ${receipt ? json('View receipt JSON',receipt) : ''}
    ${result.report ? json('Inspect drill report',result.report) : ''}`);
  show('proof',true);
  show('export',true);
}

async function runDrill() {
  if (running || refreshing || verifying || liveAction || !state?.token) return;
  if (location.hash !== '#drill') location.hash = 'drill';
  running = true;
  drill = null;
  controls();
  renderEvidence();
  errorMessage('drill-error',null);
  show('proof',false);
  show('export',false);
  text('allows','—');
  text('survived','—');
  el('recovery').className = 'word';
  text('recovery','Running…');
  html('tests','<div class="prompt">Executing the Wasm applet…</div>');
  html('copies','<div class="prompt">Checking signed copies…</div>');
  try {
    const result = await api('drill',{});
    if (!Array.isArray(result.tests) || !Array.isArray(result.copies) || typeof result.recovered !== 'boolean') {
      throw new Error('The console returned an incomplete drill report.');
    }
    renderDrill(result);
    drill = result;
  } catch (error) {
    errorMessage('drill-error',error);
    text('recovery','Unavailable');
    text('allows','—');
    text('survived','—');
    html('tests','<div class="prompt">Run again to inspect the release decisions.</div>');
    html('copies','<div class="prompt">No completed recovery test.</div>');
  } finally {
    running = false;
    controls();
    renderEvidence();
  }
}

all('[data-run]').forEach(button => button.addEventListener('click',runDrill));
function downloadReport(prefix, id, report) {
  if (!report) return;
  const file = new Blob([JSON.stringify(report,null,2)],{type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(file);
  a.download = `writ-${prefix}-${String(id).replace(/[^\w-]/g,'_')}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href),30000);
}
el('export').onclick = () => downloadReport('local-drill',drill?.id,drill);
el('export-recovery').onclick = () => downloadReport('sentinel-recovery',recoveryReport?.case_id,recoveryReport);

function renderEvidence() {
  const local = state ? 'One administrator controls the local network.' : 'Local network status is unavailable.';
  const release = state?.applet.local_release;
  const source = {saved:'Saved local evidence',release:'Local release',reread:'Sentinel readback',previous:'Previous receipt'};
  const chain = completeReceipt(release)
    ? `${source[liveSource]} for case ${release.receipt.case_id} identifies block ${release.receipt.block_height}.`
    : '';
  const copies = drill?.copies || [];
  const valid = copies.filter(c => c.available && c.valid).length;
  const recovery = drill
    ? `The local drill ${drill.recovered ? 'recovered the receipt' : 'failed to recover the receipt'} with ${valid} of ${copies.length} copies valid.`
    : running ? 'Recovery test in progress.' : 'The recovery drill has not run.';
  const signed = verification?.matched
    ? `${verification.count} matching operator reports passed verification. Their signatures alone cannot establish separate control.`
    : 'No matching set of external operator reports has been verified.';
  const second = recoveryReport?.deleted && recoveryReport?.recovered
    ? `${recoverySaved ? 'A saved recovery test shows that a' : 'A'} second local Sentinel returned the same receipt for case ${recoveryReport.case_id} after the file was deleted. Both endpoints share an administrator.`
    : '';
  text('evidence',[local,chain,second,recovery,signed].filter(Boolean).join(' '));
}

function costs() {
  const inputs = ['own-cost','retained-cost','quote'].map(el);
  const [own,remaining,quote] = inputs.map(input => input.valueAsNumber);
  let fee = null;
  let title = 'Break-even service fee';
  let description = 'Subtract the work you retain from the cost of operating it yourself. Enter your estimates to see the result.';
  if (inputs.some(input => !input.validity.valid)) {
    description = 'Use a nonnegative annual amount in each field.';
  } else if (Number.isFinite(own) && Number.isFinite(remaining)) {
    fee = Math.round((own - remaining) * 100) / 100;
    title = fee < 0 ? 'No fee would break even' : `Break-even fee · ${money.format(fee)} per year`;
    if (Number.isFinite(quote)) {
      const delta = Math.round((fee - quote) * 100) / 100;
      description = delta === 0 ? 'Both options cost the same at this quote.'
        : `${delta > 0 ? 'The service' : 'Running it yourself'} would save ${money.format(Math.abs(delta))} per year at this quote.`;
    } else {
      description = fee > 0 ? 'A lower quote saves money if the service meets the same operating requirements.'
        : 'Your retained work alone costs at least as much as running it yourself.';
    }
  }
  text('threshold',title);
  text('savings',description);
  return {fee,quote};
}

function decide() {
  const selected = name => document.querySelector(`input[name="${name}"]:checked`).value;
  const self = selected('self');
  const provider = selected('provider');
  const {fee,quote} = costs();
  let label, detail;
  if (provider !== 'yes') {
    label = self === 'yes' ? 'Keep the SDK for now' :
      provider === 'no' ? 'Neither path has demonstrated recovery' : 'Require proof before paying';
    detail = self === 'yes'
      ? 'Your team can already operate the network. Require the service to pass the same recovery test before comparing fees.'
      : 'Ask Weilliptic to recover a signed receipt from a separately controlled operator while the first is unavailable.';
  } else if (self === 'no') {
    label = 'Consider paying for independent operations';
    detail = 'The service supplies a capability your team lacks. Compare the quote with the cost of adding operators, staffing support and testing recovery.';
  } else if (self === 'unknown') {
    label = 'Test your own recovery process';
    detail = 'Have your team repeat the same outage across organizations. That establishes which work a service would actually replace.';
  } else if (fee !== null && (fee <= 0 || (Number.isFinite(quote) && quote >= fee))) {
    label = 'Keep operating with the SDK';
    detail = 'Both options meet the operating requirement. The service has no annual cost advantage at the amounts entered.';
  } else if (fee !== null && Number.isFinite(quote)) {
    label = 'The service lowers annual cost';
    detail = 'Both options meet the operating requirement. The quote is below the cost of the work the service replaces.';
  } else {
    label = 'Compare the fee with the work it replaces';
    detail = 'Both teams can recover independent evidence. Pay only if avoided operating costs or a stronger contractual commitment justify the fee.';
  }
  text('decision-label',label);
  text('decision-detail',detail);
}

all('#decision input').forEach(input => input.addEventListener('input',decide));
decide();
renderEvidence();
const initialTarget = networkTarget();
refresh().then(() => {
  if (initialTarget && networkTarget() === initialTarget) initialTarget.scrollIntoView();
});
