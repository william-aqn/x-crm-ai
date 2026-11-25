"""Owner-only maintenance of the single Hindsight bank in the native PostgreSQL store."""
import hashlib

from hindsight_api.engine.storage import bank_storage_prefix
from hindsight_api.models import RequestContext

BANK = "x-crm-ai"
COUNTERS = {
    "documents": "memory.documents", "files": "memory.stored_files", "facts": "memory.facts",
    "observations": "memory.observations", "rules": "memory.rules",
    "operations": "memory.operations", "traces": "memory.traces",
}

# A single snapshot, including the bank generation. A review form for a deleted bank
# must never authorize deletion of its replacement, even when the counts match.
SNAPSHOT = """
SELECT (SELECT internal_id FROM public.banks WHERE bank_id=$1) AS generation,
       (SELECT updated_at FROM public.banks WHERE bank_id=$1) AS profile_changed,
       d.documents, d.doc_changed, m.facts, m.observations, m.memory_changed,
       (SELECT count(*) FROM public.file_storage WHERE starts_with(storage_key, $2)) AS files,
       (SELECT count(*) FROM public.directives WHERE bank_id=$1) +
       (SELECT count(*) FROM public.knowledge_pages WHERE bank_id=$1) +
       (SELECT count(*) FROM public.mental_models WHERE bank_id=$1) AS rules,
       greatest((SELECT max(updated_at) FROM public.directives WHERE bank_id=$1),
                (SELECT max(updated_at) FROM public.knowledge_pages WHERE bank_id=$1),
                (SELECT max(greatest(created_at, last_updated, last_refreshed_at))
                 FROM public.mental_models WHERE bank_id=$1)) AS rules_changed,
       (SELECT count(*) FROM public.llm_requests WHERE bank_id=$1) AS traces,
       o.operations, o.busy
FROM (SELECT count(*) AS documents, max(updated_at) AS doc_changed
      FROM public.documents WHERE bank_id=$1) d,
     (SELECT count(*) FILTER (WHERE fact_type <> 'observation') AS facts,
             count(*) FILTER (WHERE fact_type = 'observation') AS observations,
             max(updated_at) AS memory_changed FROM public.memory_units WHERE bank_id=$1) m,
     (SELECT count(*) AS operations,
             count(*) FILTER (WHERE status IN ('pending','processing','running')
                              AND operation_type NOT IN ('graph_maintenance','vector_index_maintenance')) AS busy
      FROM public.async_operations WHERE bank_id=$1) o
"""


class BankAdmin:
    def __init__(self, memory):
        self.memory = memory

    async def snapshot(self, connection=None):
        reader = connection if connection is not None else await self.memory._get_pool()
        row = await reader.fetchrow(SNAPSHOT, BANK, bank_storage_prefix(BANK, schema="public"))
        state = {key: row[key] for key in COUNTERS}
        state["busy"] = row["busy"]
        state["revision"] = hashlib.sha256(repr(tuple(row.values())).encode()).hexdigest()
        return state

    async def clear(self, expected_revision):
        pool = await self.memory._get_pool()
        lock_name = "x-crm-ai-admin-clear/" + BANK
        # Native deletion drops vector indexes CONCURRENTLY. A transaction holding
        # the preview's snapshot here would block that DDL on another connection.
        async with pool.acquire() as conn:
            locked = await conn.fetchval("SELECT pg_try_advisory_lock(hashtextextended($1, 0))", lock_name)
            if not locked:
                return False
            try:
                before = await self.snapshot(conn)
                if before["revision"] != expected_revision or before["busy"]:
                    return False
                if any(before[key] for key in COUNTERS):
                    ctx = RequestContext()
                    # Only the full reset removes originals/, job payloads and LLM traces.
                    try:
                        await self.memory.delete_bank(BANK, delete_bank_profile=True, request_context=ctx)
                    finally:
                        await self.memory.ensure_bank_profile(BANK, request_context=ctx)
                    after = await self.snapshot(conn)
                    if any(after[key] for key in COUNTERS):
                        raise RuntimeError("Bank is not empty after reset")
            finally:
                await conn.execute("SELECT pg_advisory_unlock(hashtextextended($1, 0))", lock_name)
        return True
