from copy import deepcopy

import pytest

from scripts import clientflow_qualification_runtime_observer as observer


def sample():
    release = {"target_release_id": "clientflow-1.4.6-seq-1256", "source_commit": "a"*40}
    required = observer.MACHINE_REQUIRED + observer.FUNCTIONAL_REQUIRED
    rows = [{"check": name, "state": "NOT_OBSERVED", "evidence": "not exported"} for name in required]
    return {"runtime_commit": "b"*40, "release": release, "checks": rows,
        "blockers": list(required), "all_required_checks_passed": False,
        "human_attestation_created": False, "promotion_authorized": False,
        "deployment_authorized": False, "rotation_authorized": False, "deletion_authorized": False}


def test_summary_preserves_missing_functional_proofs_without_exporting_raw_evidence():
    report = sample()
    result = observer.summarize(report, runtime_commit="b"*40, release=report["release"])
    assert result["checks"] == {row["check"]: "NOT_OBSERVED" for row in report["checks"]}
    assert result["blockers"] == report["blockers"]
    assert "not exported" not in str(result)
    assert not result["all_required_checks_passed"]
    assert not result["promotion_authorized"] and not result["deployment_authorized"]


def test_summary_denies_missing_checks_changed_identity_and_authorizing_reports():
    report = sample()
    for changes in ({"checks": report["checks"][:-1]}, {"promotion_authorized": True},
                    {"runtime_commit": "c"*40}, {"blockers": []}, {"all_required_checks_passed": True}):
        with pytest.raises(ValueError):
            observer.summarize({**report, **changes}, runtime_commit="b"*40, release=report["release"])
    modified = deepcopy(report)
    modified["checks"][0]["state"] = "ASSUMED"
    with pytest.raises(ValueError):
        observer.summarize(modified, runtime_commit="b"*40, release=report["release"])
