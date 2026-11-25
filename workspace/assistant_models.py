"""Owner model choices, independently versioned for each Hermes profile."""
import hashlib
import hmac
import json
import re

EFFORTS = ('none', 'low', 'medium', 'high', 'xhigh', 'max')
ROLES = ('staff', 'client')
DEFAULT = {'model': 'gpt-6-luna', 'effort': None}


class ModelInputError(ValueError):
    """The shared validator reports a message code to the board or Hermes."""


class ModelConflict(ModelInputError):
    pass


def validate_choice(data):
    if not isinstance(data, dict) or set(data) != {'model', 'effort'}:
        raise ModelInputError('model.invalid')
    model, effort = data['model'], data['effort']
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}', model):
        raise ModelInputError('model.select_from_list')
    if effort is not None and (not isinstance(effort, str) or effort not in EFFORTS):
        raise ModelInputError('model.invalid_effort')
    return {'model': model, 'effort': effort}


def model_info(state, role):
    if role not in ROLES:
        raise ModelInputError('assistants.unknown')
    choice = validate_choice(state.get('assistant_models', {}).get(role, DEFAULT))
    revision = hashlib.sha256(json.dumps(choice, sort_keys=True).encode()).hexdigest()
    return {'model_choice': choice, 'model_revision': revision}


def proposed_model(state, role, data):
    if not isinstance(data, dict) or set(data) != {'revision', 'model', 'effort'}:
        raise ModelInputError('model.invalid')
    if (not isinstance(data['revision'], str) or not re.fullmatch(r'[0-9a-f]{64}', data['revision'])
            or not hmac.compare_digest(data['revision'], model_info(state, role)['model_revision'])):
        raise ModelConflict('model.edit_conflict')
    return validate_choice({k: data[k] for k in ('model', 'effort')})


def save_model(state, role, data):
    # Called only after a successful native provider check. Recheck revision at commit.
    choice = proposed_model(state, role, data)
    changed = choice != model_info(state, role)['model_choice']
    if changed:
        state.setdefault('assistant_models', {})[role] = choice
        key = 'hermes_revision' if role == 'staff' else 'client_revision'
        state[key] += 1
    return {'saved': True, 'changed': changed, **model_info(state, role)}
