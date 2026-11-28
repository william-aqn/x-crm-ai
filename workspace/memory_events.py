import hashlib
import hmac
from pathlib import Path


URL = 'http://workspace:8090/internal/paseo/memory-event'
EVENTS = ['retain.completed', 'consolidation.completed']


def signing_key():
    key = Path('/run/secrets/workspace_key').read_bytes().strip()
    return hmac.new(key, b'xcrm/hindsight/events/v1', hashlib.sha256).hexdigest()


def signature(body):
    return 'sha256=' + hmac.new(signing_key().encode(), body, hashlib.sha256).hexdigest()
