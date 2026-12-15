'use strict';
(() => {
  const cards = document.getElementById('work-accounts');
  const dialog = document.getElementById('account-login');
  const form = document.getElementById('account-form');
  const message = document.getElementById('account-message');
  const status = document.getElementById('accounts-status');
  const platforms = {telegram: 'Telegram', max: 'MAX'};
  const active = new Set(['starting', 'code', 'password', 'qr', 'checking', 'activating']);
  const label = (key, values) => tr(`accounts.${key}`, values);
  let rows = {}, selected = null, following = null, rendered = '', cardState = '';
  let posting = false, polling = false, generation = 0;

  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function button(text, fn, cls) {
    const el = node('button', text, cls);
    el.type = 'button';
    el.onclick = fn;
    return el;
  }
  function field(key, type, required, max, initial = '') {
    const wrap = node('label', label(key));
    const input = node('input');
    input.name = key; input.type = type; input.required = required; input.maxLength = max;
    input.autocomplete = key === 'code' ? 'one-time-code' : 'off';
    if (key === 'code' || key === 'api_id') input.inputMode = 'numeric';
    input.value = initial;
    wrap.append(input); form.append(wrap);
    return input;
  }
  function drawCards() {
    const key = JSON.stringify(rows);
    if (key === cardState) return;
    cardState = key;
    cards.replaceChildren();
    for (const [platform, name] of Object.entries(platforms)) {
      const row = rows[platform];
      if (!row) continue;
      const pending = active.has(row.attempt?.phase);
      const card = node('article', '', 'card');
      const state = row.online ? 'online' : row.configured ? 'offline' : 'unconfigured';
      card.append(node('h3', name), node('p', label(state), 'agent-status'));
      if (row.configured) {
        const toggle = node('input');
        toggle.type = 'checkbox';
        toggle.checked = row.guest_replies;
        toggle.disabled = pending;
        toggle.onchange = async () => {
          const enabled = toggle.checked;
          toggle.checked = row.guest_replies;
          toggle.disabled = true;
          try {
            await command(platform, 'guest-replies', {revision:row.revision, guest_revision:row.guest_revision, enabled});
          } finally {
            toggle.disabled = pending;
          }
        };
        const field = node('label');
        field.append(toggle, label('guest_replies'));
        card.append(field);
      }
      if (platform === 'max') {
        card.append(node('p', label('local_max')));
        cards.append(card);
        continue;
      }
      const actions = node('div', '', 'actions');
      actions.append(button(label(pending ? 'resume' : row.configured ? 'reconnect' : 'connect'),
        () => open(platform)));
      if (row.configured && !pending) actions.append(button(label('disconnect'), async () => {
        if (!posting && confirm(label('confirm_disconnect', {platform:name})))
          await command(platform, 'disconnect', {revision:row.revision});
      }, 'quiet danger'));
      card.append(actions); cards.append(card);
    }
  }
  function open(platform) {
    selected = platform;
    const a = rows[platform].attempt;
    following = active.has(a?.phase) ? a.id : null;
    rendered = '';
    document.getElementById('account-login-title').textContent = label('login_title', {platform:platforms[platform]});
    message.textContent = '';
    dialog.showModal();
    drawForm(); refresh();
  }
  function drawForm(qr) {
    if (!selected || !dialog.open) return;
    const platform = selected;
    const row = rows[platform];
    const a = row.attempt;
    if (a && active.has(a.phase)) following = a.id;
    const phase = a && following === a.id ? a.phase : 'setup';
    const key = [platform, phase, row.revision, a?.id, a?.issue].join('/');
    if (key !== rendered) {
      rendered = key;
      form.reset(); form.replaceChildren(); form.onsubmit = null;
      message.textContent = a?.issue && phase !== 'setup' ? label(a.issue) : '';
      const actions = node('div', '', 'actions');
      const submit = text => {const el = node('button', label(text)); el.type = 'submit'; actions.append(el);};
      if (phase === 'setup') {
        if (platform === 'telegram') {
          if (row.configured) form.append(node('p', label('reuse_keys'), 'muted'));
          const link = node('a', label('get_keys'));
          link.href = 'https://my.telegram.org/apps'; link.target = '_blank'; link.rel = 'noopener noreferrer';
          form.append(link);
          field('api_id', 'text', !row.configured, 10);
          field('api_hash', 'password', !row.configured, 32);
          const phone = field('phone', 'tel', true, 16);
          phone.placeholder = '+7…';
        }
        field('chats', 'text', false, 5300, row.chats.join(', '));
        form.append(node('p', label('chats_hint'), 'muted'));
        submit(platform === 'telegram' ? 'request_code' : 'request_qr');
        form.onsubmit = e => {
          e.preventDefault();
          const data = Object.fromEntries(new FormData(form));
          data.chats = data.chats.trim().split(/[\s,;]+/).filter(Boolean);
          if (platform === 'telegram') data.phone = data.phone.replace(/[\s()-]/g, '');
          command(platform, 'start', {...data, revision:row.revision});
        };
      } else if (phase === 'code' || phase === 'password') {
        form.append(node('p', label(phase === 'code' ? 'code_hint' : 'password_hint'), 'muted'));
        const input = field(phase, phase === 'password' ? 'password' : 'text', true, phase === 'code' ? 12 : 256);
        input.focus();
        submit('confirm');
        form.onsubmit = e => {
          e.preventDefault();
          const value = input.value; input.value = '';
          command(platform, phase, {attempt:a.id, value});
        };
      } else if (phase === 'qr') {
        form.append(node('p', label('qr_hint')));
        const img = node('img', '', 'login-qr');
        img.alt = label('qr_alt'); img.hidden = true; form.append(img);
      } else if (phase === 'failed' || phase === 'expired' || phase === 'cancelled') {
        actions.append(button(label('retry'), () => {following = null; rendered = ''; drawForm();}));
      } else {
        form.append(node('p', label(phase)));
      }
      if (active.has(phase) && phase !== 'activating')
        actions.append(button(label('cancel'), () => command(platform, 'cancel', {attempt:a.id}), 'quiet'));
      if (phase === 'connected') actions.append(button(tr('common.close'), () => dialog.close(), 'quiet'));
      form.append(actions);
    }
    if (phase === 'qr' && qr) {
      const img = form.querySelector('img');
      const src = 'data:image/png;base64,' + qr;
      if (img.getAttribute('src') !== src) img.src = src;
      img.hidden = false;
    }
  }
  async function refresh() {
    if (polling || posting || document.hidden || document.getElementById('assistants').hidden) return;
    polling = true;
    const current = generation;
    try {
      const latest = await api('work-accounts');
      if (current !== generation) return;
      rows = latest; drawCards(); drawForm(); status.textContent = '';
      const a = selected && rows[selected].attempt;
      if (dialog.open && a?.phase === 'qr') {
        const challenge = await api('work-accounts/' + selected + '/challenge', {attempt:a.id});
        if (current === generation && selected && rows[selected].attempt?.id === a.id)
          drawForm(challenge.qr);
      }
    } catch (e) {if (current === generation) status.textContent = e.message;}
    finally {polling = false;}
  }
  async function command(platform, action, data) {
    if (posting) return;
    posting = true; generation++;
    form.querySelectorAll('button').forEach(b => b.disabled = true);
    try {
      const row = await api('work-accounts/' + platform + '/' + action, data);
      rows[platform] = row;
      if (selected === platform && action === 'start') following = row.attempt?.id;
      status.textContent = ''; message.textContent = '';
      drawCards(); drawForm();
    } catch (e) {(dialog.open ? message : status).textContent = e.message;}
    finally {posting = false; form.querySelectorAll('button').forEach(b => b.disabled = false); refresh();}
  }
  document.getElementById('account-close').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    generation++; selected = null; following = null; rendered = '';
    form.reset(); form.replaceChildren(); form.onsubmit = null; message.textContent = '';
  });
  document.querySelector('[data-tab="assistants"]').addEventListener('click', refresh);
  document.addEventListener('visibilitychange', refresh);
  setInterval(refresh, 2500);
})();
