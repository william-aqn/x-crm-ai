'use strict';
const panelMessages = JSON.parse(document.getElementById('ui-messages').textContent);

// Only the interface supplies message keys. Insert field values after translation.
function tr(code, values) {
  const template = panelMessages[code];
  return values ? template.replace(/\{(\w+)\}/g, (match, name) => Object.hasOwn(values, name) ? values[name] : match) : template;
}
