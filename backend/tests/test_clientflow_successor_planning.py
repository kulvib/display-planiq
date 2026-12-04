from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import (
    RegistryDenied, closed_managed_catalog, load_registry, release_record,
)
from service1.clientflow_successor_planning import propose_successor
from service1.clientflow_archive_retention_review import review_archive_retention


def fixture():
    from scripts.tests.qualification_registry_fixture import baseline_registry
    current = baseline_registry()
    current["active"]["enabled"] = False
    stable = current["active"]["target_release_id"]
    source = release_record(current, stable)
    catalog = closed_managed_catalog(current, stable)
    control = dict(stable_release_id=stable, stable_bundle_sha256=source["snapshot"]["bundle_sha256"],
        revision=current["active"]["revision"]+1, cutover_enabled=False, fleet_open=False,
        fresh_install_open=False)
    candidate = deepcopy(source)
    incoming = "clientflow-1.4.3-seq-1253"
    candidate["snapshot"].update(target_release_id=incoming, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    candidate["release"].update(release_id=incoming, revision=incoming, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.0", max_current_version="1.4.2")
    candidate["approval"]["github_release_tag"] = "clientflow-1.4.3-1253-approved-transport"
    archive = {row["snapshot"]["target_release_id"]: row["snapshot"] for row in current["releases"]}
    archive[incoming] = candidate["snapshot"]
    opts = dict(catalog=catalog, control=control, candidate=candidate, certified_sources=[stable],
        security_policy=dict(minimum_safe_release_sequence=1239, revoked_release_ids=[]),
        verified_archive=archive)
    return current, opts, incoming, stable


def test_closed_successor_preserves_history_and_never_infers_edges():
    current, opts, incoming, stable = fixture()
    before = deepcopy(current)
    result = propose_successor(current, **opts)
    proposed = result["registry"]
    assert current == before
    assert proposed["releases"][:-1] == before["releases"]
    assert proposed["transitions"][:-1] == before["transitions"]
    assert proposed["transitions"][-1] == dict(source_release_id=stable,
        target_release_id=incoming, revision=opts["control"]["revision"])
    assert proposed["active"]["enabled"] is False
    assert result["catalog"] == opts["catalog"]
    assert not result["rotation_authorized"] and not result["registry_write_authorized"]
    assert "client_inventory_incomplete" in result["remaining_review"]


@pytest.mark.parametrize("case", ["open", "stale", "missing_archive", "bad_source", "revoked"])
def test_successor_fails_closed(case):
    current, opts, incoming, stable = fixture()
    if case == "open":
        current["active"]["enabled"] = True
    elif case == "stale":
        opts["control"]["revision"] -= 1
    elif case == "missing_archive":
        del opts["verified_archive"][incoming]
    elif case == "bad_source":
        opts["certified_sources"] = [current["active"]["source_release_id"]]
    else:
        opts["security_policy"]["revoked_release_ids"] = [incoming]
    with pytest.raises(RegistryDenied):
        propose_successor(current, **opts)


def test_archive_review_preserves_recovery_hold_and_unknown_tags():
    current, opts, incoming, stable = fixture()
    result = propose_successor(current, **opts)
    registry = result["registry"]
    outgoing = result["outgoing"]
    archive = opts["verified_archive"]
    args = dict(installed={3: stable}, verified_render={rid: archive[rid] for rid in
        registry["retained_release_ids"]}, verified_archive=archive, required_artifacts=[stable],
        security_policy=opts["security_policy"], inventory_complete=True,
        pending_recovery_ids=[outgoing], unclassified_archive_tags=["legacy"], database_blockers=[])
    review = review_archive_retention(registry, **args)
    assert not review["blockers"] and not review["review_only_assets"]
    assert outgoing in review["protected_archive_ids"]
    assert review["unclassified_archive_tags_preserved"] == ["legacy"]
    args["pending_recovery_ids"] = []
    review = review_archive_retention(registry, **args)
    assert [row["release_id"] for row in review["review_only_assets"]] == [outgoing]
    assert not review["deletion_authorized"] and not review["tag_deletion_authorized"]
    args["installed"][4] = None
    review = review_archive_retention(registry, **args)
    assert "client_without_verified_path:4" in review["blockers"]
    assert not review["review_only_assets"]


def archived_successor_fixture():
    # Use the actual immutable 1253 registration and a synthetic next build.
    from service1.clientflow_qualification_planning import registered_qualification
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    current = pre_rotation_registry()
    _, old, revision = registered_qualification(current)
    archived = old["snapshot"]["target_release_id"]
    stable = current["active"]["target_release_id"]
    snap = release_record(current, stable)["snapshot"]
    control = dict(stable_release_id=stable, stable_bundle_sha256=snap["bundle_sha256"],
        revision=revision, cutover_enabled=False, fleet_open=False, fresh_install_open=False)
    candidate = deepcopy(old)
    incoming = "clientflow-1.4.4-seq-1254"
    candidate["snapshot"].update(target_release_id=incoming, target_version="1.4.4",
        target_release_sequence=1254, bundle_sha256="b"*64)
    candidate["release"].update(release_id=incoming, revision=incoming, version="1.4.4",
        release_sequence=1254, min_current_version="1.4.2", max_current_version="1.4.2")
    candidate["approval"]["github_release_tag"] = "clientflow-1.4.4-1254-approved-transport"
    archive = {row["snapshot"]["target_release_id"]: row["snapshot"] for row in current["releases"]}
    archive[incoming] = candidate["snapshot"]
    opts = dict(catalog=closed_managed_catalog(current, stable), control=control, candidate=candidate,
        certified_sources=[stable], security_policy=dict(minimum_safe_release_sequence=1239,
        revoked_release_ids=[]), verified_archive=archive, archive_pending_qualification=archived)
    return current, opts, archived, incoming, stable


def test_archived_qualification_excludes_1253_from_rotation_preserves_history_and_archive():
    from service1.clientflow_managed_release_registry import transition_record
    from service1.clientflow_qualification_planning import qualification_pending
    from service1.clientflow_rotation_planning import plan_rotation
    from service1.clientflow_retention_planning import plan_retention
    current, opts, archived, incoming, stable = archived_successor_fixture()
    before = deepcopy(current)
    proposal = propose_successor(current, **opts)
    proposed = proposal["registry"]
    assert current == before
    assert proposal["archived_qualification_ids"] == [archived]
    assert proposed["retained_release_ids"] == ["clientflow-1.4.1-seq-1251", stable, incoming]
    assert proposed["active"] == dict(source_release_id=stable, target_release_id=incoming,
        revision=4, enabled=False)
    assert not qualification_pending(proposed)
    assert transition_record(proposed, source=stable, target=archived, revision=4) == (
        release_record(current, stable), release_record(current, archived))
    assert all(edge in proposed["transitions"] for edge in current["transitions"])
    assert not proposal["rotation_authorized"] and not proposal["registry_write_authorized"]
    archive = opts["verified_archive"]
    rotation = plan_rotation(current, proposed, stable_release_id=stable, control_revision=4,
        installed={3: stable}, verified_render={rid: archive[rid] for rid in current["retained_release_ids"]},
        verified_archive=archive, verified_staged={incoming: archive[incoming]},
        required_artifacts=[stable], security_policy=opts["security_policy"],
        database_blockers=[], unclassified_archive_tags=[])
    assert not rotation["blockers"]
    assert archived in rotation["archive_preserve_ids"]
    assert archived not in rotation["archive_review_only_ids"]
    args = dict(installed={3: stable}, verified_render={rid: archive[rid] for rid in proposed["retained_release_ids"]},
        verified_archive=archive, required_artifacts=[stable], security_policy=opts["security_policy"],
        inventory_complete=True)
    retention = plan_retention(proposed, **args)
    assert not retention["blockers"]
    assert archived not in retention["proposed_render_ids"]
    assert archived in retention["proposed_archive_ids"]
    review = review_archive_retention(proposed, **args, pending_recovery_ids=[],
        unclassified_archive_tags=[], database_blockers=[])
    assert archived in review["protected_archive_ids"]
    assert not any(row["release_id"] == archived for row in review["review_only_assets"])
    missing = {rid: snap for rid, snap in archive.items() if rid != archived}
    denied = plan_retention(proposed, **{**args, "verified_archive": missing})
    assert "archive_copy_pending" in denied["blockers"]
    assert not denied["archive_removal_candidates"]
    denied = plan_retention(proposed, **{**args, "installed": {3: archived}})
    assert "client_without_verified_path:3" in denied["blockers"]


@pytest.mark.parametrize("case", ["implicit", "wrong_id", "missing_archive", "bad_archive", "archived_source"])
def test_archiving_pending_candidate_requires_explicit_reviewed_identity_and_bytes(case):
    current, opts, archived, incoming, stable = archived_successor_fixture()
    if case == "implicit":
        del opts["archive_pending_qualification"]
    elif case == "wrong_id":
        opts["archive_pending_qualification"] = stable
    elif case == "missing_archive":
        del opts["verified_archive"][archived]
    elif case == "bad_archive":
        opts["verified_archive"][archived] = {**opts["verified_archive"][archived], "bundle_sha256": "0"*64}
    else:
        opts["certified_sources"].append(archived)
    with pytest.raises(RegistryDenied):
        propose_successor(current, **opts)


def test_archived_qualification_registry_denies_reactivation_and_history_rewrite():
    from service1.clientflow_managed_release_registry import validate_registry, validate_successor_registry
    current, opts, archived, incoming, stable = archived_successor_fixture()
    proposed = propose_successor(current, **opts)["registry"]
    bad = deepcopy(proposed)
    bad["retained_release_ids"] = [archived, stable, incoming]
    with pytest.raises(RegistryDenied):
        validate_registry(bad)
    bad = deepcopy(proposed)
    bad["transitions"] = [edge for edge in bad["transitions"] if edge["target_release_id"] != archived]
    with pytest.raises(RegistryDenied):
        validate_successor_registry(current, bad)
    bad = deepcopy(proposed)
    del bad["archived_qualification_ids"]
    with pytest.raises(RegistryDenied, match="Pending qualification disposition required"):
        validate_successor_registry(current, bad)


def test_general_successor_preserves_forward_reentry_from_reviewed_rollback_targets(monkeypatch):
    from service1 import clientflow_rollback_reentry as reentry
    from service1.clientflow_managed_release_registry import validate_registry
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, current = reviewed_1255_transition()
    current["active"]["enabled"] = False
    stable = current["active"]["target_release_id"]
    source = release_record(current, stable)
    older = next(row for row in current["releases"] if row["snapshot"]["target_release_sequence"] == 1250)
    older_id = older["snapshot"]["target_release_id"]
    pair = (source["snapshot"]["bundle_sha256"], older["snapshot"]["bundle_sha256"])
    monkeypatch.setattr(reentry, "reviewed_pairs", lambda: frozenset({pair}))
    candidate = deepcopy(source)
    incoming = "clientflow-1.4.6-seq-1256"
    candidate["snapshot"].update(target_release_id=incoming, target_version="1.4.6",
        target_release_sequence=1256, bundle_sha256="f"*64)
    candidate["release"].update(release_id=incoming, revision=incoming, version="1.4.6",
        release_sequence=1256, min_current_version="1.4.0", max_current_version="1.4.5")
    candidate["approval"]["github_release_tag"] = "synthetic-1256"
    archive = {row["snapshot"]["target_release_id"]: row["snapshot"] for row in current["releases"]}
    archive[incoming] = candidate["snapshot"]
    control = dict(stable_release_id=stable, stable_bundle_sha256=source["snapshot"]["bundle_sha256"],
        revision=current["active"]["revision"]+1, cutover_enabled=False, fleet_open=False,
        fresh_install_open=False)
    policy = dict(minimum_safe_release_sequence=1239, revoked_release_ids=[])
    opts = dict(catalog=closed_managed_catalog(current, stable), control=control, candidate=candidate,
        certified_sources=[stable], security_policy=policy, verified_archive=archive)
    before = reentry.review_reentry(current, security_policy=policy)
    assert before["requires_later_successor"] == [older_id]
    assert not before["equal_sequence_retry_authorized"]
    with pytest.raises(RegistryDenied, match="explicit forward compatibility"):
        propose_successor(current, **opts)
    result = propose_successor(current, **{**opts, "certified_sources":[stable, older_id]})
    assert result["rollback_reentry"]["required_sources"] == [older_id]
    assert result["rollback_reentry"]["missing_sources"] == []
    assert not result["rollback_reentry"]["deployment_authorized"]
    assert older_id not in result["registry"]["retained_release_ids"]
    assert not result["registry"]["active"]["enabled"]
    wrong_revision = deepcopy(result["registry"])
    wrong_revision["transitions"] = [dict(edge, revision=edge["revision"]+1)
        if edge["source_release_id"]==older_id and edge["target_release_id"]==incoming else edge
        for edge in wrong_revision["transitions"]]
    validate_registry(wrong_revision)
    with pytest.raises(RegistryDenied, match="explicit forward compatibility"):
        reentry.require_reentry(wrong_revision, security_policy=policy)


def test_reentry_uses_exact_reviewed_bytes_and_never_admits_same_sequence():
    from service1.clientflow_rollback_reentry import review_reentry
    current = load_registry()
    src = release_record(current, current["active"]["target_release_id"])["snapshot"]
    dst = release_record(current, current["active"]["source_release_id"])["snapshot"]
    policy = dict(minimum_safe_release_sequence=1239, revoked_release_ids=[])
    pair = (src["bundle_sha256"], dst["bundle_sha256"])
    result = review_reentry(current, security_policy=policy, pairs={pair})
    assert result["requires_later_successor"] == [dst["target_release_id"]]
    assert not result["equal_sequence_retry_authorized"]
    assert not result["deployment_authorized"]
    with pytest.raises(RegistryDenied, match="identity not registered"):
        review_reentry(current, security_policy=policy, pairs={(src["bundle_sha256"], "0"*64)})
    with pytest.raises(RegistryDenied, match="does not downgrade"):
        review_reentry(current, security_policy=policy, pairs={pair[::-1]})
    denied = review_reentry(current, security_policy={**policy,"revoked_release_ids":[dst["target_release_id"]]},
                           pairs={pair})
    assert denied["policy_excluded_targets"] == [dst["target_release_id"]]
    assert denied["required_sources"] == []


def test_offline_reentry_review_needs_no_runtime_dependencies():
    """The independent archive workflow uses a plain Python interpreter."""
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_rollback_reentry import review_reentry
from service1.clientflow_successor_planning import propose_successor
from service1.clientflow_rollback_pair_policy import reviewed_pairs
result = review_reentry(load_registry(), security_policy={
    "minimum_safe_release_sequence": 1239, "revoked_release_ids": []})
assert not result["deployment_authorized"]
assert not result["equal_sequence_retry_authorized"]
assert not result["missing_sources"]
assert not reviewed_pairs()
assert callable(propose_successor)
assert "sqlmodel" not in sys.modules
assert "service1.clientflow_selected_rollback" not in sys.modules
assert "service1.clientflow_server_rollback_artifact" not in sys.modules
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", script, str(root / "backend")],
                   check=True, timeout=30)
