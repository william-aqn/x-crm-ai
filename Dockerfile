FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS device-login
COPY ops/install-codex.py /tmp/install-codex.py
RUN python3 /tmp/install-codex.py

FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS maintenance
RUN apt-get update && apt-get install -y --no-install-recommends \
    docker-cli docker-compose curl ca-certificates python3-pyzipper python3-boto3 python3-yaml \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONPATH=/opt/x-crm-ai X_CRM_AI_MAINTENANCE=1
COPY scripts/backup.py scripts/maintenance.py scripts/recovery.py /opt/x-crm-ai/
COPY tests/maintenance/ /opt/x-crm-ai/tests/
ENTRYPOINT ["/usr/bin/python3", "/opt/x-crm-ai/maintenance.py"]

FROM ghcr.io/vectorize-io/hindsight-api:1.2.0@sha256:ef1a5ac515a7652fbff605277d44a39e7616e421503c61841189e63ef6db6705 AS hindsight-base

FROM hindsight-base
ENV PYTHONPATH=/opt/x-crm-ai HINDSIGHT_API_LLM_PROVIDER=none
COPY --from=device-login /tmp/codex /usr/local/bin/codex
COPY --from=hindsight-base /app/start-all.sh /app/start-all-upstream.sh
COPY --chmod=0755 ops/start-hindsight.sh /app/start-all.sh
COPY memory/chat_files.py memory/auth.py memory/plan_ui.py memory/bank_admin.py memory/model_settings.py memory/maintenance_ui.py /opt/x-crm-ai/
COPY memory/static/ /opt/x-crm-ai/static/
COPY tests/ /opt/x-crm-ai/tests/
