"""Finite in-memory archive contract for private Control Room browser assets."""
import hashlib
import io
import re
import tarfile

MAX_ARCHIVE = 4 * 1024 * 1024
MAX_FILES = 32
ENTRY = "qualification-control-room.html"
OBSERVER = "assets/local-control-observer.js"


def require(ok):
    if not ok:
        raise ValueError("Invalid local Control Room asset package")


def asset_name(name):
    return isinstance(name, str) and (name == ENTRY or
        re.fullmatch(r"assets/[A-Za-z0-9_-]+\.(?:js|css)", name) is not None)


def validate_archive(raw, *, size, sha256):
    require(type(raw) is bytes and type(size) is int and 0 < size <= MAX_ARCHIVE
            and len(raw) == size and isinstance(sha256, str)
            and re.fullmatch(r"[a-f0-9]{64}", sha256) is not None
            and hashlib.sha256(raw).hexdigest() == sha256)
    result = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for member in archive:
            require(len(result) < MAX_FILES and member.isfile()
                    and asset_name(member.name) and member.name not in result
                    and 0 < member.size <= MAX_ARCHIVE
                    and not member.pax_headers and not member.sparse)
            total += member.size
            require(total <= MAX_ARCHIVE)
            with archive.extractfile(member) as stream:
                data = stream.read(member.size + 1)
            require(len(data) == member.size)
            result[member.name] = data
    require(ENTRY in result and OBSERVER in result
            and any(n != OBSERVER and n.startswith("assets/") and n.endswith(".js") for n in result))
    return result
