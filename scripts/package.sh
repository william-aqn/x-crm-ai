#!/usr/bin/env bash
# Source distribution for a release. Keep private files, local databases and .git outside the context.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
# Git Bash reflects the installer's private umask in source modes. The container
# runs as a different UID and must be able to read every file in this allowlist.
tar --mode='a+rX,u+w,go-w' -czf - -- .dockerignore .gitattributes .gitignore .github/workflows/*.yml \
    AGENTS.md BACKUP.md Dockerfile LICENSE readme.md readme_ru.md compose.yaml \
    panel_i18n/*.py panel_i18n/*.json chatgpt/skills/*/SKILL.md chatgpt/skills/topclimat58-site/paseo-import.md \
    paseo/telegram-inbox/{paseo-plugin.json,package.json,package-lock.json,tsconfig.json,OVERVIEW.md,OVERVIEW.ru.md,index.server.ts,index.client.tsx,client/*.tsx,client/*.ts,client/qrcode.js,client/relay-link.js,server/*.ts,server/bcrypt.js,shared/*.ts} \
    memory/*.py memory/static/* workspace/*.py workspace/*.txt workspace/*.conf workspace/max-root-ca.crt workspace/static/* workspace/prompts/*.md \
    tests/*.py tests/maintenance/*.py tests/workspace/*.py ops/Caddyfile ops/*.cfg ops/*.in ops/*.py ops/*.sh scripts/*.sh scripts/*.py
