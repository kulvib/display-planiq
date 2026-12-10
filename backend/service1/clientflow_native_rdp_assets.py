"""Exact build artifact from the serving image; not the release storage disk."""
import hashlib
import os
from pathlib import Path
import stat

PATH=Path("/opt/display/native-rdp-qualification.tar")
MAX_ARCHIVE=24*1024*1024


def read_archive(path=PATH):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022
                or not 0<info.st_size<=MAX_ARCHIVE):
            raise ValueError("Untrusted native RDP browser build")
        raw=stream.read(MAX_ARCHIVE+1)
        if len(raw)!=info.st_size:
            raise ValueError("Native RDP browser build changed")
    return raw,{"asset_size":len(raw),"asset_sha256":hashlib.sha256(raw).hexdigest()}
