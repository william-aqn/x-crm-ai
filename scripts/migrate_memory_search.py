"""Prepare vectors online, then activate while the Hindsight service is stopped. Hindsight 1.2.0, PostgreSQL 17."""
import argparse
import asyncio
import hashlib
import os

from retrieval_profile import BGE, E5, LANGUAGES, active, apply, connect


DDL = """
CREATE SCHEMA IF NOT EXISTS xcrm_retrieval;
CREATE TABLE IF NOT EXISTS xcrm_retrieval.profile (
    singleton boolean PRIMARY KEY CHECK(singleton), model text NOT NULL, language text NOT NULL
);
CREATE TABLE IF NOT EXISTS xcrm_retrieval.vectors (
    model text NOT NULL, kind text NOT NULL, bank_id text NOT NULL, id text NOT NULL,
    fingerprint bytea NOT NULL, embedding vector(384) NOT NULL, PRIMARY KEY (model,kind,bank_id,id)
);
"""
UPSERT = """
INSERT INTO xcrm_retrieval.vectors (model,kind,bank_id,id,fingerprint,embedding)
VALUES ($1,$2,$3,$4,$5,$6::vector)
ON CONFLICT (model,kind,bank_id,id) DO UPDATE
SET fingerprint=excluded.fingerprint, embedding=excluded.embedding
WHERE xcrm_retrieval.vectors.fingerprint<>excluded.fingerprint OR xcrm_retrieval.vectors.embedding<>excluded.embedding
"""
SOURCES = {
    'unit': """SELECT u.bank_id,u.id::text AS id,u.embedding::text AS previous,u.text,u.fact_type,
                      u.occurred_start,u.occurred_end,u.mentioned_at,
                      ARRAY(SELECT e.canonical_name FROM unit_entities ue JOIN entities e ON e.id=ue.entity_id
                            WHERE ue.unit_id=u.id ORDER BY e.canonical_name COLLATE "C",e.id) AS entities
               FROM memory_units u""",
    'model': """SELECT u.bank_id,u.id::text AS id,u.embedding::text AS previous,u.name || ' ' || u.content AS text
                FROM mental_models u""",
}


def input_text(kind, row):
    if kind == 'model' or row['fact_type'] == 'observation':
        return row['text']
    from hindsight_api.engine.retain.embedding_processing import augment_texts_with_dates
    from hindsight_api.engine.retain.types import ExtractedFact
    fact = ExtractedFact(fact_text=row['text'], fact_type=row['fact_type'], entities=row['entities'],
                         occurred_start=row['occurred_start'], occurred_end=row['occurred_end'],
                         mentioned_at=row['mentioned_at'])
    return augment_texts_with_dates([fact], lambda dt: dt.strftime('%B %Y'))[0]


async def batches(db, kind, target):
    cursor = ('', '')
    while True:
        q = f"""SELECT src.*,v.fingerprint FROM ({SOURCES[kind]}) src
                LEFT JOIN xcrm_retrieval.vectors v ON v.bank_id=src.bank_id AND v.id=src.id
                    AND v.kind=$3 AND v.model=$4
                WHERE (src.bank_id,src.id)>($1::text,$2::text)
                ORDER BY src.bank_id,src.id LIMIT 160"""
        rows = await db.fetch(q, *cursor, kind, target)
        if not rows:
            return
        yield rows
        cursor = (rows[-1]['bank_id'], rows[-1]['id'])


async def process(db, current, target, verify):
    from hindsight_api.engine.embeddings import LocalSTEmbeddings, OnnxEmbeddings, create_embeddings_from_env
    from hindsight_api.engine.retain.embedding_utils import generate_embeddings_batch
    model = None
    total = 0
    for kind in SOURCES:
        async for rows in batches(db, kind, target):
            pending, original = [], []
            for row in rows:
                content = input_text(kind, row)
                fingerprint = hashlib.sha256(content.encode()).digest()
                key = (kind, row['bank_id'], row['id'], fingerprint)
                if row['previous'] and not verify and current != target:
                    original.append((current, *key, row['previous']))
                if row['fingerprint'] == fingerprint:
                    continue
                if verify:
                    raise ValueError('A memory changed since preparation. Prepare again before activation.')
                if current == target and row['previous']:
                    original.append((current, *key, row['previous']))
                else:
                    pending.append((content, key))
            if original:
                await db.executemany(UPSERT, original)
            if pending:
                if model is None:
                    model = create_embeddings_from_env()
                    expected = OnnxEmbeddings if target == E5 else LocalSTEmbeddings
                    if not isinstance(model, expected):
                        raise RuntimeError('Embedding provider does not match the migration target')
                    await model.initialize()
                pending.sort(key=lambda item: len(item[0]))
                vectors = await generate_embeddings_batch(model, [v[0] for v in pending])
                if len(vectors) != len(pending):
                    raise ValueError('Incomplete embedding batch')
                pairs = [(target, *key, str(list(vector))) for (_, key), vector in zip(pending, vectors)]
                await db.executemany(UPSERT, pairs)
            total += len(rows)
            if total % 800 == 0:
                print('checked', total, flush=True)
    return total


