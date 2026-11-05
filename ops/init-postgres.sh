#!/usr/bin/env bash
set -Eeuo pipefail
export AUTH_PASSWORD=$(cat /run/secrets/auth_password)
export HINDSIGHT_PASSWORD=$(cat /run/secrets/hindsight_password)
psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
\getenv auth_password AUTH_PASSWORD
\getenv hs_password HINDSIGHT_PASSWORD
SELECT format('CREATE ROLE x_crm_ai_auth LOGIN PASSWORD %L', :'auth_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='x_crm_ai_auth') \gexec
SELECT format('CREATE ROLE hindsight LOGIN PASSWORD %L', :'hs_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='hindsight') \gexec
SELECT 'CREATE DATABASE x_crm_ai_auth OWNER x_crm_ai_auth'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='x_crm_ai_auth') \gexec
SELECT 'CREATE DATABASE hindsight OWNER hindsight'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='hindsight') \gexec
REVOKE ALL ON DATABASE x_crm_ai_auth, hindsight FROM PUBLIC;
\connect hindsight
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
