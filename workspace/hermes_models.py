"""Isolated model discovery/check using this Hermes profile's own Codex login.

The runner invokes this as a bounded subprocess. No customer history, real tools,
original documents or provider error text is returned to the panel.
"""
import json
import sys

import httpx

try:
    from .assistant_models import EFFORTS, validate_choice
except ImportError:
    from assistant_models import EFFORTS, validate_choice


def catalog():
    from hermes_cli.auth_codex import resolve_codex_runtime_credentials
    from agent.codex_headers import codex_account_headers
    from agent.model_metadata import fetch_codex_catalog_entries
    from agent.reasoning_effort import codex_supported_efforts
    credentials = resolve_codex_runtime_credentials()
    headers = {'Authorization': 'Bearer ' + credentials['api_key'], **codex_account_headers(credentials['api_key'])}
    with httpx.Client(timeout=10) as client:
        entries, status = fetch_codex_catalog_entries(
            lambda url: client.get(url, headers=headers), base_url=credentials['base_url'])
    if status != 200 or not entries:
        raise ValueError('catalog_unavailable')
    models = []
    for entry in entries:
        slug = entry.get('slug')
        if entry.get('visibility') in ('hide', 'hidden'):
            continue
        try:
            validate_choice({'model': slug, 'effort': None})
        except ValueError:
            continue
        offered = {v.get('effort') for v in entry.get('supported_reasoning_levels', []) if isinstance(v, dict)}
        # Avoid Hermes silently clamping a higher setting to a lower wire value.
        levels = [v for v in EFFORTS if v in offered and v in codex_supported_efforts(slug)]
        models.append({'id': slug, 'name': str(entry.get('display_name') or slug)[:100], 'efforts': levels})
    if not models:
        raise ValueError('catalog_unavailable')
    return models, credentials


def verify(choice):
    from openai import OpenAI
    from agent.codex_headers import apply_required_codex_headers
    choice = validate_choice(choice)
    models, credentials = catalog()
    model = next((m for m in models if m['id'] == choice['model']), None)
    if model is None or choice['effort'] is not None and choice['effort'] not in model['efforts']:
        return {'ok': False, 'error': 'unsupported_choice'}
    options = {'api_key': credentials['api_key'], 'base_url': credentials['base_url'], 'timeout': 35, 'max_retries': 0}
    apply_required_codex_headers(options, access_token=credentials['api_key'], base_url=credentials['base_url'])
    request = {'model': choice['model'], 'store': False, 'stream': True,
        'instructions': 'Call configuration_check with value verified. This is a configuration test.',
        'input': [{'role': 'user', 'content': 'Verify configuration.'}],
        'tools': [{'type': 'function', 'name': 'configuration_check', 'description': 'Confirm configuration.',
                   'parameters': {'type': 'object', 'properties': {'value': {'type': 'string', 'enum': ['verified']}},
                                  'required': ['value'], 'additionalProperties': False}, 'strict': True}],
        'tool_choice': {'type': 'function', 'name': 'configuration_check'}}
    if choice['effort'] is not None:
        request['reasoning'] = {'effort': choice['effort']}
    # No tool is executed. A completed synthetic function call checks tool support too.
    with OpenAI(**options) as client, client.responses.create(**request) as stream:
        for event in stream:
            if event.type == 'response.completed':
                result = event.response
                calls = [v for v in result.output if v.type == 'function_call']
                if (result.status == 'completed' and len(calls) == 1
                        and calls[0].name == 'configuration_check'
                        and json.loads(calls[0].arguments) == {'value': 'verified'}):
                    return {'ok': True, **choice}
                break
    return {'ok': False, 'error': 'check_failed'}


def main():
    try:
        command = sys.argv[1]
        result = {'ok': True, 'models': catalog()[0]} if command == 'catalog' else verify(json.loads(sys.stdin.read(2048)))
    except Exception:
        # Never serialize provider exceptions: they may contain headers or account data.
        result = {'ok': False, 'error': 'provider_unavailable'}
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
