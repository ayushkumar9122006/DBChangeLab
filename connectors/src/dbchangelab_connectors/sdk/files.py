"""Private temporary files for drivers that only accept file paths (CA bundles)."""

from __future__ import annotations

import contextlib
import os
import tempfile


class PrivateTempFiles:
    """Creates 0600 files in a private 0700 directory; ``cleanup`` removes them."""

    def __init__(self) -> None:
        self._dir: str | None = None

    def write(self, name: str, content: str) -> str:
        if self._dir is None:
            self._dir = tempfile.mkdtemp(prefix="dbcl-")
        path = os.path.join(self._dir, name)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(content)
        return path

    def cleanup(self) -> None:
        if self._dir is None:
            return
        for entry in os.listdir(self._dir):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(self._dir, entry))
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)
        self._dir = None
