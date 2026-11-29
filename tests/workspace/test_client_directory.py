import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from workspace import client_index as index, parties, paseo_clients, paseo_memory
from workspace.client_schema import Findings, Checks


class DirectoryTests(unittest.IsolatedAsyncioTestCase):
    def test_only_source_attested_branches_unify_and_numbered_customers_keep_their_ids(self):
        names=paseo_clients.BuyerNames([{'id':'old','canonical_name':'ПАО «Первое»'}],parties.Group())
        def record(name,doc,inn=''):
            return (name,inn,{'id':doc,'document_id':doc,'text':name,'date':'','kind':'prospect','span':[0,len(name)]})
        rows=[record('ПАО «Первое»','one'),record('ПАО Первое, Пензенский филиал','branch'),
              record('АО «Второе» Подразделение','two'),record('Второе Подразделение','two'),
              record('ООО «Строй-1»','a'),record('ООО «Строй-2»','b')]
        anchors=[('a-existing','АО «Второе», филиал Подразделение',('two',))]
        refs={}
        cards=paseo_clients.combine(names,rows,refs,(anchors,[]))
        self.assertEqual(len(cards),4)
        self.assertEqual(cards['e-old']['sources'],2)
        self.assertEqual(set(refs['a-existing']),{'two'})
        self.assertEqual(len({c['id'] for c in cards.values() if 'Строй' in c['name']}),2)

    def test_merge_only_exact_explicit_recipient_address_and_preserve_existing_link(self):
        names=paseo_clients.BuyerNames([],parties.Group())
        def row(name,doc,text):
            return name,'',dict(id=doc,document_id=doc,text=text,date='',kind='prospect')
        address='sales.west@example.org'
        other='sales-west@example.org'
        rows=[row('Ирина','one','Адресат: Ирина\n\nE-mail: '+address),row(address,'two','Кому: '+address),
              row(other,'three','Кому: '+other),row('Олег','four','Олег просил расчёт. Копия: '+other)]
        refs={}
        before=paseo_clients.combine(names,rows[1:],{})
        existing=next(k for k,c in before.items() if c['name']==address)
        cards=paseo_clients.combine(names,rows,refs,([], [existing]))
        self.assertEqual({c['name'] for c in cards.values()},{'Ирина','Олег',other})
        self.assertEqual((cards[existing]['name'],set(refs[existing])),('Ирина',{'one','two'}))
        rows.append(row('Другой адресат','five','Кому: Другой адресат, '+address))
        ambiguous=paseo_clients.combine(names,rows,{})
        self.assertEqual(len(ambiguous),5)

    async def test_typed_name_tags_are_evidence_and_identifier_tags_are_context(self):
        config=parties.settings()
        doc={'id':'tagged','bank_id':'x-crm-ai','content_hash':'v','original_text':'Запросили монтаж.',
             'tags':['клиент:ООО «Луна»','client:1234567890','client:internal-id','xcrm-object:abcd']}
        meta=index.fields(doc)
        client_tag=next(k for k,v in meta.items() if v=='ООО «Луна»')
        self.assertTrue(index.buyer_field(client_tag))
        self.assertFalse(any(index.buyer_field(k) for k,v in meta.items() if v in ('1234567890','internal-id')))
        self.assertNotIn('abcd',meta.values())
        item=Findings.model_validate({'items':[{'slot':0,'parties':[dict(
            name='ООО «Луна»',kind='customer',field=client_tag,quote='ООО «Луна»')]}]}).items[0].parties[0]
        proof=index.anchor(doc,0,doc['original_text'],item,parties.Group(config))
        name,quote_text,_=index.materialize(doc,proof)
        self.assertEqual(name,quote_text)
        ref={'id':doc['id'],'document_id':doc['id'],'chunk_id':'','date':'','content_hash':'v','text':quote_text,**proof}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=doc))) as c:
            self.assertEqual((await paseo_memory.evidence(c,ref))['excerpt'],'Метка клиента · '+name)
            doc['tags']=[]
            self.assertIsNone(await paseo_memory.evidence(c,ref))

    async def test_backfill_uses_all_originals_and_returns_the_reviewed_evidence(self):
        config = parties.settings()
        text = 'Направили смету в ООО «Рассвет». Котировки прислал «Партнёр».'
        def doc(identifier,raw,meta=None):
            return {'id':identifier,'bank_id':'x-crm-ai','content_hash':'v1','original_text':raw,'document_metadata':meta or {}}
        docs = {'quote':doc('quote',text),'deal':doc('deal','Согласовано начало монтажных работ.',{'customer':'Ирина'}),
                'dup':doc('dup','ООО «Рассвет» попросило расчёт.'),
                'unassigned':doc('unassigned','Технические условия для площадки.'),
                'alias':doc('alias','ПРОЕКТ/КЛИЕНТ Сосновка (также «Роща», «Малая Роща»).'),
                'workspace-archive-part-test':doc('workspace-archive-part-test',text)}
        items = [{k:v for k,v in d.items() if k!='original_text'} for d in docs.values()]
        def upstream(req):
            path = req.url.path
            if path.endswith('/documents'):
                return httpx.Response(200,json={'items':items,'total':len(items)})
            if path.endswith('/entities'):
                return httpx.Response(200,json={'items':[],'total':0})
            self.assertIn('/documents/',path)
            return httpx.Response(200,json=docs[path.rsplit('/',1)[-1]])
        def candidate(name,kind,quote,field='text'):
            return dict(name=name,kind=kind,field=field,quote=quote)
        async def infer(c,phase,payload):
            answer=[]
            for item in payload['items']:
                raw=item['text']
                if phase=='review':
                    self.assertTrue(all('kind' not in p for p in item['candidates']))
                    answer.append({'slot':item['slot'],'decisions':[{'index':i,'verdict':(
                        'supplier_only' if p['name']=='Партнёр' else 'alias' if 'Сосновка' in raw
                        else 'customer' if p['field']=='customer' else 'prospect')}
                        for i,p in enumerate(item['candidates'])]})
                    continue
                candidates=[]
                if 'ООО «Рассвет»' in raw:
                    candidates=[candidate('ООО «Рассвет»','prospect',raw.split('. ')[0])]
                if 'Котировки' in raw:
                    candidates.extend([candidate('Партнёр','customer','Котировки прислал «Партнёр».'),
                                       candidate('Невстречающееся имя','customer','Несуществующая цитата.')])
                if 'customer' in item['fields']:
                    candidates.append(candidate('Ирина','customer','Ирина','customer'))
                if 'Сосновка' in raw:
                    candidates.extend(candidate(n,'alias',raw) for n in ('Сосновка','Роща','Малая Роща'))
                answer.append({'slot':item['slot'],'parties':candidates})
            return (Checks if phase=='review' else Findings).model_validate({'items':answer})
        with tempfile.TemporaryDirectory() as root:
            cache=index.SourceIndex(Path(root))
            directory=paseo_clients.Directory(cache)
            transport=httpx.MockTransport(upstream)
            async with httpx.AsyncClient(transport=transport) as c:
                with patch.object(cache,'infer',side_effect=infer) as worker:
                    await cache.sync(c,items,config,directory.invalidate)
                    scans=worker.await_count
                    self.assertEqual(scans,2)
                    await cache.sync(c,items,config,directory.invalidate)
                    self.assertEqual(worker.await_count,scans)
                self.assertEqual(cache.load(docs['unassigned'],config),[])
                self.assertIsNone(cache.load(docs['workspace-archive-part-test'],config))
                self.assertIsNone(cache.load(dict(docs['quote'],content_hash='v2'),config))
                self.assertIsNone(cache.load(dict(docs['deal'],document_metadata={'customer':'Другая'}),config))
                self.assertNotIn('Рассвет',cache.record('quote').read_text())
                client_class=httpx.AsyncClient
                with patch.object(paseo_clients.httpx,'AsyncClient',side_effect=lambda **kw:client_class(transport=transport)):
                    known=([('a-original','ООО «Рассвет»',('quote',))],[])
                    cards=await directory.rows(config,known)
                self.assertEqual({v['name'] for v in cards.values()},{'ООО «Рассвет»','Ирина','Сосновка'})
                self.assertEqual((cards['a-original']['sources'],cards['a-original']['kind']),(2,'prospect'))
                self.assertEqual(directory.progress,{'completed':5,'total':5})
                directory.invalidate()
                with patch.object(paseo_clients.httpx,'AsyncClient',side_effect=lambda **kw:client_class(transport=transport)), \
                        patch.object(index,'original',side_effect=AssertionError('unchanged original fetched again')):
                    self.assertEqual(await directory.rows(config,known),cards)
                for refs in directory.references.values():
                    for ref in refs.values():
                        evidence=await paseo_memory.evidence(c,ref)
                        self.assertIn(ref['text'],evidence['excerpt'])
                person=next(k for k,v in cards.items() if v['name']=='Ирина')
                docs['deal']['document_metadata']['customer']='Другой'
                self.assertIsNone(await paseo_memory.evidence(c,directory.references[person]['deal']))

    async def test_incomplete_model_pass_is_retried_and_sources_cannot_invent_names(self):
        config=parties.settings()
        doc={'id':'ordinary','content_hash':'v1','original_text':'Просит смету ИП Борисов. Выдан PDF.'}
        group=parties.Group(config)
        for name in ('ИП Борисов','PDF','ООО «Нет»'):
            item=Findings.model_validate({'items':[{'slot':0,'parties':[dict(
                name=name,kind='prospect',field='text',quote=doc['original_text'])]}]}).items[0].parties[0]
            self.assertIsNone(index.anchor(doc,0,doc['original_text'],item,group))
        with tempfile.TemporaryDirectory() as root:
            cache=index.SourceIndex(Path(root))
            with patch.object(cache,'infer',AsyncMock(return_value=Findings(items=[]))):
                with self.assertRaisesRegex(ValueError,'incomplete'):
                    await cache.process(None,config,[doc])
            self.assertIsNone(cache.load(doc,config))
        proof={'field':'text'}
        self.assertIsNone(index.checked_kind('alias',('Склад','Смета на монтаж для объекта Склад.','alias'),{},proof))
        self.assertIsNone(index.checked_kind('prospect',('Квартира 123','КП на объект Квартира 123.','prospect'),{},proof))
        self.assertEqual(index.checked_kind('alias',('Усадьба','Проект/клиент Усадьба: расчёт.','alias'),{},proof),'alias')
        for text in ('Коммерческое предложение\n\nна поставку оборудования\nУсадьба (г. Город, ул. Первая)',
                     '**Коммерческое предложение**\n\n**на поставку.**\n| --- |\n| **Усадьба (г. Город)** |',
                     'Отправлено «КП Усадьба_с монтажом.pdf», «КП Усадьба_без монтажа.pdf».',
                     'Отправлено КП Усадьба с монтажом, КП Усадьба без монтажа.'):
            self.assertIsNone(index.checked_kind('prospect',('Усадьба',text,'prospect'),{},proof))
        for text in ('Коммерческое предложение\nна поставку.\nКому: Усадьба (г. Город)',
                     'Отправлено КП Усадьбе с уточнённой ценой.'):
            name='Усадьбе' if 'Усадьбе' in text else 'Усадьба'
            self.assertEqual(index.checked_kind('prospect',(name,text,'prospect'),{},proof),'prospect')
        quote_list='БЦ «Рассвет»: контакт указан. Отправлены «КП БЦ Рассвет_с монтажом.pdf», «КП_БЦ Рассвет_без монтажа.pdf».'
        self.assertIsNone(index.checked_kind('prospect',('БЦ «Рассвет»',quote_list,'prospect'),{},proof))
