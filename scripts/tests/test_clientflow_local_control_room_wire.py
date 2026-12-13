import time

import pytest

from clientflow_runtime import local_control_room_wire as wire


def test_local_job_requires_exact_bounded_contract():
    valid = {"type": "local_control_job", "asset_size": 10240, "asset_sha256": "a"*64,
             "deadline": time.monotonic()+120}
    assert wire.validate_job(valid) == valid
    for changes in ({"asset_size": 0}, {"asset_size": wire.MAX_ARCHIVE+1},
                    {"deadline": time.monotonic()-1}, {"deadline": time.monotonic()+181},
                    {"asset_sha256": "x"*64}, {"lease": "private"}, {"url": "https://example.invalid"}):
        with pytest.raises(ValueError):
            wire.validate_job({**valid, **changes})


def test_worker_result_never_claims_authority():
    valid = {**{k: True for k in wire.TRUE_FIELDS}, **{k: False for k in wire.FALSE_FIELDS},
             **{k: "a"*64 for k in wire.DIGEST_FIELDS}}
    assert wire.validate_result(valid) == valid
    for key in valid:
        with pytest.raises(ValueError):
            wire.validate_result({**valid, key: not valid[key]})
    with pytest.raises(ValueError):
        wire.validate_result({**valid, "lease": "private"})


def test_local_projection_denies_duplicate_keys_nonfinite_and_wrong_sequence():
    for raw in (b'{"sequence":1,"sequence":2}', b'{"sequence":NaN}', b'{"sequence":true}',
                b'{"sequence":2}', b'x'*(wire.MAX_PROJECTION+1)):
        with pytest.raises(ValueError):
            wire.decode_projection(raw, 1)


def test_projection_digest_is_canonical_and_binds_the_actual_values():
    assert wire.projection_digest({"b": 1, "a": "æ"}) == wire.projection_digest({"a": "æ", "b": 1})
    assert wire.projection_digest({"b": 1, "a": "æ"}) != wire.projection_digest({"b": 2, "a": "æ"})
