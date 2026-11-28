"""Compare private copies of the same Hindsight bank. Emit aggregate retrieval metrics only."""
import asyncio
import collections
import json
import os
import re
import statistics
import time

import asyncpg
import httpx


# Declare topical relevance independently of either retriever. Exact model queries
# use verified catalog model strings present verbatim in at least one corporate fact.
TOPICS = [
    (r'огнезадержива|противопожарн.{0,22}клапан|клапан.{0,22}противопожарн',
     'Противопожарные клапаны вентиляции', 'Чем перекрывают канал при пожаре, чтобы огонь не пошёл дальше?'),
    (r'шумоглуш|глушител.{0,14}шум',
     'Шумоглушители для вентиляции', 'Как сделать, чтобы в комнатах тише работала приточка?'),
    (r'фреон|хладагент',
     'Заправка кондиционеров хладагентом', 'Что закладывали для пополнения газа в контуре кондиционера?'),
    (r'пуск[ -]?налад|пусконалад',
     'Пусконаладочные работы вентиляции', 'Какие работы делали перед тем, как сдать работающую систему?'),
    (r'теплоизоляц|изоляци.{0,20}воздуховод|воздуховод.{0,20}изол',
     'Теплоизоляция воздуховодов', 'Чем оборачивали воздушные каналы от конденсата и потерь тепла?'),
    (r'балансиров|дроссел.{0,8}клапан',
     'Дроссельные клапаны и балансировка', 'Как выравнивали подачу воздуха по веткам?'),
    (r'канальн.{0,15}вентилятор|вентилятор.{0,15}канальн',
     'Канальные вентиляторы', 'Чем прогоняли воздух внутри канала?'),
    (r'диффузор|анемостат',
     'Потолочные диффузоры и анемостаты', 'Что ставили на потолке для распределения приточного воздуха?'),
    (r'электропривод|сервопривод',
     'Электроприводы заслонок', 'Что поворачивает воздушную заслонку по сигналу автоматики?'),
    (r'дренаж', 'Дренаж кондиционеров', 'Куда и как отводили конденсат из внутреннего блока?'),
    (r'рекуперат|теплоутилизат',
     'Вентиляция с рекуперацией', 'Чем грели входящий воздух за счёт уже отработанного?'),
    (r'медн.{0,13}труб|труб.{0,13}медн',
     'Медные трубопроводы кондиционирования', 'Какие трубки соединяли внутренний и наружный блоки?'),
]


async def cases(db, bank):
    rows = await db.fetch('SELECT id, text FROM memory_units WHERE bank_id=$1', bank)
    def relevant(pattern):
        match = re.compile(pattern, re.I)
        return {str(row['id']) for row in rows if match.search(row['text'] or '')}

    result = []
    for pattern, term, question in TOPICS:
        ids = relevant(pattern)
        if not ids:
            raise ValueError('Benchmark topic absent in snapshot')
        result.extend([('term', term, ids), ('paraphrase', question, ids)])
    records = await db.fetch('SELECT original_text FROM documents WHERE bank_id=$1', bank + '-client')
    models = set()
    for record in records:
        item = json.loads(record['original_text'])
        model = item.get('model', '')
        if item.get('kind') == 'product' and isinstance(model, str) and re.fullmatch(r'[\w/().+ -]{4,44}', model):
            if re.search(r'[a-zа-я]', model, re.I) and re.search(r'\d', model):
                models.add(model)
    for model in sorted(models, key=lambda m: (-len(m), m)):
        ids = relevant(re.escape(model))
        if ids:
            result.append(('model', 'Какие сведения есть о ' + model + '?', ids))
            if len(result) == 2 * len(TOPICS) + 4:
                break
    if len(result) == 2 * len(TOPICS):
        raise ValueError('No catalog model with supporting facts')
    return result


async def main():
    bank = 'x-crm-ai'
    db = await asyncpg.connect(os.environ['HINDSIGHT_API_DATABASE_URL'])
    try:
        questions = await cases(db, bank)
    finally:
        await db.close()
    groups = collections.defaultdict(list)
    times = []
    url = 'http://127.0.0.1:8888/v1/default/banks/' + bank + '/memories/recall'
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        for group, query, ids in [('warmup', questions[0][1], set()), *questions]:
            start = time.monotonic()
            response = await client.post(url, json={'query': query, 'budget': 'mid', 'max_tokens': 2048})
            if response.status_code != 200:
                raise RuntimeError('Recall HTTP ' + str(response.status_code))
            rows = response.json()['results']
            rank = next((i for i, row in enumerate(rows[:5], 1) if row['id'] in ids), None)
            if group != 'warmup':
                times.append(time.monotonic() - start)
                groups[group].append(1 / rank if rank else 0)
    for group, values in groups.items():
        print(group, 'hits@5', sum(bool(v) for v in values), '/', len(values), 'MRR@5', round(statistics.mean(values), 3))
    print('p50_seconds', round(statistics.median(times), 3))


if __name__ == '__main__':
    asyncio.run(main())