async def set_language(db, language):
    if language not in LANGUAGES:
        raise ValueError('Unsupported text-search language')
    await db.execute("""UPDATE memory_units SET search_vector=to_tsvector($1::regconfig,
        CASE WHEN fact_type='observation' THEN coalesce(text,'')
        ELSE coalesce(text,'') || ' ' || coalesce(context,'') || ' ' || coalesce(text_signals,'') END)""", language)
    await db.execute(f"""ALTER TABLE mental_models ALTER COLUMN search_vector SET EXPRESSION AS
        (to_tsvector('{language}'::regconfig, coalesce(name,'') || ' ' || content))""")


async def set_vectors(db, target):
    from hindsight_api.config import get_config
    from hindsight_api.engine.memories.pg.graph import MAX_SEMANTIC_LINKS_PER_UNIT
    for kind, table in [('unit', 'memory_units'), ('model', 'mental_models')]:
        await db.execute(f"""UPDATE {table} u SET embedding=v.embedding FROM xcrm_retrieval.vectors v
            WHERE v.model=$1 AND v.kind=$2 AND v.bank_id=u.bank_id AND v.id=u.id::text""", target, kind)
    # Only semantic edges depend on the vector space. Match native per-bank,
    # per-fact-type nearest-neighbour search, cap and similarity threshold.
    await db.execute("DELETE FROM memory_links WHERE link_type='semantic'")
    banks = await db.fetch('SELECT bank_id FROM banks ORDER BY bank_id')
    for bank in banks:
        for fact_type in ('world', 'experience'):
            await db.execute("""INSERT INTO memory_links(bank_id,from_unit_id,to_unit_id,link_type,weight)
                SELECT u.bank_id,u.id,n.id,'semantic',n.similarity FROM memory_units u
                CROSS JOIN LATERAL (
                    SELECT v.id,1-(v.embedding <=> u.embedding) AS similarity FROM memory_units v
                    WHERE v.bank_id=$1 AND v.fact_type=$2 AND v.embedding IS NOT NULL
                    ORDER BY v.embedding <=> u.embedding LIMIT $3
                ) n WHERE u.bank_id=$1 AND u.fact_type=$2 AND u.embedding IS NOT NULL
                    AND n.id<>u.id AND n.similarity>=$4 ON CONFLICT DO NOTHING""",
                bank['bank_id'], fact_type, MAX_SEMANTIC_LINKS_PER_UNIT, get_config().semantic_link_min_similarity)


async def run(args):
    # Hindsight caches its configuration on first import. Configure the process
    # before loading any upstream module, just like the serving entry point does.
    apply(os.environ, args.model, args.language)
    db = await connect()
    try:
        # Serialize maintenance runs. Application writers may continue during prepare.
        await db.execute("SELECT pg_advisory_lock(hashtext('xcrm_retrieval_migration'))")
        await db.execute(DDL)
        current, language = await active(db)
        if args.action == 'prepare':
            print('prepared', await process(db, current, args.model, False))
            return
        async with db.transaction():
            await db.execute("SET LOCAL lock_timeout='15s'")
            await db.execute("""LOCK TABLE memory_units,mental_models,unit_entities,entities,memory_links
                                IN SHARE ROW EXCLUSIVE MODE""")
            if current != args.model:
                await process(db, current, args.model, True)
                await set_vectors(db, args.model)
            if language != args.language:
                await set_language(db, args.language)
            await db.execute("""INSERT INTO xcrm_retrieval.profile VALUES (true,$1,$2)
                ON CONFLICT(singleton) DO UPDATE SET model=excluded.model,language=excluded.language""",
                args.model, args.language)
        print('active', *(await active(db)))
    finally:
        await db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare','activate'])
    parser.add_argument('model', choices=[BGE,E5])
    parser.add_argument('language', choices=LANGUAGES)
    asyncio.run(run(parser.parse_args()))
