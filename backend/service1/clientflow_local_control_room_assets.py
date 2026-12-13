"""Read the exact immutable backend-image local qualification build."""
import hashlib
import os
from pathlib import Path
import stat

PATH = Path("/opt/display/local-control-room-qualification.tar")
MAX_ARCHIVE = 4 * 1024 * 1024


def read_archive(path=PATH):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or not 0 < info.st_size <= MAX_ARCHIVE):
            raise ValueError("Untrusted local Control Room build")
        raw = stream.read(MAX_ARCHIVE + 1)
        if len(raw) != info.st_size:
            raise ValueError("Local Control Room build changed")
    return raw, hashlib.sha256(raw).hexdigest()
