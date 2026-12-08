"""Initialize only the named application volumes, before dropping privileges."""
import os
from pathlib import Path

for socket_dir in map(Path, ('/run/xcrm-relay', '/run/xcrm-accounts', '/run/xcrm-dialog-model')):
    if socket_dir.is_dir():
        os.chown(socket_dir, 1000, 1000)
        socket_dir.chmod(0o700)

for directory in ('/data', '/hermes-staff', '/hermes-client'):
    root = Path(directory)
    root.mkdir(exist_ok=True)
    os.chown(root, 1000, 1000)
    for p in root.rglob('*'):
        if not p.is_symlink():
            os.chown(p, 1000, 1000)
os.setgid(1000)
os.setuid(1000)
os.umask(0o077)
from workspace.state import Store
Store().initialize()
