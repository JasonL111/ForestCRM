"""Bounded reads underneath an explicit directory, without following links."""
import os
import stat
from pathlib import Path


def read_file(root: Path, relative: Path, limit: int) -> bytes:
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise OSError("invalid relative path")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        for component in relative.parts[:-1]:
            child = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        name = relative.name
        if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            raise OSError("not a regular file")
        fd = os.open(name, flags, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise OSError("unsafe file or size")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise OSError("file exceeds size limit")
        return data
