'use strict';
// Owner settings of the site catalogue. Tokens are write-only: the server never returns them.
let siteState=null,siteDirty=false;
const siteErrors={invalid_token:tr("site_error.invalid_token"),forbidden:tr("site_error.forbidden"),not_found:tr("site_error.not_found"),unexpected_redirect:tr("site_error.unexpected_redirect"),timeout:tr("site_error.timeout"),unreachable:tr("site_error.unreachable"),unavailable:tr("site_error.unavailable"),server_error:tr("site_error.server_error"),unexpected_status:tr("site_error.unexpected_status"),invalid_response:tr("site_error.invalid_response"),invalid_export:tr("site_error.invalid_export"),response_too_large:tr("site_error.response_too_large"),storage_failed:tr("site_error.storage_failed"),internal_error:tr("site_error.internal_error")};
const siteStatuses={not_configured:tr("site_sync.not_configured"),pending:tr("site_sync.pending"),ready:tr("site_sync.ready"),error:tr("site_sync.error")};
function siteToken(meta,configured){if(!configured)return tr("site_token.missing");if(!meta)return tr("site_token.configured");return tr('site_token.details', {user:meta.user,name:meta.name,days:meta.age_days})+(meta.site_writes_enabled===false?tr("site_token.writes_disabled"):'');}
function renderSite(force){
  const s=siteState,sync=s.sync,banners=[];
  if(s.banners.includes('stale'))banners.push(tr("site_sync.stale"));
  if(s.banners.includes('sync_error'))banners.push(tr("site_sync.failure")+(siteErrors[sync.error]||tr("site_sync.retry")));
  $('#site-banners').innerHTML=banners.map(b=>`<p class="banner" role="alert">${escape(b)}</p>`).join('');
  $('#site-products').textContent=sync.products??'—';$('#site-priced').textContent=sync.priced??'—';
  $('#site-verified').textContent=sync.verified_at?dateTime(sync.verified_at):'—';
  $('#site-status').textContent=(siteStatuses[sync.status]||siteStatuses.pending)+(sync.status==='error'?' '+(siteErrors[sync.error]||'')+tr("site_sync.code")+sync.error+'.':'')+(sync.checked_at?tr("site_sync.last_attempt")+dateTime(sync.checked_at):'');
  // A rejected export names only the product pk and field; the value is fixed in the site admin.
  $('#site-problems').innerHTML=(sync.problems||[]).map(p=>`<li>${tr("site_sync.check")} ${p.pk?tr("site_sync.product")+escape(p.pk):p.field.startsWith('reference.')?tr("site_sync.reference"):tr("site_sync.export")} ${tr("site_sync.field")} ${escape(p.field)}${planLink(p.admin_url,tr("site.admin_link"))}</li>`).join('');
  $('#site-reader').textContent=siteToken(s.tokens.reader,s.reader_configured);$('#site-writer').textContent=siteToken(s.tokens.writer,s.writer_configured);
  const f=$('#site-form');
  if(force||!siteDirty&&!f.contains(document.activeElement)){f.elements.origin.value=s.origin;f.elements.tax.value=s.tax;f.elements.writes_enabled.checked=s.writes_enabled;}
  f.elements.reader_token.placeholder=s.reader_configured?tr("telegram.keep_token"):tr("site_token.paste_reader");
  f.elements.writer_token.placeholder=s.writer_configured?tr("telegram.keep_token"):tr("site_token.paste_writer");
  f.querySelector('[data-site-clear="reader"]').disabled=!s.reader_configured;f.querySelector('[data-site-clear="writer"]').disabled=!s.writer_configured;
}
async function loadSite(){
  await Promise.all([loadSiteGit(),loadSiteBackup(),api('site').then(s=>{siteState=s;renderSite();})]);
  loadJournal().catch(()=>{});
}
function connectionForm(form, path, domain, fields, secrets) {
  const status = form.querySelector('[data-connection-state]');
  const clear = form.querySelector('[data-connection-clear]');
  let revision = null, dirty = false, busy = false, reading = false;
  function render(state) {
    revision = state.revision;
    status.textContent = tr(domain + (state.configured ? '.configured' : '.missing'));
    for (const name of fields) {
      if (secrets.includes(name)) form.elements[name].placeholder = state.configured ? tr('site_git.keep') : '';
      else if (!dirty) form.elements[name].value = state[name];
    }
    clear.disabled = !state.configured;
  }
  async function load() {
    if ((dirty && revision !== null) || busy || reading) return;
    reading = true;
    const before = revision;
    try {
      const state = await api(path);
      if ((!dirty || before === null) && !busy && before === revision) render(state);
    } finally { reading = false; }
  }
  async function edit(action) {
    if (busy || revision === null) return;
    if (action === 'clear' && !confirm(tr(domain + '.confirm_clear'))) return;
    const body = {action,revision};
    if (action !== 'clear') for (const name of fields) body[name] = form.elements[name].value;
    busy = true;
    const controls = Array.from(form.elements), disabled = controls.map(el=>el.disabled);
    controls.forEach(el=>{el.disabled=true;});
    let saved;
    try {
      const state = await api(path,body);
      if (action === 'check') {
        status.textContent = tr(domain + '.connected'); notice(status.textContent);
      } else {
        form.reset(); dirty = false; saved = state; notice(tr('site.saved'));
      }
    } catch (error) {
      status.textContent = error.message; notice(error.message);
      if (error.message === tr('site_git.conflict')) {form.reset(); dirty = false; revision = null;}
    } finally {
      busy = false;
      controls.forEach((el,i)=>{el.disabled=disabled[i];});
      if (saved) render(saved);
      if (revision === null) load().catch(e=>notice(e.message));
    }
  }
  form.oninput = () => {dirty=true;status.textContent='';};
  form.onsubmit = e => {e.preventDefault();edit('save');};
  form.querySelector('[data-connection-check]').onclick = () => edit('check');
  clear.onclick = () => edit('clear');
  return load;
}
const loadSiteGit = connectionForm($('#site-git-form'),'site/editor','site_git',['repository','token'],['repository','token']);
const loadSiteBackup = connectionForm($('#site-b2-form'),'site/editor/backup','site_b2',
  ['bucket','prefix','key_id','key','passphrase'],['key_id','key','passphrase']);
