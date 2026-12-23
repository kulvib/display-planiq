"""Bounded local wire contract for the credential-free browser worker."""
import hashlib
import json
import re
import struct
import uuid

SOCKET = "/run/clientflow/livestream-browser-qualification.sock"
CAPABILITY = "browser_playback_marker_probe"
MAX_ITEM = 8 * 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
MAX_HEADER = 32768
REQUIRED = {"hls.js","frame.mjs","proof.mjs","index.m3u8"}


def require(ok):
    if not ok:
        raise ValueError("Invalid browser qualification contract")


def canonical_uuid(value):
    try:
        return isinstance(value,str) and str(uuid.UUID(value)) == value
    except (ValueError,TypeError,AttributeError):
        return False


def marker_for_nonce(nonce):
    """Balanced synthetic pattern, unique to this server-owned browser job."""
    if not isinstance(nonce,str) or not re.fullmatch(r"[a-f0-9]{64}",nonce):
        raise ValueError("Invalid browser qualification nonce")
    for retry in range(256):
        raw=hashlib.sha256(f"clientflow-hls-marker-v1:{nonce}:{retry}".encode("ascii")).digest()
        marker=format(int.from_bytes(raw[:3],"big"),"024b")
        if 6<=marker.count("1")<=18:
            return marker
    raise ValueError("Unable to derive balanced browser qualification marker")


def validate_header(value):
    require(isinstance(value,dict) and set(value) == {"job_id","nonce","generation_id","width","height","assets"}
        and canonical_uuid(value["job_id"]) and canonical_uuid(value["generation_id"])
        and isinstance(value["nonce"],str) and re.fullmatch(r"[a-f0-9]{64}",value["nonce"])
        and all(type(value[k]) is int and 16 <= value[k] <= 8192 for k in ("width","height"))
        and value["width"]*value["height"] <= 32*1024*1024
        and isinstance(value["assets"],list) and 7 <= len(value["assets"]) <= 9)
    names = set()
    total = 0
    media = []
    for item in value["assets"]:
        require(isinstance(item,dict) and set(item) == {"name","size","sha256"}
            and isinstance(item["name"],str) and item["name"] not in names
            and type(item["size"]) is int and 0 < item["size"] <= MAX_ITEM
            and isinstance(item["sha256"],str) and re.fullmatch(r"[a-f0-9]{64}",item["sha256"]))
        name = item["name"]
        require(name in REQUIRED | {"init.mp4"} or re.fullmatch(r"segment-[0-9]{9}\.(?:ts|m4s)",name))
        if name.startswith("segment-"):
            media.append(name)
        names.add(name)
        total += item["size"]
    require(REQUIRED <= names and 3 <= len(media) <= 4 and total <= MAX_TOTAL
            and len({name.rsplit(".",1)[1] for name in media}) == 1
            and ("init.mp4" in names) == media[0].endswith(".m4s"))
    sequence = [int(name[8:17]) for name in media]
    require(sequence == list(range(sequence[0],sequence[0]+len(sequence))))
    return value


def validate_metrics(value, header):
    require(isinstance(value,dict) and set(value) == {"width","height","presented_frames",
        "media_advance_ms","decoded_frames","nonuniform_frames","marker_frames","object_fit"}
        and all(type(value[k]) is int for k in ("width","height","presented_frames","media_advance_ms","decoded_frames","nonuniform_frames","marker_frames"))
        and value["width"] == header["width"] and value["height"] == header["height"]
        and 3 <= value["marker_frames"] == value["nonuniform_frames"] <= value["presented_frames"] <= value["decoded_frames"] <= 2000
        and 200 <= value["media_advance_ms"] <= 20000
        and value["object_fit"] == "contain")
    return value


def recv_exact(sock, size):
    out = bytearray()
    while len(out) < size:
        part = sock.recv(min(65536,size-len(out)))
        if not part:
            raise OSError("Truncated local browser qualification packet")
        out.extend(part)
    return bytes(out)


def send_json(sock, value):
    data = json.dumps(value,ensure_ascii=True,separators=(",",":"),allow_nan=False).encode("ascii")
    require(0 < len(data) <= MAX_HEADER)
    sock.sendall(struct.pack("!I",len(data))+data)


def read_json(sock):
    size = struct.unpack("!I",recv_exact(sock,4))[0]
    require(0 < size <= MAX_HEADER)
    return json.loads(recv_exact(sock,size))


def verify_asset(item, data):
    require(isinstance(data,bytes) and len(data) == item["size"]
            and hashlib.sha256(data).hexdigest() == item["sha256"])
    return data


def unpack_bundle(header, data):
    """Validate all exact ordered bytes before forwarding any to the worker."""
    validate_header(header)
    require(isinstance(data,bytes) and len(data)==sum(item["size"] for item in header["assets"]))
    offset=0
    view=memoryview(data)
    for item in header["assets"]:
        end=offset+item["size"]
        require(hashlib.sha256(view[offset:end]).hexdigest()==item["sha256"])
        offset=end
    return view


def asset_fingerprint(header):
    return hashlib.sha256(json.dumps(header["assets"],sort_keys=True,separators=(",",":"),
        ensure_ascii=True).encode("ascii")).hexdigest()
