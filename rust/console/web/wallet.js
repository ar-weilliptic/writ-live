'use strict';
// Read only. No account connection, signing or persistent storage.
const elem = id => document.getElementById(id);
let sentinel;
elem('settings').onclick = async () => {
  sentinel = null;
  elem('settings').disabled = true;
  elem('lookup').disabled = true;
  elem('pods').replaceChildren();
  elem('status').textContent = '';
  elem('origin').textContent = 'Reading network settings…';
  try {
    if (!window.WeilWallet?.request) {
      elem('origin').textContent = 'WAuth is unavailable here. Check the extension and reload in Chrome.';
      return;
    }
    const settings = await window.WeilWallet.request({method:'wallet_getSettings'});
    const url = new URL(settings.sentinelEndpoint);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash || url.pathname !== '/') {
      elem('origin').textContent = 'Select a plain HTTPS Sentinel origin in WAuth to check its membership.';
      return;
    }
    sentinel = url.origin;
    elem('origin').textContent = sentinel;
    elem('lookup').disabled = false;
  } catch {
    elem('origin').textContent = 'WAuth did not return an HTTPS Sentinel. Check the selected network and wallet lock state.';
  } finally {
    elem('settings').disabled = false;
  }
};
elem('lookup').onclick = async () => {
  if (!sentinel) return;
  elem('lookup').disabled = true;
  elem('settings').disabled = true;
  elem('pods').replaceChildren();
  elem('status').textContent = 'Checking Sentinel…';
  try {
    const response = await fetch(sentinel + '/rest', {
      method:'POST',credentials:'omit',referrerPolicy:'no-referrer',cache:'no-store',redirect:'error',
      headers:{'Content-Type':'application/json'},signal:AbortSignal.timeout(12000),
      body:JSON.stringify({request_id:'987654321',category:'ClusterManagement',request_type:'GetPodInfo'})
    });
    if (!response.ok) throw new Error();
    const pods = (await response.json()).result.podDetails;
    if (!Array.isArray(pods) || !pods.length || !pods.every(p=>typeof p.podId==='string' && Array.isArray(p.activeNodes))) throw new Error();
    elem('status').textContent = 'Sentinel responded at ' + new Date().toLocaleTimeString();
    for (const pod of pods) {
      const line = document.createElement('div');
      line.className = 'row';
      const id = document.createElement('code');
      id.textContent = pod.podId;
      const count = document.createElement('b');
      count.textContent = pod.activeNodes.length + ' active';
      line.append(id,count);
      elem('pods').append(line);
    }
  } catch {
    elem('status').textContent = 'No membership result. Check network reachability and whether Sentinel allows browser requests from this origin.';
  } finally {
    elem('settings').disabled = false;
    elem('lookup').disabled = false;
  }
};