// Read-only journal of ChatGPT plans; links are normalized to the configured site by the server.
const planStatuses={ready:tr("plan.ready"),superseded:tr("plan.superseded"),expired:tr("plan.expired"),applying:tr("plan.applying"),applied:tr("plan.applied"),failed:tr("plan.failed"),unknown:tr("plan.unknown")};
const planActions={created:tr("plan.created"),updated:tr("plan.updated"),unchanged:tr("plan.unchanged")};
function planLink(url,label){return url?` <a href="${escape(url)}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`:'';}
function renderJournal(plans){$('#site-journal').innerHTML=plans.map(p=>{const v=p.verification,checks=(p.unparsed?tr("plan.unparsed"):'')+(!v?'':v.checked===false?tr("plan.unchecked"):(v.versions==='mismatch'?tr("plan.version_mismatch"):'')+(v.links==='failed'?tr("plan.link_failed"):''));const links=(p.links||[]).map(l=>`<li>${escape(l.sku)} · ${escape(planActions[l.action]||l.action)}${l.is_published===false?tr("plan.hidden"):planLink(l.permalink,tr("plan.site_link"))}${planLink(l.admin_url,tr("site.admin_link"))}</li>`).join('');return `<article class="card"><span class="badge">${escape(planStatuses[p.status]||p.status)}</span><h3>${tr("plan.title")} ${escape(p.plan_id.slice(0,8))}${p.revert_of?tr("plan.reverts")+escape(p.revert_of.slice(0,8)):''}</h3><p class="meta">${dateTime(p.created_at)} ${tr("plan.products")} ${p.products??'—'}${p.error_text?' · '+escape(p.error_text):''}${checks}</p>${links?`<ul class="plan-links">${links}</ul>`:''}</article>`;}).join('')||empty(tr("plan.empty"));}
async function loadJournal(){renderJournal((await api('site/plans')).plans);}
async function saveSite(body){
  if(saving)return;saving=true;const f=$('#site-form'),buttons=Array.from(f.querySelectorAll('button'));buttons.forEach(b=>b.disabled=true);
  try{siteState=await api('site',body);siteDirty=false;f.elements.reader_token.value='';f.elements.writer_token.value='';notice(tr("site.saved"));}
  catch(err){notice(err.message);}
  finally{saving=false;buttons.forEach(b=>b.disabled=false);if(siteState)renderSite(!siteDirty);}
}
$('#site-form').oninput=()=>{siteDirty=true;};
$('#site-form').onsubmit=e=>{e.preventDefault();const f=e.target,body={origin:f.elements.origin.value.trim(),tax:f.elements.tax.value,writes_enabled:f.elements.writes_enabled.checked};for(const role of ['reader','writer']){const v=f.elements[role+'_token'].value.trim();if(v)body[role+'_token']=v;}saveSite(body);};
$$('[data-site-clear]').forEach(b=>b.onclick=()=>{const role=b.dataset.siteClear;if(confirm(role==='writer'?tr("site.confirm_remove_writer"):tr("site.confirm_remove_reader")))saveSite({clear:[role]});});
$('#site-sync').onclick=async()=>{try{await api('site/sync',{});notice(tr("site.sync_requested"));setTimeout(()=>loadSite().catch(e=>notice(e.message)),3000);}catch(e){notice(e.message);}};
document.querySelector('[data-tab="site"]').addEventListener('click',()=>loadSite().catch(e=>notice(e.message)));
setInterval(()=>{if(!$('#site').hidden&&!saving)loadSite().catch(()=>{});},10000);
