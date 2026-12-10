"""Safe extraction of repository archives.

Only regular files and directories are extracted. Links, devices, absolute paths and
paths escaping the destination are skipped; file count and total size are bounded.
GitHub tarballs have a single top-level directory, which is stripped.
"""

from __future__ import annotations

import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class ArchiveError(Exception):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


@dataclass
class ExtractStats:
    files: int = 0
    bytes: int = 0
    skipped_links: int = 0
    skipped_unsafe: int = 0


def _relative(name: str) -> PurePosixPath | None:
    """Member path without the top-level directory; None when unsafe or the top itself."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name:
        return None
    parts = path.parts[1:]
    if not parts:
        return None
    return PurePosixPath(*parts)


def extract(archive: Path, dest: Path, *, max_files: int, max_bytes: int) -> ExtractStats:
    stats = ExtractStats()
    dest_resolved = dest.resolve()
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for member in tar:
                if member.issym() or member.islnk():
                    stats.skipped_links += 1
                    continue
                if not (member.isfile() or member.isdir()):
                    stats.skipped_unsafe += 1
                    continue
                relative = _relative(member.name)
                if relative is None:
                    if member.isfile():
                        stats.skipped_unsafe += 1
                    continue
                target = (dest / relative).resolve()
                if not target.is_relative_to(dest_resolved):
                    stats.skipped_unsafe += 1
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                stats.files += 1
                stats.bytes += member.size
                if stats.files > max_files:
                    raise ArchiveError(
                        "archive_too_large", f"The repository has more than {max_files} files."
                    )
                if stats.bytes > max_bytes:
                    raise ArchiveError(
                        "archive_too_large", f"The extracted repository exceeds {max_bytes} bytes."
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    continue
                with source, target.open("wb") as out:
                    remaining = member.size
                    while remaining > 0:
                        chunk = source.read(min(1 << 16, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                target.chmod(0o600)
    except (tarfile.TarError, EOFError, OSError) as exc:
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError(
            "invalid_archive", f"The repository archive could not be read ({type(exc).__name__})."
        ) from exc
    return stats
