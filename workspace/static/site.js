'use strict';
// Owner settings of the site catalogue. Tokens are write-only: the server never returns them.
let siteState=null,siteDirty=false;
const siteErrors={invalid_token:'Сайт не принял токен чтения: он отозван или выпущен более 180 дней назад. Выпустите новый токен и вставьте его здесь.',forbidden:'У токена чтения нет доступа к API каталога.',not_found:'По этому адресу нет API каталога. Проверьте адрес сайта.',unexpected_redirect:'Сайт перенаправляет запросы. Укажите основной адрес сайта.',timeout:'Сайт не ответил вовремя.',unreachable:'Сайт недоступен.',unavailable:'Сайт временно недоступен.',server_error:'Ошибка на стороне сайта.',unexpected_status:'Сайт вернул неожиданный ответ.',invalid_response:'Сайт вернул некорректный ответ.',invalid_export:'Выгрузка каталога не прошла проверку; прежний снимок сохранён.',response_too_large:'Выгрузка каталога слишком большая.',storage_failed:'Не удалось сохранить снимок на сервере.',internal_error:'Внутренняя ошибка синхронизации.'};
const siteStatuses={not_configured:'Вставьте токен чтения, чтобы загружать каталог сайта.',pending:'Ожидает первой загрузки…',ready:'Снимок каталога сайта проверен.',error:'Последняя проверка не удалась.'};
function siteToken(meta,configured){if(!configured)return 'Не настроен';if(!meta)return 'Настроен';return `Настроен · ${meta.user} · «${meta.name}» · выпущен ${meta.age_days} дн. назад`+(meta.site_writes_enabled===false?' · на сайте запись выключена':'');}
function renderSite(force){
  const s=siteState,sync=s.sync,banners=[];
  if(s.banners.includes('stale'))banners.push('Снимок каталога старше часа: клиентский помощник не показывает товары сайта, пока проверка не пройдёт успешно.');
  if(s.banners.includes('sync_error'))banners.push('Синхронизация с сайтом не удалась. '+(siteErrors[sync.error]||'Повторим автоматически.'));
  for(const [role,label] of [['reader','чтения'],['writer','записи']]){const t=s.tokens[role];if(s.banners.includes('token_age')&&t&&t.age_days>150)banners.push(`Токену ${label} ${t.age_days} дн. Сайт принимает токены не старше 180 дней: выпустите новый и вставьте его здесь.`);}
  $('#site-banners').innerHTML=banners.map(b=>`<p class="banner" role="alert">${escape(b)}</p>`).join('');
  $('#site-products').textContent=sync.products??'—';$('#site-priced').textContent=sync.priced??'—';
  $('#site-verified').textContent=sync.verified_at?dateTime(sync.verified_at):'—';
  $('#site-status').textContent=(siteStatuses[sync.status]||siteStatuses.pending)+(sync.status==='error'?' '+(siteErrors[sync.error]||'')+' Код: '+sync.error+'.':'')+(sync.checked_at?' · попытка '+dateTime(sync.checked_at):'');
  // A rejected export names only the product pk and field; the value is fixed in the site admin.
  $('#site-problems').innerHTML=(sync.problems||[]).map(p=>`<li>Проверьте ${p.pk?'товар '+escape(p.pk):p.field.startsWith('reference.')?'справочник':'выгрузку'} · поле ${escape(p.field)}${planLink(p.admin_url,'в админке')}</li>`).join('');
  $('#site-reader').textContent=siteToken(s.tokens.reader,s.reader_configured);$('#site-writer').textContent=siteToken(s.tokens.writer,s.writer_configured);
  const f=$('#site-form');
  if(force||!siteDirty&&!f.contains(document.activeElement)){f.elements.origin.value=s.origin;f.elements.tax.value=s.tax;f.elements.writes_enabled.checked=s.writes_enabled;}
  f.elements.reader_token.placeholder=s.reader_configured?'Настроен · оставьте пустым, чтобы сохранить':'Вставьте токен x-crm-ai-reader';
  f.elements.writer_token.placeholder=s.writer_configured?'Настроен · оставьте пустым, чтобы сохранить':'Вставьте токен x-crm-ai-writer';
  f.querySelector('[data-site-clear="reader"]').disabled=!s.reader_configured;f.querySelector('[data-site-clear="writer"]').disabled=!s.writer_configured;
}
async function loadSite(){siteState=await api('site');renderSite();loadJournal().catch(()=>{});}
// Read-only journal of ChatGPT plans; links are normalized to the configured site by the server.
const planStatuses={ready:'Ждёт подтверждения в ChatGPT',superseded:'Заменён новым предпросмотром',expired:'Срок плана истёк',applying:'Применяется…',applied:'Применён',failed:'Не применён',unknown:'Итог не подтверждён — сверьте товары'};
const planActions={created:'создан',updated:'изменён',unchanged:'без изменений'};
function planLink(url,label){return url?` <a href="${escape(url)}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`:'';}
function renderJournal(plans){$('#site-journal').innerHTML=plans.map(p=>{const v=p.verification,checks=(p.unparsed?' · ⚠ ответ сайта не разобран — сверьте товары':'')+(!v?'':v.checked===false?' · проверка после записи не выполнена':(v.versions==='mismatch'?' · ⚠ версия товара на сайте отличается':'')+(v.links==='failed'?' · ⚠ ссылка на товар не открылась':''));const links=(p.links||[]).map(l=>`<li>${escape(l.sku)} · ${escape(planActions[l.action]||l.action)}${l.is_published===false?' · скрыт':planLink(l.permalink,'на сайте')}${planLink(l.admin_url,'в админке')}</li>`).join('');return `<article class="card"><span class="badge">${escape(planStatuses[p.status]||p.status)}</span><h3>План ${escape(p.plan_id.slice(0,8))}${p.revert_of?' · откат плана '+escape(p.revert_of.slice(0,8)):''}</h3><p class="meta">${dateTime(p.created_at)} · товаров: ${p.products??'—'}${p.error_text?' · '+escape(p.error_text):''}${checks}</p>${links?`<ul class="plan-links">${links}</ul>`:''}</article>`;}).join('')||empty('Планов пока нет. Изменения сайта строит и подтверждает владелец в ChatGPT.');}
async function loadJournal(){renderJournal((await api('site/plans')).plans);}
async function saveSite(body){
  if(saving)return;saving=true;const f=$('#site-form'),buttons=Array.from(f.querySelectorAll('button'));buttons.forEach(b=>b.disabled=true);
  try{siteState=await api('site',body);siteDirty=false;f.elements.reader_token.value='';f.elements.writer_token.value='';notice('Настройки сайта сохранены. Каталог обновится в течение минуты.');}
  catch(err){notice(err.message);}
  finally{saving=false;buttons.forEach(b=>b.disabled=false);if(siteState)renderSite(!siteDirty);}
}
$('#site-form').oninput=()=>{siteDirty=true;};
$('#site-form').onsubmit=e=>{e.preventDefault();const f=e.target,body={origin:f.elements.origin.value.trim(),tax:f.elements.tax.value,writes_enabled:f.elements.writes_enabled.checked};for(const role of ['reader','writer']){const v=f.elements[role+'_token'].value.trim();if(v)body[role+'_token']=v;}saveSite(body);};
$$('[data-site-clear]').forEach(b=>b.onclick=()=>{const role=b.dataset.siteClear;if(confirm(role==='writer'?'Удалить токен записи? Изменение сайта из ChatGPT будет выключено.':'Удалить токен чтения? Каталог сайта перестанет обновляться, помощники перестанут показывать его товары.'))saveSite({clear:[role]});});
$('#site-sync').onclick=async()=>{try{await api('site/sync',{});notice('Проверка каталога сайта запрошена.');setTimeout(()=>loadSite().catch(e=>notice(e.message)),3000);}catch(e){notice(e.message);}};
document.querySelector('[data-tab="site"]').addEventListener('click',()=>loadSite().catch(e=>notice(e.message)));
setInterval(()=>{if(!$('#site').hidden&&!saving)loadSite().catch(()=>{});},10000);
