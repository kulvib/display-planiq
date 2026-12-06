"""Read-only fleet review envelope and canonical job validation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import review_clientflow_general_successor as gate

ROOT = Path(__file__).resolve().parents[2]


def test_fresh_observation_is_bound_but_not_authority():
    registry = gate.general.document(ROOT, gate.general.REGISTRY)
    policy = gate.general.document(ROOT, gate.general.POLICY)
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    obs = {"observed_at": now.isoformat(), "deployed_source": "a"*40,
           "registry_fingerprint": gate.fingerprint(registry), "security_policy": policy,
           "available_bytes": 100, "control": {}, "database": {}, "verified_render": {},
           "survey": {}, "local_inventory": {}, **dict.fromkeys(gate.preflight.FLAGS, False)}
    # Envelope-only test: the planner also rejects empty database evidence.
    gate.validate_preflight(obs, registry=registry, policy=policy, now=now)
    for change in ({"rotation_authorized": True}, {"registry_fingerprint": "b"*64},
                   {"available_bytes": True}, {"security_policy": {}},
                   {"observed_at": (now-timedelta(minutes=11)).isoformat()},
                   {"observed_at": (now+timedelta(minutes=1)).isoformat()}):
        with pytest.raises(ValueError):
            gate.validate_preflight({**obs, **change}, registry=registry, policy=policy, now=now)


def test_canonical_job_identity_requires_single_success(monkeypatch):
    job = {"name": gate.AUDIT_JOB, "id": 9, "run_id": 8,
           "status": "completed", "conclusion": "success"}
    monkeypatch.setattr(gate.continuation, "api", lambda _: {"total_count": 1, "jobs": [job]})
    assert gate.successful_job(8, gate.AUDIT_JOB) == 9
    for change in ({"name": "other"}, {"run_id": 9}, {"conclusion": "failure"}, {"id": True}):
        monkeypatch.setattr(gate.continuation, "api",
                            lambda _: {"total_count": 1, "jobs": [{**job, **change}]})
        with pytest.raises(ValueError):
            gate.successful_job(8, gate.AUDIT_JOB)
    monkeypatch.setattr(gate.continuation, "api", lambda _: {"total_count": 2, "jobs": [job]})
    with pytest.raises(ValueError):
        gate.successful_job(8, gate.AUDIT_JOB)


def test_live_preflight_only_reads_authenticated_inventory():
    source = (ROOT / "scripts/clientflow_general_successor_preflight.py").read_text()
    assert "REPEATABLE READ READ ONLY" in source
    assert "LOCK_SH | fcntl.LOCK_NB" in source
    assert "collect_authenticated_survey_reports(" in source
    assert "MAX_REVIEW_CLIENTS + 1" in source
    assert "review_stable_control(session, registry)" in source
    assert "with_for_update" not in source
    assert "session.commit(" not in source
    assert "queue_surveys(" not in source
