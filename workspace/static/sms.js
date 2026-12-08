'use strict';
(() => {
  const form = document.getElementById('sms-form'), select = document.getElementById('sms-provider');
  const fields = document.getElementById('sms-fields'), active = document.getElementById('sms-active');
  const save = document.getElementById('sms-save'), clear = document.getElementById('sms-clear');
  const refresh = document.getElementById('sms-refresh'), status = document.getElementById('sms-current');
  let state, busy = false;
  function render() {
    const account = state.providers.find(p => p.id === select.value);
    fields.replaceChildren();
    for (const field of account.fields) {
      const label = document.createElement('label'), input = document.createElement('input');
      label.textContent = field.label;
      input.name = field.name;
      input.type = field.kind;
      input.value = field.value;
      input.autocomplete = field.kind === 'password' ? 'new-password' : 'off';
      input.required = field.required && !(field.kind === 'password' && field.configured);
      if (field.kind === 'password' && field.configured) input.placeholder = tr('telegram.keep_token');
      label.append(input);
      fields.append(label);
    }
    active.checked = state.active === account.id;
    const current = state.providers.find(p => p.id === state.active);
    status.textContent = current ? tr('sms.current', {provider: current.label}) : tr('sms.disabled');
    clear.disabled = !account.configured;
    save.disabled = false;
  }
  function show(next, keep) {
    state = next;
    select.replaceChildren(...state.providers.map(p => new Option(p.label, p.id)));
    select.value = keep || state.active || state.providers[0].id;
    render();
  }
  async function load() {
    if (busy) return;
    busy = true;
    try { show(await api('sms'), select.value); }
    catch (error) { status.textContent = error.message; }
    finally { busy = false; }
  }
  async function change(action) {
    if (busy || !state) return;
    const id = select.value;
    if (action === 'clear' && !confirm(tr('sms.confirm_clear'))) return;
    busy = true;
    const data = Object.fromEntries(new FormData(form));
    for (const element of form.elements) element.disabled = true;
    try {
      show(await api('sms', {provider:id, revision:state.revision, action, fields:data, active:active.checked}), id);
      notice(tr('common.saved'));
    } catch (error) { status.textContent = error.message; }
    finally {
      busy = false;
      for (const element of form.elements) element.disabled = false;
      clear.disabled = !state.providers.find(p => p.id === select.value).configured;
    }
  }
  select.onchange = render;
  form.onsubmit = event => { event.preventDefault(); void change('save'); };
  clear.onclick = () => void change('clear');
  refresh.onclick = () => void load();
  document.querySelector('[data-tab="sms"]').addEventListener('click', () => { if (!state) void load(); });
})();
