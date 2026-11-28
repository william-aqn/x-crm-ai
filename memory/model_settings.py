"""Model choices for the single-owner, subscription-backed Hindsight deployment."""
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from panel_i18n import settings_text


MODEL_ENV = "HINDSIGHT_API_LLM_MODEL"
EFFORT_ENV = "HINDSIGHT_API_LLM_REASONING_EFFORT"
MODEL_FILE = "x-crm-ai-model.json"
PLAN_DISABLED_FILE = "x-crm-ai-plan-disabled"
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")
# Hindsight calls Responses directly. Codex's multi-agent "ultra" mode is a client workflow.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ModelChoice:
    model: str
    effort: str | None

    @classmethod
    def running(cls):
        from hindsight_api.config import PROVIDER_DEFAULT_MODELS

        return cls(os.getenv(MODEL_ENV) or PROVIDER_DEFAULT_MODELS["openai-codex"], os.getenv(EFFORT_ENV) or None)

    def effort_label(self):
        if self.effort:
            return self.effort
        # Codex's suggested client effort can differ from the Responses server default.
        if self.model in ("gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-6-luna",
                         "gpt-6-sol", "gpt-6.1-sol", "gpt-6.1-terra"):
            return settings_text("model.medium_default")
        return settings_text("model.default_label")

    def save(self, home, expected):
        directory = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        staging = None
        try:
            # Another API process can finish its verification before this one.
            fcntl.flock(directory, fcntl.LOCK_EX)
            previous = saved_model(home)
            if previous is not None and previous != expected:
                raise ValueError("Model settings changed during verification")
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=home, prefix=".model-", delete=False) as f:
                staging = Path(f.name)
                json.dump(asdict(self), f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(staging, home / MODEL_FILE)
            os.fsync(directory)
        finally:
            os.close(directory)
            if staging is not None:
                staging.unlink(missing_ok=True)


def saved_model(home):
    try:
        choice = ModelChoice(**json.loads((home / MODEL_FILE).read_text(encoding="utf-8")))
        if not MODEL_ID.fullmatch(choice.model) or (choice.effort is not None and choice.effort not in EFFORTS):
            raise ValueError("Invalid model choice")
        return choice
    except FileNotFoundError:
        return None
    except (ValueError, TypeError):
        print("Cannot read the saved model choice; using the configured server defaults.", file=sys.stderr)
        return None


def apply_saved_model(home, env):
    if env.get("HINDSIGHT_API_LLM_PROVIDER") != "openai-codex":
        return
    try:
        choice = saved_model(home)
    except OSError:
        print("Cannot access saved model settings; using the configured server defaults.", file=sys.stderr)
        return
    if choice is None:
        return
    env[MODEL_ENV] = choice.model
    if choice.effort is None:
        env.pop(EFFORT_ENV, None)
    else:
        env[EFFORT_ENV] = choice.effort


def apply_subscription_state(home, env):
    if (home / PLAN_DISABLED_FILE).exists():
        # A provider finishing an OAuth refresh during shutdown can recreate auth.json.
        # Keep the explicit disconnect until a new login has been verified.
        env["HINDSIGHT_API_LLM_PROVIDER"] = "none"
        (home / "auth.json").unlink(missing_ok=True)


def available_models(home):
    result = subprocess.run(
        ["/usr/local/bin/codex", "debug", "models"], env={**os.environ, "CODEX_HOME": str(home)},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=12,
    )
    catalog = {}
    for entry in json.loads(result.stdout)["models"]:
        slug = entry["slug"]
        if entry.get("visibility") == "list" and MODEL_ID.fullmatch(slug):
            levels = {level["effort"] for level in entry.get("supported_reasoning_levels", [])}
            catalog[slug] = tuple(effort for effort in EFFORTS if effort in levels)
    return catalog


if __name__ == "__main__":
    import asyncio
    from retrieval_profile import configure

    home = Path(os.getenv("HINDSIGHT_API_LLM_CODEX_HOME", "/var/lib/hindsight/codex"))
    apply_subscription_state(home, os.environ)
    apply_saved_model(home, os.environ)
    allowed = os.environ.get('HINDSIGHT_API_WEBHOOK_ALLOWED_HOSTS', '').split(',')
    os.environ['HINDSIGHT_API_WEBHOOK_ALLOWED_HOSTS'] = ','.join(dict.fromkeys([v for v in allowed if v] + ['workspace']))
    asyncio.run(configure(os.environ))
    os.execv("/app/start-all-upstream.sh", ["/app/start-all-upstream.sh", *sys.argv[1:]])
