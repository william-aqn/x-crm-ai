"""A quiesced volume snapshot: only restorable regular files, never symlink targets."""
import sys
import tarfile
from pathlib import Path

root = Path('/source')
excluded = {'logs', '__pycache__', '.cache', 'cache', 'tmp', '.sign-in', '.model', 'node_modules'}
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|gz') as archive:
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if path.is_symlink() or any(p in excluded for p in relative.parts):
            continue
        if path.is_file() or path.is_dir():
            archive.add(path, arcname=str(relative), recursive=False)
