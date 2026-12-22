"""Fixed local Control Room wire contract. No credential, URL or lease."""
import hashlib
import json
import math
from pathlib import Path
import re
import time

from .local_control_room_assets import MAX_ARCHIVE, require

SOCKET = Path("/run/clientflow/local-control-room.sock")
CAPABILITY = "local_control_room_browser_probe"
MAX_PROJECTION = 16384
TRUE_FIELDS = {"rendered_first", "rendered_second", "measured_pair", "cleanup_verified"}
FALSE_FIELDS = {"browser_qualification", "physical_qualification", "deployment_authorized", "promotion_authorized"}
DIGEST_FIELDS = {"first_projection_sha256", "last_projection_sha256"}
DOMAINS = {"system", "network", "configuration", "diagnostics", "update_inventory"}
V2_FIELDS = {"schema_version", "first_domains", "last_domains", "same_document_verified"}


def validate_domains(value):
    require(isinstance(value, dict) and set(value) == DOMAINS
            and all(v is True for v in value.values()))
    return dict(value)


def projection_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def validate_job(value):
    require(isinstance(value, dict) and set(value) == {"type", "asset_size", "asset_sha256", "deadline"}
            and value["type"] == "local_control_job"
            and type(value["asset_size"]) is int and 0 < value["asset_size"] <= MAX_ARCHIVE
            and isinstance(value["asset_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", value["asset_sha256"])
            and type(value["deadline"]) in (int, float) and math.isfinite(value["deadline"])
            and 0 < value["deadline"] - time.monotonic() <= 180)
    return value


def decode_projection(raw, sequence):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_PROJECTION)
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result
    def constant(_):
        raise ValueError("Nonfinite local projection")
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    require(isinstance(value, dict) and type(value.get("sequence")) is int and value["sequence"] == sequence
            and all(value.get(k) is False for k in FALSE_FIELDS))
    return value


def validate_result(value):
    legacy = TRUE_FIELDS | FALSE_FIELDS | DIGEST_FIELDS
    require(isinstance(value, dict) and set(value) in (legacy, legacy | V2_FIELDS)
            and all(value[k] is True for k in TRUE_FIELDS)
            and all(value[k] is False for k in FALSE_FIELDS)
            and all(isinstance(value[k], str) and re.fullmatch(r"[a-f0-9]{64}", value[k]) for k in DIGEST_FIELDS))
    if "schema_version" in value:
        require(type(value["schema_version"]) is int and value["schema_version"] == 2
                and value["same_document_verified"] is True)
        validate_domains(value["first_domains"])
        validate_domains(value["last_domains"])
    return value
