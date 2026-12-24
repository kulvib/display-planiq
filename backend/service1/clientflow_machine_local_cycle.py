"""Pinned isolated local-pair review and bounded second-cycle history.

The proof is non-authorizing. Existing authenticated physical journals, fresh
inventory, signer, locks, runtime seals and exact return policy remain required.
Historical validation is independent of permission to create new orders.
"""
from . import clientflow_managed_rollout as managed

# History-compatible predecessor 48bde5b995ee5f6219a85516ccfb43aa202588e7
# verified LIVE (dep-dcancgou01pc73dpiueg) and read-only 69F-I50F:
# pinned pair, authenticated Server anchor, local inventory, exact manifests,
# high-water and baseline all passed. Live gates still run before every order.
# Only machine qualification of exact pinned pairs, not ordinary release authority.
LOCAL_CREATION_ENABLED = True
PINS = (
    ("clientflow_local_pair_1259_review.stage.json", "76c3d4cf0041fafda04bd18262d39ab46e7e8f3f1539665605f1a5a202ab99b6"),
    ("clientflow_local_pair_1260_review.stage.json", "ec374f8d25aa0423999dd80d2f65b63725e813277c0d0dd44d74f93162f0f133"),
    ("clientflow_local_pair_1261_review.stage.json", "79ecf8e28e6aabc2fc85a79c0cb8acad41047c01bdd4594821b2618061818710"),
    ("clientflow_local_pair_1262_review.stage.json", "8926afe4b273fbf1658bc2377fda3202e18aaca3d68b8d4651af99b5a5549770"),
    ("clientflow_local_pair_1263_review.stage.json", "2588a5da180a86f084d1e776b656a2bf4d8e2ccc0aa193374b9e20109082d529"),
    ("clientflow_local_pair_1264_review.stage.json", "8bf71bf89d77bb0effe33706136082cf1ec2e7d1a3e83ce229bd6ab8eceb89ae"),
    ("clientflow_local_pair_1265_review.stage.json", "956d35de8e872f39f0c770b5ec66eb0a4d0ef8e8166898217a2f1a3ca7d11b13"),
    ("clientflow_local_pair_1266_review.stage.json", "bd5c4f844f450da35d0e853b42df9d99a658137f01e0f93d936c21ce38ce3d3b"),
    ("clientflow_local_pair_1267_review.stage.json", "fc4f0dd5eb12d54b1097251383583a68743b42ca6a76fdc2362ab8dbd1260d1b"),
    ("clientflow_local_pair_1268_review.stage.json", "38307904c106271a7ec21fa527901fbfc712062f004b4cba686de97e7b6eb274"),
    ("clientflow_local_pair_1269_review.stage.json", "79da58cc64fd8edf59a17bcba4517727ecc73b4ecbe61b4dd9d8ef5cb2e079b4"),
    ("clientflow_local_pair_1270_review.stage.json", "dcdab543db12142d720aa72bed6a812f75bfc004899d8160a8ab8894b63ba782"),
    ("clientflow_local_pair_1271_review.stage.json", "09b15caa2d0304c7d4bdba266cd849b2658ab4c81800912f027e992579d757e9"),
    ("clientflow_local_pair_1272_review.stage.json", "4694844deb78861f0879b65816b6221a16e852dbef85f5bdb0159598fc54be97"),
    ("clientflow_local_pair_1273_review.stage.json", "ac4c19777603ec41cc0fadf473e671613ccddc062067194d123053049cec2fcb"),
)
FLAGS = ("actual_activation_verified", "actual_client_rollback_verified",
    "direct_forward_certified", "rollback_authorized", "reinstall_authorized",
    "promotion_authorized", "deployment_authorized", "rotation_authorized",
    "deletion_authorized", "registry_write_authorized")


