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


def test_control_room_scheduler_preserves_legacy_and_requires_fresh_positive_hint(monkeypatch):
    from clientflow_runtime import local_control_room_agent as agent
    clock=[100.0]
    monkeypatch.setattr(agent.time,"monotonic",lambda:clock[0])
    started=[]
    class Thread:
        def __init__(self,*,target,args,name,daemon):
            self.target,self.args=target,args
        def start(self):
            started.append(self.args)
        def is_alive(self):
            return False
    monkeypatch.setattr(agent.threading,"Thread",Thread)
    scheduler=agent.Scheduler(object())
    assert scheduler.maybe_start(ready=False,full_checkpoint=True) is False
    assert scheduler.maybe_start(ready=None,full_checkpoint=False) is False
    assert scheduler.maybe_start(ready=True,full_checkpoint=False) is True
    assert started==[(True,)] and scheduler.next_at==580
    assert scheduler.maybe_start(ready=True,full_checkpoint=True) is False
    clock[0]=580
    assert scheduler.maybe_start(ready=None,full_checkpoint=True) is True
    assert started[-1]==(False,)


@pytest.mark.parametrize("failure, hinted, expected", [
    ("initial",True,115),("initial",False,580),("later",True,580),("success",True,580)])
def test_control_room_retry_only_for_explicit_prelease_pending(monkeypatch,failure,hinted,expected):
    from clientflow_runtime import local_control_room_agent as agent
    monkeypatch.setattr(agent.time,"monotonic",lambda:100.0)
    async def run(_):
        if failure=="initial":
            raise agent.InitialReadPending("pending")
        if failure=="later":
            raise agent.Pending("later pending")
    monkeypatch.setattr(agent,"run_job",run)
    scheduler=agent.Scheduler(object())
    scheduler.next_at=580
    scheduler._run(hinted)
    assert scheduler.next_at==expected
    assert scheduler.maybe_start(ready=False,full_checkpoint=True) is False


def test_versioned_result_requires_both_exact_rendered_domain_sets_and_document():
    from copy import deepcopy
    legacy = {**{k: True for k in wire.TRUE_FIELDS}, **{k: False for k in wire.FALSE_FIELDS},
              **{k: "a"*64 for k in wire.DIGEST_FIELDS}}
    valid = dict(legacy, schema_version=2, same_document_verified=True,
                 first_domains=dict.fromkeys(wire.DOMAINS, True),
                 last_domains=dict.fromkeys(wire.DOMAINS, True))
    assert wire.validate_result(legacy) == legacy
    assert wire.validate_result(valid) == valid
    changes = [dict(valid, schema_version=1), dict(valid, schema_version=True),
               dict(valid, same_document_verified=False), dict(valid, physical_qualification=True)]
    for phase in ("first_domains", "last_domains"):
        for name in wire.DOMAINS:
            bad = deepcopy(valid)
            bad[phase][name] = False
            changes.append(bad)
            bad = deepcopy(valid)
            del bad[phase][name]
            changes.append(bad)
        bad = deepcopy(valid)
        bad[phase]["extra"] = True
        changes.append(bad)
    for bad in changes:
        with pytest.raises(ValueError):
            wire.validate_result(bad)
