"""Select the retriever that built the vectors in this very database, including after restore."""
import os
from pathlib import Path

import asyncpg


BGE = 'bge-small-en-v1.5'
E5 = 'multilingual-e5-small-int8-v1'
MODEL_DIR = '/opt/x-crm-ai/models/e5-small'
LANGUAGES = ('english', 'russian')


async def connect():
    if url := os.getenv('HINDSIGHT_API_DATABASE_URL'):
        return await asyncpg.connect(url)
    return await asyncpg.connect(host='db', database='hindsight', user='hindsight',
                                 password=Path('/run/secrets/hindsight_password').read_text().strip())


async def active(db):
    if await db.fetchval("SELECT to_regclass('xcrm_retrieval.profile') IS NOT NULL"):
        row = await db.fetchrow('SELECT model, language FROM xcrm_retrieval.profile WHERE singleton')
        if row:
            return tuple(row)
    return BGE, 'english'


def apply(env, model, language):
    if model not in (BGE, E5) or language not in LANGUAGES:
        raise ValueError('Unsupported database retrieval profile')
    env['HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE'] = language
    if model == E5:
        env.update({
            'HINDSIGHT_API_EMBEDDINGS_PROVIDER': 'onnx',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_MODEL_ID': 'intfloat/multilingual-e5-small',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_MODEL_PATH': MODEL_DIR + '/model.onnx',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_TOKENIZER_NAME_OR_PATH': MODEL_DIR,
            'HINDSIGHT_API_EMBEDDINGS_ONNX_DIMENSIONS': '384',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_BATCH_SIZE': '8',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_QUERY_PREFIX': 'query: ',
            'HINDSIGHT_API_EMBEDDINGS_ONNX_PASSAGE_PREFIX': 'passage: ',
        })
    else:
        env['HINDSIGHT_API_EMBEDDINGS_PROVIDER'] = 'local'
        env['HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL'] = 'BAAI/bge-small-en-v1.5'
    env['HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU'] = 'true'


async def configure(env):
    db = await connect()
    try:
        apply(env, *await active(db))
    finally:
        await db.close()
