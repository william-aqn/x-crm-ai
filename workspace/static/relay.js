'use strict';
(() => {
  const section = document.querySelector('#relay');
  const dialog = document.querySelector('#relay-dialog');
  const form = document.querySelector('#relay-form');
  const fields = document.querySelector('#relay-fields');
  const submit = document.querySelector('#relay-submit');
  const status = document.querySelector('#relay-status');
  let settings, selected, mode;
  const label = key => tr(`relay.${key}`);
  function node(tag, value) {
    const item = document.createElement(tag);
    if (value) item.textContent = value;
    return item;
  }
  function button(key, action) {
    const b = node('button', label(key));
    b.type = 'button';
    b.onclick = action;
    return b;
  }
  function input(key, name, value = '', type = 'text') {
    const box = node('label', label(key));
    const el = node('input');
    el.type = type;
    el.name = name;
    el.value = value;
    el.autocomplete = 'off';
    el.required = type !== 'text' || name !== 'label';
    box.append(el);
    fields.append(box);
    return el;
  }
  function dismiss() {
    form.reset();
    fields.replaceChildren();
    if (dialog.open) dialog.close();
    selected = null;
  }
  function failure(error) {
    const key = 'relay.' + error.message;
    return panelMessages[key] || error.message;
  }
  function begin(slot, action) {
    dismiss();
    selected = slot;
    mode = action;
    document.querySelector('#relay-title').textContent = (slot.label || label('title')) + ' · ' + slot.port;
    document.querySelector('#relay-error').textContent = '';
    submit.hidden = false;
    if (action === 'qr') {
      input('password', 'password', '', 'password');
      fields.append(node('p', label('qr_hint')));
      submit.textContent = label('show_qr');
    } else {
      fields.append(node('p', label('setup_in_paseo')));
      input('name', 'label', slot.label).maxLength = 80;
      const id = input('id', 'server_id', slot.server_id);
      const publicKey = input('key', 'public_key', slot.public_key);
      const paste = input('import', 'offer');
      paste.required = false;
      paste.oninput = () => {
        try {
          const encoded = paste.value.trim().split('#offer=')[1];
          const offer = JSON.parse(atob(encoded.replace(/-/g, '+').replace(/_/g, '/')));
          if (offer.v !== 2 || typeof offer.serverId !== 'string' || typeof offer.daemonPublicKeyB64 !== 'string') return;
          id.value = offer.serverId;
          publicKey.value = offer.daemonPublicKeyB64;
          paste.value = '';
        } catch { /* Partial input stays editable. */ }
      };
      input('protected', 'protected', 'yes', 'checkbox').checked = slot.enabled;
      submit.textContent = label('save');
    }
    dialog.showModal();
  }
  function payload(slot) {
    const {port, revision, label, server_id, public_key, enabled} = slot;
    return {port, revision, label, server_id, public_key, enabled};
  }
  async function write(slot) {
    try {render(await api('relay', payload(slot)));return true;}
    catch (error) {
      if (dialog.open) document.querySelector('#relay-error').textContent = failure(error);
      else status.textContent = failure(error);
      return false;
    }
  }
  function render(data) {
    settings = data;
    if (selected && mode === 'qr' && !data.slots.some(row => row.port === selected.port && row.revision === selected.revision))
      document.querySelector('#relay-error').textContent = label('link_changed');
    status.textContent = label(!data.synchronized ? 'pending' : data.slots.every(row => row.ready) ? 'ready' : 'starting');
    const slots = document.querySelector('#relay-slots');
    slots.replaceChildren();
    for (const slot of data.slots) {
      const card = node('article');
      card.className = 'card';
      card.append(node('h3', slot.label || label('free')), node('p', data.domain + ':' + slot.port),
        node('p', label(slot.enabled ? 'enabled' : 'disabled') + (slot.connections === null ? '' : ' · ' + tr('relay.connections', {count:slot.connections}))));
      const actions = node('div');
      actions.className = 'actions';
      actions.append(button(slot.server_id ? 'edit' : 'bind', () => begin(slot, 'edit')));
      if (slot.enabled) actions.append(button('qr', () => begin(slot, 'qr')), button('disable', () => write({...slot, enabled:false})));
      else if (slot.server_id) actions.append(button('clear', () => write({...slot, label:'', server_id:'', public_key:''})));
      card.append(actions);
      slots.append(card);
    }
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (!selected) return;
    if (mode === 'qr') {
      if (submit.hidden) return;
      let pair;
      try {pair = xcrmRelay.pairing(settings.domain, selected, form.elements.password.value);}
      catch {document.querySelector('#relay-error').textContent = label('qr_error');return;}
      form.reset();
      fields.replaceChildren();
      try {
        const code = qrcode(0, 'M');
        code.addData(pair.qrUrl);code.make();
        const img = node('img');
        img.alt = label('qr');
        img.src = code.createDataURL(5,20);
        img.style.cssText = 'display:block;width:min(100%,360px);height:auto;image-rendering:pixelated';
        fields.append(img, node('p', label('scan')));
      } catch {fields.append(node('p', label('qr_error')));}
      const url = input('link_label', 'connection_link', pair.uri);
      url.readOnly = true;
      const copied = node('p');
      copied.setAttribute('role','status');
      fields.append(button('copy', async () => {
        try {
          await navigator.clipboard.writeText(url.value);
          copied.textContent = label('copied');
        } catch {
          url.focus();url.select();
          copied.textContent = label('copy_manual');
          try {if (document.execCommand('copy')) copied.textContent = label('copied');}
          catch { /* The selected field remains available for manual copying. */ }
        }
      }), copied, node('p', label('link_hint')));
      submit.hidden = true;
      return;
    }
    submit.disabled = true;
    try {
      if (await write({...selected, label:form.elements.label.value, server_id:form.elements.server_id.value,
        public_key:form.elements.public_key.value, enabled:true})) dismiss();
    } finally {submit.disabled = false;}
  };
  async function refresh() {
    if (!section.hidden) {
      try {render(await api('relay'));}
      catch (error) {status.textContent = failure(error);}
    }
  }
  document.querySelector('#relay-close').onclick = dismiss;
  dialog.addEventListener('cancel', dismiss);
  document.querySelector('#relay-refresh').onclick = refresh;
  document.querySelector('[data-tab=relay]').addEventListener('click', refresh);
  setInterval(refresh, 10000);
})();
