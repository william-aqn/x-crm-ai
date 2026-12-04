// Run with node --test tests/paseo_i18n.mjs after installing the plugin's dev dependencies.
import assert from "node:assert/strict";
import test from "node:test";
import {defineTranslations, PluginTranslationRuntime} from "../paseo/telegram-inbox/node_modules/@getpaseo/plugin/dist/client/translations.js";
import {en} from "../paseo/telegram-inbox/client/locale-en.ts";
import {ru} from "../paseo/telegram-inbox/client/locale-ru.ts";

const messages=defineTranslations({resources:{en,ru}});

function app(initial) {
  let language=initial;
  const listeners=new Set();
  const runtime=new PluginTranslationRuntime({
    getLocale:()=>language,
    subscribe(fn){listeners.add(fn);return ()=>listeners.delete(fn);},
  });
  return {runtime, setLanguage(next){language=next;for(const listener of listeners)listener();}};
}

test("both languages include each English message and agree on its arguments",()=>{
  assert.deepEqual(Object.keys(ru).sort(),Object.keys(en).sort());
  for(const [group,entries] of Object.entries(en)){
    for(const [key,value] of Object.entries(entries)){
      assert.ok(ru[group][key]?.trim(),group+"."+key);
      assert.doesNotMatch(value,/[А-Яа-яЁё]/u);
    }
  }
  // defineTranslations above checks the named arguments, including locale-specific plural forms.
});

test("mounted labels follow each app independently, with English fallback",()=>{
  const desktop=app("en-US"), phone=app("ru-RU");
  const label=messages.message("nav.dialogs");
  let renders=0;
  const unsubscribe=desktop.runtime.subscribe(()=>{renders++;});
  try{
    assert.equal(desktop.runtime.resolve(label),"Customer conversations");
    assert.equal(phone.runtime.resolve(label),"Диалоги с клиентами");
    desktop.setLanguage("ru");
    assert.equal(renders,1);
    assert.equal(desktop.runtime.resolve(label),"Диалоги с клиентами");
    desktop.setLanguage("de-DE");
    assert.equal(desktop.runtime.resolve(label),"Customer conversations");
    assert.equal(phone.runtime.resolve(label),"Диалоги с клиентами");
    const userName="Сегодня";
    assert.equal(desktop.runtime.t(messages,"conversation.handledBy",{name:userName}),"Сегодня is replying");
    assert.match(phone.runtime.t(messages,"relay.boundToPort",{port:17443}),/порту 17443/);
    assert.equal(phone.runtime.t(messages,"editor.stand",{id:"f12acbed"}),"Стенд f12acbed");
    assert.equal(phone.runtime.t(messages,"editor.previews",{count:2}),"Стенды (2)");
    assert.equal(phone.runtime.t(messages,"editor.received",{size:"23,5"}),"Получено 23,5 МиБ");
    assert.equal(desktop.runtime.t(messages,"editor.approve",{sha:"f12acbed"}),"Approve f12acbed and deploy");
    assert.equal(phone.runtime.t(messages,"products.importNewColor",{name:"Серый",hex:"#808080"}),"Новый цвет: Серый (#808080)");
    assert.equal(desktop.runtime.t(messages,"products.importNewAttribute",{name:"Airflow",type:"number",unit:"m3/h"}),
      "New attribute: Airflow · number · m3/h");
  }finally{unsubscribe();desktop.runtime.dispose();phone.runtime.dispose();}
});

test("source counts use English and Russian plural forms",()=>{
  const screen=app("en");
  try{
    const count=value=>screen.runtime.t(messages,"customers.sources",{count:value});
    assert.equal(count(1),"1 source in Hindsight");
    assert.equal(count(2),"2 sources in Hindsight");
    screen.setLanguage("ru");
    assert.equal(screen.runtime.t(messages,"products.sheetsFound",{count:25}),"Найдено 25 видимых листов. Какие обработать?");
    for(const [n,noun] of [[0,"источников"],[1,"источник"],[2,"источника"],[5,"источников"],[11,"источников"],[21,"источник"]])
      assert.equal(count(n),n+" "+noun+" в Hindsight");
  }finally{screen.runtime.dispose();}
});
