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
