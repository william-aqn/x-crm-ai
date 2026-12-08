'use strict';
(() => {
  const el = id => document.getElementById(id);
  const strings = JSON.parse(el('ui-messages').textContent);
  const t = key => strings['invite.' + key];
  const sessionKey = 'xcrm.materials.ticket';
  const fresh = location.hash.slice(1);
  if (fresh) { sessionStorage.setItem(sessionKey, fresh); history.replaceState(null, '', location.pathname + location.search); }
  let token = sessionStorage.getItem(sessionKey);
  let row, busy = false, typed = false;
  const root = '/paseo/materials/';
  async function api(path, body, file) {
    const headers = {Authorization: 'Review ' + token};
    if (file) Object.assign(headers, {'Content-Type':'application/octet-stream', 'X-Filename':encodeURIComponent(file.name),
                                      'X-Review-Revision':String(row.revision)});
    else if (body) headers['Content-Type'] = 'application/json';
    const response = await fetch(root + path, {method:body || file ? 'POST' : 'GET', headers, credentials:'omit',
      redirect:'error', body:file || (body ? JSON.stringify(body) : undefined)});
    const result = await response.json();
    if (!response.ok) throw Error(t(result.detail) || t('problem'));
    return result;
  }
  function render(next, reset = false) {
    row = next;
    const draft = row.state === 'draft';
    if (reset || !typed || !draft) {
      el('message').value = row.message;
      el('phone').value = row.phone ? '+' + row.phone : '';
      el('channel').replaceChildren(...row.channels.map(c => new Option(c === 'telegram' ? 'Telegram' : 'MAX', c)));
      if (row.channel && !row.channels.includes(row.channel) && !draft) el('channel').add(new Option(row.channel, row.channel));
      if (row.channel) el('channel').value = row.channel;
    }
    el('customer').textContent = row.customer || '';
    el('help').textContent = draft ? (!row.sms_ready ? t('sms_unavailable') : !row.channels.length ? t('bot_unavailable') : t('help')) : '';
    el('editor-fields').disabled = busy || !draft;
    el('file-list').replaceChildren(...row.files.map(file => {
      const li = document.createElement('li');
      li.append(file.name);
      if (draft) {
        const button = document.createElement('button');
        button.type = 'button'; button.textContent = t('remove'); button.disabled = busy;
        button.onclick = () => run(() => api('remove', {id:file.id, revision:row.revision}));
        li.append(button);
      }
      return li;
    }));
    el('send').hidden = !draft;
    el('send').disabled = busy || !draft || !row.sms_ready || !row.channels.length;
    el('status').textContent = t('state_' + row.state) || '';
    el('cancel').hidden = !['waiting', 'sms_unknown', 'delivery_failed', 'queued'].includes(row.state);
    el('retry').hidden = !['sms_failed', 'delivery_failed'].includes(row.state);
    el('retry').textContent = row.state === 'sms_failed' ? t('edit') : t('retry');
    el('new').hidden = row.kind !== 'client' || draft || ['sms_sending','queued','delivering'].includes(row.state);
    for (const id of ['retry','cancel','new']) el(id).disabled = busy;
  }
  async function run(action, reset = false) {
    if (busy) return;
    busy = true; el('error').textContent = '';
    if (row) render(row);
    try {
      const next = await action();
      if (next.ticket) { token = next.ticket; sessionStorage.setItem(sessionKey, token); }
      if (reset) typed = false;
      render(next, reset);
    } catch (error) {
      el('error').textContent = error.message;
      try { render(await api('review')); } catch {}
    } finally { busy = false; if (row) render(row); }
  }
  el('form').oninput = () => { typed = true; };
  el('files').onchange = () => {
    const chosen = Array.from(el('files').files); el('files').value = '';
    if (!chosen.length) return;
    void run(async () => {
      if (chosen.length + row.files.length > 5 || chosen.some(f => !f.size || f.size > 8388608)) throw Error(t('file_help'));
      for (const f of chosen) row = await api('file', null, f);
      return row;
    });
  };
  el('form').onsubmit = event => {
    event.preventDefault();
    const input = {revision:row.revision, message:el('message').value, phone:el('phone').value, channel:el('channel').value};
    void run(() => api('send', input));
  };
  for (const id of ['retry','cancel','new']) el(id).onclick = () => {
    const action = id === 'retry' && row.state === 'sms_failed' ? 'edit' : id;
    void run(() => api(action, {revision:row.revision}), true);
  };
  if (!/^[\w-]{43}$/.test(token || '')) { el('error').textContent = t('review_expired'); return; }
  void run(() => api('review'), true);
  setInterval(() => {
    if (!document.hidden && row && ['sms_sending','waiting','sms_unknown','queued','delivering'].includes(row.state)) {
      void run(() => api('review'));
    }
  }, 5000);
})();