def reviewed_policies(policy, *, previous_release_id=None):
    """Return exact reviewed local return edges for this closed successor."""
    from .clientflow_fleet_review_chain import reviewed_entry_for, pinned_document
    from .clientflow_managed_release_registry import transition_record
    from .clientflow_rotation_planning import fingerprint
    result = []
    reviewed_ids = set()
    for name, sha in PINS:
        evidence = pinned_document(name, sha)
        report = evidence["report"]
        if report["source_release_id"] != policy.target["target_release_id"]:
            continue
        managed.require(report["mode"] == "approved_archive_isolated_local_pair"
            and report["schema_version"] == 1
            and report["reviewed_source"] == policy.target["source_commit"]
            and all(report.get(key) is False for key in FLAGS),
            "Local pair review authority differs")
        entry = reviewed_entry_for(report["registry_sha256"])
        registry = entry["review"]["registry_draft"]
        retained = set(registry["retained_release_ids"])
        refs = {r["snapshot"]["target_release_id"]: r for r in entry["reference"]["verified"]}
        managed.require(fingerprint(registry) == report["registry_sha256"]
            and registry["active"]["revision"] == policy.revision
            and policy.target["target_release_id"] in retained
            and registry["active"]["enabled"] is False
            and policy.enabled is False, "Closed local pair review differs")
        for pair in report["pairs"]:
            rid = pair["target_release_id"]
            source_id = pair["source_release_id"]
            managed.require(source_id == policy.target["target_release_id"]
                and rid in entry["predecessor"]["retained_release_ids"]
                and rid not in retained and pair["previous_release_id"] in retained
                and pair["previous_release_id"] not in {source_id, rid}
                and pair["installation_source"] == "local"
                and all(pair[key] is True for key in ("actual_archive_pair_preparation_verified",
                    "missing_and_wrong_seals_denied", "isolated_dispatch_contract_verified",
                    "tampered_fixture_closure_denied")), "Local pair proof differs")
            lower, upper = transition_record(registry, source=rid, target=source_id,
                                             revision=policy.revision)
            rows = {r["release_id"]: r for r in pair["verified_pair"]}
            managed.require(upper["snapshot"] == policy.target and len(rows) == 2
                and set(rows) == {rid, source_id}
                and all(rows[key]["manifest_sha256"] == refs[key]["manifest_sha256"]
                    and rows[key]["source_tree_sha256"] == refs[key]["source_tree_sha256"]
                    for key in rows), "Local pair archive identities differ")
            managed.require(rid not in reviewed_ids, "Ambiguous reviewed local pairs")
            reviewed_ids.add(rid)
            if previous_release_id is None or pair["previous_release_id"] == previous_release_id:
                result.append(managed.ReleasePolicy(lower["snapshot"], upper["snapshot"],
                    upper["release"], policy.revision, False))
    return result


def is_reviewed(policy):
    return policy in reviewed_policies(policy)


def require_server_anchor(session, anchor, policy, *, rows=None):
    """Only the exact successful Server reinstall may anchor a local cycle."""
    from . import clientflow_machine_install as install
    from . import clientflow_forward_reinstall as reinstall
    from .clientflow_rollback_archive_reference import load_reference
    from scripts.clientflow_qualification_reentry import verify_cycle
    managed.require(is_reviewed(policy), "Local cycle pair is not reviewed")
    if rows is None:
        rows = install.installation_rows(session, target_id=policy.target["target_release_id"],
                                        client_id=anchor.client_id)
    managed.require(2 <= len(rows) <= 3 and rows[1].id == anchor.id
        and len({row.id for row in rows}) == len(rows)
        and all(row.client_id == anchor.client_id and row.requested_by_user_id is None
                for row in rows), "Exact ordered machine Server anchor required")
    first = rows[0]
    prior = managed.historical_order_policy(session, anchor)
    managed.require(policy in reviewed_policies(policy,
        previous_release_id=prior.source["target_release_id"]),
        "Server anchor is not the reviewed previous release")
    original = install.bound_order(session, first)
    binding = install.bound_order(session, anchor)
    exact = reinstall.order_binding(session, anchor, prior)
    managed.require(first.state == anchor.state == "succeeded"
        and first.completed_at is not None and anchor.completed_at is not None
        and prior.target == policy.target and prior.revision == policy.revision
        and original["authority"] == install.AUTHORITY
        and binding["authority"] == install.REINSTALL_AUTHORITY
        and binding["credential_id"] == original["credential_id"]
        and binding["organization_id"] == original["organization_id"]
        and exact is not None and exact["original_deployment_id"] == first.id,
        "Original machine Server reinstallation differs")
    client = session.get(managed.Client, anchor.client_id)
    archive = next(r for r in load_reference(managed.load_registry())["verified"]
                   if r["snapshot"] == policy.target)
    managed.require(client is not None and client.organization_id == binding["organization_id"],
                    "Machine local anchor organization differs")
    proof = verify_cycle(session, client, anchor, prior, archive)
    managed.require(proof is not None and proof["installation_source"] == "server"
        and proof["original_deployment_id"] == first.id
        and proof["reinstall_deployment_id"] == anchor.id,
        "Completed authenticated Server cycle required")
    return binding
