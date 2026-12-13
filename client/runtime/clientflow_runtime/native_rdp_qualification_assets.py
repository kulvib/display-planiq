"""Strict, finite, in-memory browser package contract shared by build and worker.

No extraction, symlinks, arbitrary filesystem paths, remote URLs, credentials or
unbounded compression. Only the exact production viewer and dedicated entry.
"""
import hashlib
import io
import re
import tarfile

MAX_ARCHIVE=24*1024*1024
MAX_FILES=32
REQUIRED=frozenset({"qualification.html","coordinated-livestream.html","native-rdp/viewer.html","native-rdp/viewer.js",
    "native-rdp/viewport-fit.js","native-rdp/transport-probe.js","native-rdp/https-port.js",
    "native-rdp/sdl-freerdp.js","native-rdp/sdl-freerdp.wasm"})
PINNED={
    "native-rdp/sdl-freerdp.js":(269234,"c7d0a7e20a7b6473c5743892086b00dfb096807b8386adf992ab294867ad8112"),
    "native-rdp/sdl-freerdp.wasm":(11086426,"f5cfa907421b47c3ed6acdee329f5ebda7e9279c4a5972e02139dc8e2fe6f315"),
}


def require(ok):
    if not ok:
        raise ValueError("Invalid native RDP qualification asset package")


def asset_name(name):
    return isinstance(name,str) and (name in REQUIRED or re.fullmatch(r"assets/[A-Za-z0-9_-]+\.(?:js|css)",name) is not None)


def validate_archive(raw, *, size, sha256):
    require(type(raw) is bytes and type(size) is int and 0<size<=MAX_ARCHIVE
            and len(raw)==size and isinstance(sha256,str) and re.fullmatch(r"[a-f0-9]{64}",sha256)
            and hashlib.sha256(raw).hexdigest()==sha256)
    result={}
    total=0
    with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as tar:
        for member in tar:
            require(len(result)<MAX_FILES and member.isfile() and asset_name(member.name)
                    and member.name not in result and 0<member.size<=MAX_ARCHIVE
                    and not member.pax_headers and not member.sparse)
            total+=member.size
            require(total<=MAX_ARCHIVE)
            with tar.extractfile(member) as f:
                data=f.read(member.size+1)
            require(len(data)==member.size)
            if member.name in PINNED:
                require((len(data),hashlib.sha256(data).hexdigest())==PINNED[member.name])
            result[member.name]=data
    require(REQUIRED<=set(result) and any(n.startswith("assets/") and n.endswith(".js") for n in result))
    return result
