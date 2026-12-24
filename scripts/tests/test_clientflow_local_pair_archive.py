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
        review.scope("clientflow-99.99.99-seq-999999")


def test_1260_archive_scope_is_exact_and_non_authorizing():
    source = "clientflow-1.4.10-seq-1260"
    plan = review.scope(source)
    assert plan["registry_sha256"] == "2b8045fce7c876657d3f319ef27149103c3b0e760cf268ce31fea25764787b16"
    assert plan["source_commit"] == "4aea84547a8a4f29a16e84eecbc28b129c48ed15"
    assert plan["local_targets"] == ["clientflow-1.4.8-seq-1258"]
    assert plan["previous_id"] == RID
    assert set(plan["references"]) == {
        "clientflow-1.4.5-seq-1255", "clientflow-1.4.8-seq-1258", RID, source}
    assert plan["references"][source]["snapshot"]["bundle_sha256"] == (
        "c072b8188ba9dc48820a086e180e194588bf284665566c752e3f886edef469d0")
    # Archive scope alone does not grant rollback or reinstall authority.
    assert not any(key in plan for key in review.FLAGS)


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


def test_registered_archive_download_requires_immutable_metadata_and_bytes(tmp_path, monkeypatch):
    from scripts import verify_clientflow_managed_archive as archive

    plan = review.scope("clientflow-1.4.10-seq-1260")
    refs = plan["references"]
    calls = []

    def metadata(row):
        ref = refs[row["snapshot"]["target_release_id"]]
        return {key: ref[key] for key in
                ("github_release_id", "asset_id", "tag", "approval_run_id")}

    def download(asset, path, size):
        calls.append(asset)
        path.write_bytes(b"fixture only")

    def verify(path, row):
        ref = refs[row["snapshot"]["target_release_id"]]
        return {key: ref[key] for key in ("source_tree_sha256", "manifest_sha256")}

    monkeypatch.setattr(archive, "registered_metadata", metadata)
    monkeypatch.setattr(archive, "download", download)
    monkeypatch.setattr(archive, "verify_download", verify)
    directory = tmp_path / "verified"
    review.download_inputs(directory, plan["source_id"])
    review.read_inputs(directory, plan)
    assert len(calls) == 4
    monkeypatch.setattr(archive, "verify_download",
                        lambda path, row: {**verify(path, row), "manifest_sha256": "0" * 64})
    with pytest.raises(ValueError, match="byte evidence differs"):
        review.download_inputs(tmp_path / "wrong", plan["source_id"])
    assert not (tmp_path / "wrong" / "references.json").exists()


def test_general_local_archive_workflow_is_non_authorizing_and_credential_separated():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-local-pair-audit.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    steps = workflow["jobs"]["verify"]["steps"]
    assert "--download" in steps[1]["run"]
    assert "GH_TOKEN" in steps[1]["env"]
    assert set(steps[2]["env"]) == {"SOURCE_RELEASE_ID"}
    assert "--download" not in steps[2]["run"]
    assert "--output" in steps[2]["run"]
    assert steps[3]["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize("source_id,previous_id,local_id", [
    ("clientflow-1.4.15-seq-1265", "clientflow-1.4.14-seq-1264", "clientflow-1.4.13-seq-1263"),
    ("clientflow-1.4.16-seq-1266", "clientflow-1.4.15-seq-1265", "clientflow-1.4.14-seq-1264"),
    ("clientflow-1.4.17-seq-1267", "clientflow-1.4.16-seq-1266", "clientflow-1.4.15-seq-1265"),
    ("clientflow-1.4.18-seq-1268", "clientflow-1.4.17-seq-1267", "clientflow-1.4.16-seq-1266"),
    ("clientflow-1.4.19-seq-1269", "clientflow-1.4.18-seq-1268", "clientflow-1.4.17-seq-1267"),
    ("clientflow-1.4.20-seq-1270", "clientflow-1.4.19-seq-1269", "clientflow-1.4.18-seq-1268"),
    ("clientflow-1.4.21-seq-1271", "clientflow-1.4.20-seq-1270", "clientflow-1.4.19-seq-1269"),
    ("clientflow-1.4.22-seq-1272", "clientflow-1.4.21-seq-1271", "clientflow-1.4.20-seq-1270"),
    ("clientflow-1.4.23-seq-1273", "clientflow-1.4.22-seq-1272", "clientflow-1.4.21-seq-1271"),
])
def test_recovery_components_are_exact_and_tampering_denied(tmp_path, source_id, previous_id, local_id):
    import hashlib
    plan = review.scope(source_id)
    assert plan["previous_id"] == previous_id
    assert plan["local_targets"] == [local_id]
    expected = review.recovery_component_expectations(plan, read_git=lambda commit, path: (ROOT / path).read_bytes())
    assert set(expected) == {plan["source_id"], plan["previous_id"]}
    assert all(set(values) == set(review.RECOVERY_COMPONENTS.values()) for values in expected.values())
    with pytest.raises(ValueError, match="original Git component"):
        review.recovery_component_expectations(plan, read_git=lambda *args: b"tampered")
    component = tmp_path / "client-runtime/libexec/qualification-health-guard.py"
    component.parent.mkdir(parents=True)
    component.write_bytes(b"fixture")
    proof = {"libexec/qualification-health-guard.py": hashlib.sha256(b"fixture").hexdigest()}
    review.verify_recovery_components(tmp_path, proof)
    component.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Approved recovery component"):
        review.verify_recovery_components(tmp_path, proof)
    component.unlink()
    with pytest.raises(ValueError, match="Approved recovery component"):
        review.verify_recovery_components(tmp_path, proof)
