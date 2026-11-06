"""Initialize only the named application volumes, before dropping privileges."""
import os
from pathlib import Path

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
