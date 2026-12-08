"""Verify the shipped Compose boundaries with synthetic settings and no running accounts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'compose.yaml', root / 'compose.yaml')
        secrets = root / 'secrets'
        secrets.mkdir()
        (secrets / 'identity.env').touch()
        env = {**os.environ, 'MCP_DOMAIN': 'fixture.example.test', 'AUTH_UID': '1000', 'AUTH_GID': '1000'}
        config = subprocess.check_output(['docker', 'compose', '-p', 'xcrm-scope-probe', '-f', 'compose.yaml',
                                         'config', '--format', 'json'], cwd=tmp, env=env)
    services = json.loads(config)['services']
    def holders(source):
        return {name for name, service in services.items()
                if any(v.get('source') == source for v in service.get('volumes', []))}
    assert holders('account_ipc') == {'work-accounts', 'workspace', 'workspace-init'}
    assert holders('dialog_model_ipc') == {'dialog-model', 'hermes-client', 'workspace-init'}
    assert services['workspace-init']['network_mode'] == 'none'
    for service_name, network in [('work-accounts','account_egress'), ('dialog-model','dialog_model_egress')]:
        service = services[service_name]
        assert service['user'] == '1000:1000' and service['read_only'] and 'ALL' in service['cap_drop']
        assert not any(service.get(field) for field in ('ports','secrets','privileged','pid'))
        assert {k for k, s in services.items() if network in s.get('networks', {})} == {service_name}
        assert set(service['networks']) == {network}
    mounts = lambda name: {v['target']: v for v in services[name]['volumes']}
    assert set(mounts('dialog-model')) == {'/run/xcrm-dialog-model'}
    assert set(mounts('work-accounts')) == {'/accounts', '/run/xcrm-accounts'}
    assert mounts('workspace')['/run/xcrm-accounts']['read_only']
    assert mounts('hermes-client')['/run/xcrm-dialog-model']['read_only']
    print('Work-account credentials, connector socket, model socket and service networks are isolated.')


if __name__ == '__main__':
    main()
