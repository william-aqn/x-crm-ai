"""Reload atomic manager rights without restarting clients' calendar connections."""
import os
import threading
from radicale.rights import BaseRights
from radicale.rights.from_file import Rights as FileRights


class Rights(BaseRights):
    def __init__(self, configuration):
        super().__init__(configuration)
        self.configuration = configuration
        self.path = configuration.get('rights', 'file')
        self.stamp = None
        self.delegate = None
        self.mutex = threading.Lock()

    def authorization(self, user, user_groups, path):
        with self.mutex:
            try:
                info = os.stat(self.path)
                stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
                if stamp != self.stamp:
                    self.delegate = FileRights(self.configuration)
                    self.stamp = stamp
                return self.delegate.authorization(user, user_groups, path)
            except (OSError, ValueError, RuntimeError):
                return ''
