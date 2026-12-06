"""Exact local-only rollback scope; real archive execution is a separate CI gate."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
import yaml

from scripts import verify_clientflow_local_pair_archive as review

ROOT = Path(__file__).resolve().parents[2]
RID = "clientflow-1.4.9-seq-1259"


def test_scope_uses_reviewed_post_rotation_not_previous_pointer():
    plan = review.scope(RID)
    assert plan["registry_sha256"] == "e43dcad40c91c552bbb39d390b5e51e1b75f7719a9fcc9d6e41b56d140ce74f4"
    assert plan["source_commit"] == "9b543c4c8753c392f4edadf937457caee6d621ae"
    assert plan["local_targets"] == ["clientflow-1.4.7-seq-1257"]
    assert plan["previous_id"] == "clientflow-1.4.8-seq-1258"
    assert set(plan["references"]) == {
        "clientflow-1.4.5-seq-1255", "clientflow-1.4.7-seq-1257",
        "clientflow-1.4.8-seq-1258", RID}
    assert plan["references"][RID]["snapshot"]["bundle_sha256"] == (
        "e27da7e0f7a15267c9ffcdc47bf33de3180844cf3311791a66e8850d07d01729")
    with pytest.raises(ValueError, match="Exact successor review"):
        review.scope("clientflow-1.4.10-seq-1260")


def test_input_manifest_is_exact_and_missing_or_symlink_tars_denied(tmp_path):
    plan = review.scope(RID)
    rows = list(plan["references"].values())
    path = tmp_path / "references.json"
    path.write_text(json.dumps(rows))
    for rid in plan["references"]:
        (tmp_path / (rid + ".tar")).write_bytes(b"fixture only")
    review.read_inputs(tmp_path, plan)
    changed = deepcopy(rows)
    changed[-1]["snapshot"]["bundle_size"] += 1
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="immutable reference"):
        review.read_inputs(tmp_path, plan)
    path.write_text(json.dumps(rows))
    target = tmp_path / (RID + ".tar")
    target.unlink()
    with pytest.raises(ValueError, match="Unexpected approved"):
        review.read_inputs(tmp_path, plan)
    target.symlink_to(path)
    with pytest.raises(ValueError, match="Unexpected approved"):
        review.read_inputs(tmp_path, plan)


def test_archive_workflow_reuses_downloads_without_credentials_or_authority():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-archive-audit.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    steps = workflow["jobs"]["verify-approved-1259"]["steps"]
    assert steps[3]["with"]["path"] == "${{ runner.temp }}/APPROVED_1259_ARCHIVE_EVIDENCE.json"
    pair_step = steps[4]
    assert "env" not in pair_step
    assert "--directory \"$RUNNER_TEMP/approved-1259\"" in pair_step["run"]
    assert "--source-release-id " + RID in pair_step["run"]
    assert steps[5]["with"]["path"] == "${{ runner.temp }}/APPROVED_1259_LOCAL_PAIR_EVIDENCE.json"
    assert steps[5]["with"]["if-no-files-found"] == "error"
    assert set(review.FLAGS) >= {"actual_client_rollback_verified", "actual_activation_verified",
        "direct_forward_certified", "registry_write_authorized", "rollback_authorized",
        "reinstall_authorized", "promotion_authorized", "deployment_authorized"}
