'use strict';
const modelDrafts={},modelCatalogs={},modelErrors={},modelLoading={};
const effortNames={'':'По умолчанию модели',none:'None · без рассуждения',low:'Low · низкое',medium:'Medium · среднее',high:'High · высокое',xhigh:'Extra High · очень высокое',max:'Max · максимальное'};
function effortOptions(role,model,selected){
  const levels=modelCatalogs[role]?.find(m=>m.id===model)?.efforts||[];
  const values=['',...levels];if(selected&&!values.includes(selected))values.push(selected);
  return values.map(v=>`<option value="${escape(v)}" ${v===(selected||'')?'selected':''}>${escape(effortNames[v]||v)}</option>`).join('');
}
function modelEditor(role,s){
  const saved=s.model_choice,draft=modelDrafts[role],choice=draft||saved,h=s.hermes;
  const models=(modelCatalogs[role]||[]).slice();
  if(!models.some(m=>m.id===choice.model))models.unshift({id:choice.model,name:choice.model});
  const pending=h.model!==saved.model||(h.effort??null)!==saved.effort;
  return `<div class="model-settings" data-role="${role}"><form class="model-form" data-role="${role}" data-revision="${escape(draft?.revision||s.model_revision)}">
    <h4>Модель и рассуждение</h4><div class="model-fields">
    <label>Модель<select name="model" ${h.connected?'':'disabled'}>${models.map(m=>`<option value="${escape(m.id)}" ${m.id===choice.model?'selected':''}>${escape(m.name)} · ${escape(m.id)}</option>`).join('')}</select></label>
    <label>Усилие рассуждения<select name="effort" ${h.connected?'':'disabled'}>${effortOptions(role,choice.model,choice.effort)}</select></label></div>
    <p class="meta" data-model-status role="status">${escape(modelErrors[role]||(modelLoading[role]?'Загружаем модели подписки…':draft?'Есть несохранённые изменения':pending?'Применяем сохранённые настройки…':'Настройки применены'))}</p>
    <p class="muted">Проверка использует подписку этого помощника. Сохранение кратко перезапускает его; история остаётся. Высокое усилие может увеличить время ответа и расход лимита.</p>
    <div class="actions"><button ${h.connected&&modelCatalogs[role]&&!modelLoading[role]?'':'disabled'}>Проверить и сохранить</button><button type="button" class="quiet" data-model-action="refresh" ${h.connected&&!modelLoading[role]?'':'disabled'}>Обновить список</button><button type="button" class="quiet" data-model-action="discard" ${draft?'':'disabled'}>Отменить правки</button></div>
  </form></div>`;
}
function renderModelEditor(role){
  const slot=$(`.model-settings[data-role="${role}"]`);
  if(slot){slot.outerHTML=modelEditor(role,settings[role]);bindModelEditors(role);}
}
async function fetchModels(role){
  if(modelLoading[role])return;
  modelLoading[role]=true;delete modelErrors[role];renderModelEditor(role);
  try{modelCatalogs[role]=(await api('models/'+role)).models;}
  catch(e){modelErrors[role]=e.message;}
  finally{modelLoading[role]=false;renderModelEditor(role);}
}
function bindModelEditors(onlyRole){
  $$('.model-form').filter(f=>!onlyRole||f.dataset.role===onlyRole).forEach(f=>{
    const role=f.dataset.role;
    const changed=()=>{
      const choice={model:f.elements.model.value,effort:f.elements.effort.value||null};
      const saved=settings[role].model_choice;
      if(choice.model===saved.model&&choice.effort===saved.effort){delete modelDrafts[role];f.dataset.revision=settings[role].model_revision;}
      else modelDrafts[role]={...choice,revision:f.dataset.revision};
      f.querySelector('[data-model-status]').textContent=modelDrafts[role]?'Есть несохранённые изменения':'Настройки сохранены';
      f.querySelector('[data-model-action="discard"]').disabled=!modelDrafts[role];
    };
    f.elements.model.onchange=()=>{
      const selected=f.elements.effort.value;
      const valid=modelCatalogs[role]?.find(m=>m.id===f.elements.model.value)?.efforts||[];
      f.elements.effort.innerHTML=effortOptions(role,f.elements.model.value,valid.includes(selected)?selected:null);
      changed();
    };
    f.elements.effort.onchange=changed;
    f.querySelector('[data-model-action="refresh"]').onclick=()=>fetchModels(role);
    f.querySelector('[data-model-action="discard"]').onclick=()=>{delete modelDrafts[role];delete modelErrors[role];renderModelEditor(role);};
    f.onsubmit=async e=>{
      e.preventDefault();if(saving)return;saving=true;
      const body={revision:f.dataset.revision,model:f.elements.model.value,effort:f.elements.effort.value||null};
      f.querySelectorAll('button,select').forEach(v=>v.disabled=true);
      f.querySelector('[data-model-status]').textContent='Проверяем модель и вызов инструментов…';
      try{
        const result=await api('models/'+role,body);delete modelDrafts[role];delete modelErrors[role];
        notice(result.changed?'Модель и усилие сохранены. Применяем настройки помощника…':'Эти настройки уже действуют.');
        await loadSettings();
      }catch(err){modelErrors[role]=err.message;renderModelEditor(role);notice(err.message);}
      finally{saving=false;}
    };
  });
}
