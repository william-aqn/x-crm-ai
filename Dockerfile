FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS device-login
COPY ops/install-codex.py /tmp/install-codex.py
RUN python3 /tmp/install-codex.py

FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS maintenance
RUN apt-get update && apt-get install -y --no-install-recommends \
    docker-cli docker-compose curl ca-certificates python3-pyzipper python3-boto3 python3-yaml \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONPATH=/opt/x-crm-ai X_CRM_AI_MAINTENANCE=1
COPY scripts/backup.py scripts/maintenance.py scripts/container_stats.py scripts/recovery.py /opt/x-crm-ai/
COPY tests/maintenance/ /opt/x-crm-ai/tests/
ENTRYPOINT ["/usr/bin/python3", "/opt/x-crm-ai/maintenance.py"]

FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS workspace
RUN apt-get update && apt-get install -y --no-install-recommends git gpg gpg-agent && rm -rf /var/lib/apt/lists/*
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY workspace/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY workspace/account-requirements.txt /tmp/account-requirements.txt
RUN python3 -m venv --system-site-packages /opt/work-accounts && \
    /opt/work-accounts/bin/pip install --no-cache-dir -r /tmp/account-requirements.txt
COPY workspace/ /app/workspace/
COPY chatgpt/skills/topclimat58-site/ /app/chatgpt/skills/topclimat58-site/
COPY chatgpt/skills/topclimat58-site-code/SKILL.md /app/chatgpt/skills/topclimat58-site-code/SKILL.md
COPY chatgpt/skills/topclimat58-site-backup/SKILL.md /app/chatgpt/skills/topclimat58-site-backup/SKILL.md
COPY paseo/telegram-inbox/ /app/paseo/telegram-inbox/
RUN python3 -m workspace.max_local --package
COPY panel_i18n/ /app/panel_i18n/
COPY memory/static/exo2-*.woff2 memory/static/OFL.txt /app/workspace/static/
COPY tests/workspace/ /app/tests/
USER 1000:1000
CMD ["python3", "-m", "uvicorn", "workspace.app:app", "--host", "0.0.0.0", "--port", "8090", "--no-access-log"]

FROM nousresearch/hermes-agent@sha256:adb7890916de63245523492be8f68f9d2095fecbec4e2a6dab7960381f0fc002 AS hermes
ENV PYTHONPATH=/opt/hermes:/opt/x-crm-ai
# Our runner owns gateway restarts. The upstream boot reconciler would also
# restore a second gateway from the persistent profile after container restart.
# Keep upstream init and privilege dropping, but disable that competing owner.
RUN rm /etc/cont-init.d/02-reconcile-profiles
COPY workspace/hermes_runner.py workspace/mcp_server.py workspace/client_mcp.py memory/business_tools.py /opt/x-crm-ai/
COPY workspace/assistant_models.py workspace/hermes_models.py /opt/x-crm-ai/
COPY workspace/dialog_model.py /opt/x-crm-ai/
COPY workspace/prompts/ /opt/x-crm-ai/prompts/
COPY tests/probe_hermes.py /opt/x-crm-ai/
CMD ["/opt/hermes/.venv/bin/python", "/opt/x-crm-ai/hermes_runner.py"]

FROM ghcr.io/vectorize-io/hindsight-api:1.2.0@sha256:ef1a5ac515a7652fbff605277d44a39e7616e421503c61841189e63ef6db6705 AS hindsight-base

FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS retrieval-model
COPY ops/install-memory-model.py /tmp/install-memory-model.py
RUN --mount=type=secret,id=model_ca_bundle \
    if [ -s /run/secrets/model_ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/model_ca_bundle; fi; \
    python3 /tmp/install-memory-model.py /models/e5-small

FROM hindsight-base
ENV PYTHONPATH=/opt/x-crm-ai HINDSIGHT_API_LLM_PROVIDER=none
COPY --from=device-login /tmp/codex /usr/local/bin/codex
COPY --from=hindsight-base /app/start-all.sh /app/start-all-upstream.sh
COPY --chmod=0755 ops/start-hindsight.sh /app/start-all.sh
COPY --from=retrieval-model /models/e5-small/ /opt/x-crm-ai/models/e5-small/
COPY memory/retrieval_profile.py scripts/migrate_memory_search.py /opt/x-crm-ai/
COPY memory/paseo_service.py memory/chat_files.py memory/auth.py memory/plan_ui.py memory/bank_admin.py memory/model_settings.py memory/maintenance_ui.py /opt/x-crm-ai/
# Site owner (write) tools: Hindsight MCP for the owner's ChatGPT only, never the Hermes image.
COPY memory/business_tools.py memory/site_owner_tools.py memory/invitation_tools.py /opt/x-crm-ai/
COPY memory/catalog_llm.py workspace/catalog_schema.py workspace/client_schema.py /opt/x-crm-ai/
COPY memory/bank_defaults.py memory/telegram_guard.py /opt/x-crm-ai/
COPY workspace/memory_events.py workspace/messenger_sources.py /opt/x-crm-ai/
COPY memory/static/ /opt/x-crm-ai/static/
COPY panel_i18n/ /opt/x-crm-ai/panel_i18n/
COPY tests/ /opt/x-crm-ai/tests/
