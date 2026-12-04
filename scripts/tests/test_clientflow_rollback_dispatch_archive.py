"""Synthetic state using the pinned dispatcher code and exact registered identities."""
from pathlib import Path

import pytest

from scripts import verify_clientflow_rollback_dispatch as review
from service1.clientflow_managed_release_registry import load_registry, release_record


@pytest.mark.parametrize("sequence",[1250,1251,1252,1254,1255])
def test_exact_registered_pair_dispatch_survives_switch_and_reentry(tmp_path,sequence):
    registry=load_registry()
    source=release_record(registry,review.SOURCE)["snapshot"]
    target=next(r["snapshot"] for r in registry["releases"]
                if r["snapshot"]["target_release_sequence"]==sequence)
    manifest={"release_id":source["target_release_id"],"version":source["target_version"],
              "release_sequence":1256}
    original={"snapshot":source,"manifest_sha256":review.digest(manifest)}
    lower={"snapshot":target,"manifest_sha256":"b"*64}
    root=Path(__file__).resolve().parents[2]
    raw=(root/"client/libexec/managed-rollback-controller.py").read_bytes()
    dispatch=review.load_dispatch(raw)
    files={path:b"synthetic sealed helper" for path in review.SOURCE_FILES}
    files[review.DISPATCH]=raw
    result=review.exercise(dispatch,tmp_path,original,lower,manifest,files,
        kind="server" if sequence>=1254 else "local")
    assert result["isolated_dispatch_contract_verified"] is True
    assert result["actual_activation_verified"] is False
    assert result["direct_forward_certified"] is False
    assert result["rollback_authorized"] is False


def test_dispatch_review_never_runs_unpinned_code():
    with pytest.raises(ValueError,match="Unreviewed dispatcher"):
        review.load_dispatch(b"raise RuntimeError('must not execute')")


def test_review_scope_excludes_qualification_only_release():
    ids=review.ordinary_ids(load_registry())
    assert len(ids)==6 and review.SOURCE in ids
    assert not any(rid.endswith("-1253") for rid in ids)
