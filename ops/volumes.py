"""Keep restored Docker volumes when refreshing host configuration."""
import json
import re
import sys
from pathlib import Path

import yaml


def apply(stack):
    mapping = stack / '.volume-map.json'
    if not mapping.exists():
        return
    values = json.loads(mapping.read_text())
    keys = {'postgres_data', 'caddy_data', 'caddy_config', 'portainer_data'}
    extended = keys | {'calendar_data', 'hermes_staff_data', 'hermes_client_data'}
    if set(values) not in (keys, extended) or any(not re.fullmatch(r'x-crm-ai_restore_[0-9a-f]{32}_' + key, name)
                                 for key, name in values.items()):
        raise ValueError('Invalid restored volume map.')
    path = stack / 'compose.yaml'
    data = yaml.safe_load(path.read_text())
    for key, name in values.items():
        data['volumes'][key] = {'name': name, 'external': True}
    path.write_text(yaml.safe_dump(data, sort_keys=False))


if __name__ == '__main__':
    apply(Path(sys.argv[1]))
