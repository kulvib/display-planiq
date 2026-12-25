"""Exact, default-closed machine recovery exercise admission.

Only an independently reviewed, ordinary retained source/target pair can
create a single release qualification exercise. No client ID allowlist,
legacy environment flag, private artifact or public creation API.
A root controller may discover an existing reviewed order and arm it using
the same authenticated durable receipt contract as the attended path.
Review pins are append-only and historical validation is independent of
live execution authority. An exact reviewed pin still requires a durable
client arm before any activation.
"""
from __future__ import annotations

from datetime import timedelta
import os
import re

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent

FIELD = "recovery_exercise"
# The first general candidate sequence, following the closed 1259 history.
FIRST_SCOPED_SEQUENCE = 1260
# Append an exact independently verified guard/unit + ordinary archive
# identity only after reviewing the actual source and approved archive.
# Never add a placeholder or activate an existing completed release.
# 69F-I63M: live Render rotation receipt, retained store, database and
# exact approved guard/unit bytes independently verified. Deployment must
# be coordinated with physically attended source-console arming; 1259
# cannot discover the order automatically. No ordinary release opening.
REVIEW_PINS = (
    {
        "registry_sha256": "2b8045fce7c876657d3f319ef27149103c3b0e760cf268ce31fea25764787b16",
        "source_release_id": "clientflow-1.4.9-seq-1259",
        "target_release_id": "clientflow-1.4.10-seq-1260",
        "source_bundle_sha256": "e27da7e0f7a15267c9ffcdc47bf33de3180844cf3311791a66e8850d07d01729",
        "target_bundle_sha256": "c072b8188ba9dc48820a086e180e194588bf284665566c752e3f886edef469d0",
        "target_source_commit": "4aea84547a8a4f29a16e84eecbc28b129c48ed15",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I75B/C: exact completed rotation, closed revision 11, fresh
    # authenticated source inventory and both approved component bytes.
    # The 1260 source controller supports the existing authenticated
    # automatic arm. Admission remains subject to all live machine gates.
    {
        "registry_sha256": "27d7208bf1abf3349b973bfecf0fb47fc1e62852cffbf85ebcd4c57f78efdf71",
        "source_release_id": "clientflow-1.4.10-seq-1260",
        "target_release_id": "clientflow-1.4.11-seq-1261",
        "source_bundle_sha256": "c072b8188ba9dc48820a086e180e194588bf284665566c752e3f886edef469d0",
        "target_bundle_sha256": "155f374fdbb575dc8bd09d6dc9316b18fdfa921612310b1f2059ee3cecff7edd",
        "target_source_commit": "c2ef3a2f9fbdb9ba404b9df4886b2a9866ca680a",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I104/I105: exact revision-12 retained store and authenticated
    # predecessor inventory; both approved guard/unit bytes match original
    # source manifests. Existing automatic root-arm and live gates apply.
    {
        "registry_sha256": "8c33078efa3354691ae3d502f5267f26738d622f21ad5bb8fe5e0428fca58280",
        "source_release_id": "clientflow-1.4.11-seq-1261",
        "target_release_id": "clientflow-1.4.12-seq-1262",
        "source_bundle_sha256": "155f374fdbb575dc8bd09d6dc9316b18fdfa921612310b1f2059ee3cecff7edd",
        "target_bundle_sha256": "b6a0ee42a2d282b4dce44cf32fba9a040a4b8978816299364e2c497663a29ebf",
        "target_source_commit": "7e2f5b10e675b48fe4eb32b0d9a0039f035ab3c5",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I161: completed revision-13 rotation; verified actual retained
    # archives and exact recovery component bytes. Live admission remains
    # independently gated by the existing authenticated machine protocol.
    {
        "registry_sha256": "fcc979c98fbd9d5f32aef5c8b37451c29a2194f6fabbec7d2275e1ed6b8a3b66",
        "source_release_id": "clientflow-1.4.12-seq-1262",
        "target_release_id": "clientflow-1.4.13-seq-1263",
        "source_bundle_sha256": "b6a0ee42a2d282b4dce44cf32fba9a040a4b8978816299364e2c497663a29ebf",
        "target_bundle_sha256": "b4b3a5cd06cdc7714d619f7886a6562d40604c15ade5bc91f7edaba60be22eab",
        "target_source_commit": "29ea9afc8779e1effeebc347f526ac0d90b5e11d",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I212: exact revision-14 retained store, authenticated source
    # inventory and independently checked guard/unit bytes in both TARs.
    # Existing automatic root arm, bounded attempts and live gates apply.
    {
        "registry_sha256": "e4df06cd6440e0467660fb08866c4e2693cf5b4132ab84f6c6068f599b5c4212",
        "source_release_id": "clientflow-1.4.13-seq-1263",
        "target_release_id": "clientflow-1.4.14-seq-1264",
        "source_bundle_sha256": "b4b3a5cd06cdc7714d619f7886a6562d40604c15ade5bc91f7edaba60be22eab",
        "target_bundle_sha256": "d4267ea95919b10932ef6f7c5c31dc7ad29e463e2267c3c55d881532b0f89a86",
        "target_source_commit": "260ddc8a0b57a2a1fe426734aaf72d144f2e1b74",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I263: closed revision 15, exact 1264/1265 source components.
    # PR archive audit independently checks actual extracted TAR components.
    # Existing authenticated arm, retention and live authority gates apply.
    {
        "registry_sha256": "a8dfb350e0e2962b8d4b790b0e652f77528755b8d25633e9903f91599bb857f6",
        "source_release_id": "clientflow-1.4.14-seq-1264",
        "target_release_id": "clientflow-1.4.15-seq-1265",
        "source_bundle_sha256": "d4267ea95919b10932ef6f7c5c31dc7ad29e463e2267c3c55d881532b0f89a86",
        "target_bundle_sha256": "507c54172fad669001adf78945cf5f7ec5f516c7d718dc30249a080e82919736",
        "target_source_commit": "e9b0b6d9bbd3938ab2ba2baceaff6e2f69714a46",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I317: closed revision 16, exact 1265/1266 original components.
    # Archive CI must independently verify both extracted component sets.
    # No live execution authority is granted by this static review.
    {
        "registry_sha256": "d95d87f146db88b6bac8c85160881926d254334d3bfaca1efdd2c3e14b5329ce",
        "source_release_id": "clientflow-1.4.15-seq-1265",
        "target_release_id": "clientflow-1.4.16-seq-1266",
        "source_bundle_sha256": "507c54172fad669001adf78945cf5f7ec5f516c7d718dc30249a080e82919736",
        "target_bundle_sha256": "b5c1a91f14e5214ca9cf2f9a3e0856d27b2606dcff6bedc9fd8183a47333246c",
        "target_source_commit": "b793a0fa502e589ca786cbda4c19efb308e40cfb",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I353: closed revision 17; exact reviewed original 1266/1267 components.
    # Require independent archive extraction verification and existing live gates.
    {
        "registry_sha256": "19c525e1f801f3992abbe15803fe73d6229ac5f286e7716a458244296fd33a20",
        "source_release_id": "clientflow-1.4.16-seq-1266",
        "target_release_id": "clientflow-1.4.17-seq-1267",
        "source_bundle_sha256": "b5c1a91f14e5214ca9cf2f9a3e0856d27b2606dcff6bedc9fd8183a47333246c",
        "target_bundle_sha256": "496c4343e86211e00f45a4e9c1e7b100a8c2e4c0d6238b70471bd2058b0eb09d",
        "target_source_commit": "8e655c4155a4a6275fed87ae6debc30533751af9",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # 69F-I442: closed revision 18, exact original 1267/1268 components.
    # Archive CI must independently verify both extracted component sets.
    # Existing authenticated arm and live qualification gates remain required.
    {
        "registry_sha256": "a2fb720c230b374a6a9a141421df194da5e6e730a78b754d2b9b86baa4bb1255",
        "source_release_id": "clientflow-1.4.17-seq-1267",
        "target_release_id": "clientflow-1.4.18-seq-1268",
        "source_bundle_sha256": "496c4343e86211e00f45a4e9c1e7b100a8c2e4c0d6238b70471bd2058b0eb09d",
        "target_bundle_sha256": "5db03f1d6702c4021b6d4f35a5babbb641d91e63a37dc5b012e16598949b091d",
        "target_source_commit": "278d7db9bf3aa06501c741f338f83f25df3a02fd",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # Closed revision 19, exact original 1268/1269 components.
    # Archive CI must independently verify both extracted component sets.
    # Existing authenticated arm and live qualification gates remain required.
    {
        "registry_sha256": "68bb06f8392ff8674b759fed1e29e1bf4db62ef1185a0ac526324c85a5720b02",
        "source_release_id": "clientflow-1.4.18-seq-1268",
        "target_release_id": "clientflow-1.4.19-seq-1269",
        "source_bundle_sha256": "5db03f1d6702c4021b6d4f35a5babbb641d91e63a37dc5b012e16598949b091d",
        "target_bundle_sha256": "c422e83e5c892739fa2f71bb8c4a1454b86bd901b04f74a6bc727ba49161b801",
        "target_source_commit": "fb146e6ba85b897acca42b34280935cbe6e25656",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # I532-B: closed revision 20; original 1269/1270 Git and retained TAR
    # guard/unit bytes independently verified. Archive CI must reverify both.
    # Authenticated arm and all live qualification gates remain required.
    {
        "registry_sha256": "648b5faa7353be616f45b019fb03709da264c5e6c07e10b5c0f9e6aba57b2cd5",
        "source_release_id": "clientflow-1.4.19-seq-1269",
        "target_release_id": "clientflow-1.4.20-seq-1270",
        "source_bundle_sha256": "c422e83e5c892739fa2f71bb8c4a1454b86bd901b04f74a6bc727ba49161b801",
        "target_bundle_sha256": "314d4b45ab60e8906a6a56e279f3c817c5461a6a0c60496953940b457d5e99e4",
        "target_source_commit": "3f20487c2c957b453435f290115d79a5cc80ff54",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # I575/I576: closed revision 21; original 1270/1271 Git and retained TAR
    # guard/unit bytes independently verified. Archive CI must reverify both.
    # Authenticated arm and all live qualification gates remain required.
    {
        "registry_sha256": "6f82bd0623d48f30c435bba55a9a8ad4bc6438b11bfefaf786c4a31d67136120",
        "source_release_id": "clientflow-1.4.20-seq-1270",
        "target_release_id": "clientflow-1.4.21-seq-1271",
        "source_bundle_sha256": "314d4b45ab60e8906a6a56e279f3c817c5461a6a0c60496953940b457d5e99e4",
        "target_bundle_sha256": "47dc3dd292521cf89b99fc0e5f1c19aa03d58ccb992e6f93239fdaab5d105c02",
        "target_source_commit": "3e3f11875cc783433386a4f9afa62384bfdd9580",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # I599/I599-B: closed revision 22, exact retained 1271/1272 TAR and Git
    # guard/unit bytes verified. Independent archive CI rechecks both.
    # Authenticated arm and all physical qualification gates still apply.
    {
        "registry_sha256": "90be5b39de18fae8c858e1f7659023bfcb858aad255a7f59787d80903ce67975",
        "source_release_id": "clientflow-1.4.21-seq-1271",
        "target_release_id": "clientflow-1.4.22-seq-1272",
        "source_bundle_sha256": "47dc3dd292521cf89b99fc0e5f1c19aa03d58ccb992e6f93239fdaab5d105c02",
        "target_bundle_sha256": "7c0fb84e6e8a4df1d69d35dac18eeca1faca5fab9900e2947ffe417a9ab61f8e",
        "target_source_commit": "5ce25f886083bd55d34b5b2e7b3aaf2ec1fb223e",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
    # Closed revision 23. Both retained bundles and their guard and unit
    # matched the original sources. Recheck both in independent archive CI.
    {
        "registry_sha256": "a069fec8856e50eabaa268ed8eaf47e32066b1e6a175eda04652fdaccfc8f96e",
        "source_release_id": "clientflow-1.4.22-seq-1272",
        "target_release_id": "clientflow-1.4.23-seq-1273",
        "source_bundle_sha256": "7c0fb84e6e8a4df1d69d35dac18eeca1faca5fab9900e2947ffe417a9ab61f8e",
        "target_bundle_sha256": "7b32a40e82b6dcfa58de0d68cdaf8f8cf246141f01f043db960454495263fa6c",
        "target_source_commit": "d88c0ae268b7639a115a840b1d2f5734c349b564",
        "guard_sha256": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
        "unit_sha256": "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    },
)
KEYS = {"registry_sha256", "source_release_id", "target_release_id",
        "source_bundle_sha256", "target_bundle_sha256", "target_source_commit",
        "guard_sha256", "unit_sha256"}


def reviewed_for(policy, client_id):
    from . import clientflow_machine_install as machine
    from .clientflow_fleet_review_chain import reviewed_retained_release_ids

    managed.require(all(isinstance(pin, dict) and set(pin) == KEYS
                        for pin in REVIEW_PINS)
                    and len({(pin["source_release_id"], pin["target_release_id"])
                             for pin in REVIEW_PINS}) == len(REVIEW_PINS),
                    "Invalid append-only machine recovery exercise pins")
    matches = [pin for pin in REVIEW_PINS
               if pin["target_release_id"] == policy.target["target_release_id"]
               and pin["source_release_id"] == policy.source["target_release_id"]]
    managed.require(len(matches) <= 1, "Ambiguous recovery exercise review")
    if not matches:
        return None
    pin = matches[0]
    scope = machine.fleet_scope(policy, client_id)
    managed.require(isinstance(pin, dict) and set(pin) == KEYS
        and scope is not None and policy.enabled is False
        and pin["registry_sha256"] == scope["registry"]
        and pin["source_bundle_sha256"] == policy.source["bundle_sha256"]
        and pin["target_bundle_sha256"] == policy.target["bundle_sha256"]
        and pin["target_source_commit"] == policy.target["source_commit"]
        and all(isinstance(pin[k], str) and re.fullmatch(r"[a-f0-9]{64}", pin[k])
                for k in ("guard_sha256", "unit_sha256")),
        "Exact reviewed recovery exercise identity differs")
    managed.require({scope["source"], scope["target"]} <=
                    reviewed_retained_release_ids(scope["registry"]),
                    "Recovery exercise requires both retained releases")
    return {"schema_version": 1, "review_sha256": fingerprint(pin)}


def validate_binding(document, deployment, policy):
    expected = reviewed_for(policy, deployment.client_id)
    managed.require(expected is not None and isinstance(document, dict)
        and set(document) == set(expected)
        and type(document["schema_version"]) is int and document == expected,
        "Machine recovery exercise lacks exact immutable review")
    return document


def order_binding(session, deployment, policy):
    from . import clientflow_machine_install as machine
    events = managed._events(session, deployment.id, "managed_forward_authorized")
    managed.require(len(events) == 1 and events[0].credential_id is None
        and isinstance(events[0].payload, dict), "Machine order evidence missing")
    binding = events[0].payload.get(machine.ORDER_FIELD)
    managed.require(isinstance(binding, dict), "Machine order binding missing")
    if FIELD not in binding:
        return None
    validate_binding(binding[FIELD], deployment, policy)
    return binding


def available_binding(session, policy, client_id):
    """Call only under existing release/client/database authority locks."""
    from .clientflow_qualification_planning import QUALIFICATION_EVENT

    reviewed = reviewed_for(policy, client_id)
    if reviewed is None:
        return None
    # Preserve the first exercise permanently, regardless of its outcome.
    prior = session.exec(select(ClientFlowDeploymentEvent.id).join(
        ClientFlowDeployment, ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id
    ).where(ClientFlowDeployment.target_release_id == policy.target["target_release_id"],
        ClientFlowDeploymentEvent.event_type == QUALIFICATION_EVENT).limit(1)).first()
    return reviewed if prior is None else None


def pending_arm(session, deployment, credential_id):
    """Discover only an already-created, exact reviewed machine order.

    This cannot create an order, change its target or arm a human exercise.
    A root-side durable receipt is still mandatory before the POST.
    """
    from . import clientflow_qualification_authority as qualification

    if (deployment is None or deployment.requested_by_user_id is not None
            or deployment.completed_at is not None or deployment.state != "authorized"):
        return None
    policy = qualification.marker(session, deployment)
    if policy is None:
        return None
    qualification.credential_binding(session, deployment, credential_id)
    managed.require_credential(session, deployment, credential_id)
    if qualification.armed(session, deployment, policy):
        return None
    return qualification.preview_arm(session, deployment, credential_id)


def qualification_clients(session, policy, approved):
    """Scope general release qualification to its actual reviewed exercise.

    Other approved clients remain in the full durable installation inventory.
    They must not receive implicit updates or deliberate recovery tests.
    Old observations retain their original scope and semantics.
    """
    from . import clientflow_qualification_authority as qualification
    from .clientflow_qualification_planning import QUALIFICATION_EVENT

    if policy.target["target_release_sequence"] < FIRST_SCOPED_SEQUENCE:
        return set(approved)
    rows = session.exec(select(ClientFlowDeployment).join(
        ClientFlowDeploymentEvent,
        ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id,
    ).where(ClientFlowDeployment.target_release_id == policy.target["target_release_id"],
        ClientFlowDeploymentEvent.event_type == QUALIFICATION_EVENT).limit(2)).all()
    managed.require(len(rows) <= 1, "Ambiguous release qualification exercise")
    if not rows:
        return set()
    row = rows[0]
    historical = qualification.marker(session, row)
    managed.require(row.requested_by_user_id is None and historical is not None
        and historical.target == policy.target and historical.revision == policy.revision
        and historical in managed.active_policies()
        and row.client_id in approved and order_binding(session, row, historical) is not None,
        "Release qualification exercise scope differs")
    return {row.client_id}


def require_pre_activation(session, deployment, policy, *, lock=False):
    """Permit arming only on the current reviewed, closed machine runtime."""
    from . import clientflow_machine_install as machine
    from . import clientflow_qualification_authority as qualification
    from .clientflow_deployments import utcnow

    binding = order_binding(session, deployment, policy)
    managed.require(binding is not None and deployment.requested_by_user_id is None
        and binding["authority"] == machine.AUTHORITY
        and deployment.completed_at is None
        and deployment.state in machine.PREACTIVATION
        and os.environ.get(qualification.ENABLE_FLAG, "0") == "0",
        "Machine recovery exercise is not open")
    machine.require_current_scope(policy)
    managed.require_managed_interlocks()
    managed.require_control_binding(session, policy, lock=lock)
    managed.require_transition_security(policy)
    managed.require(utcnow() <= deployment.requested_at + timedelta(seconds=qualification.WINDOW_SECONDS),
                    "Machine recovery exercise window expired")
    qualification.credential_binding(session, deployment, binding["credential_id"])
    managed.require_scope_binding(session, deployment)
    managed.require_credential(session, deployment, binding["credential_id"])
    return policy


def require_arm_history(session, deployment, policy):
    """Historic machine arm, activation and restoration must be ordered."""
    from . import clientflow_qualification_authority as qualification

    binding = order_binding(session, deployment, policy)
    managed.require(binding is not None, "Machine recovery exercise binding missing")
    arms = managed._events(session, deployment.id, qualification.ARM_EVENT)
    windows = managed._events(session, deployment.id, qualification.WINDOW_EVENT)
    activation = managed._credential_event(session, deployment, "activation_started")
    start = managed._credential_event(session, deployment, "rollback_started")
    finish = managed._credential_event(session, deployment, "rolled_back")
    managed.require(len(arms) == len(windows) == 1
        and arms[0].credential_id == activation.credential_id == start.credential_id
            == finish.credential_id == binding["credential_id"]
        and deployment.requested_at <= windows[0].received_at <= arms[0].received_at
            <= activation.received_at <= start.received_at
            <= deployment.completed_at <= finish.received_at
        and activation.received_at <= deployment.requested_at + timedelta(seconds=qualification.WINDOW_SECONDS),
        "Machine recovery arming or activation chronology differs")


def expired_unarmed_id(session, target_id, *, now):
    """No query on normal releases; only a pinned exercise may be reconciled."""
    from .clientflow_qualification_authority import WINDOW_SECONDS
    from .clientflow_qualification_planning import QUALIFICATION_EVENT

    if not any(pin["target_release_id"] == target_id for pin in REVIEW_PINS):
        return None
    ids = session.exec(select(ClientFlowDeployment.id).join(
        ClientFlowDeploymentEvent,
        ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id
    ).where(ClientFlowDeployment.target_release_id == target_id,
        ClientFlowDeployment.requested_by_user_id.is_(None),
        ClientFlowDeployment.completed_at.is_(None),
        ClientFlowDeployment.state == "authorized",
        ClientFlowDeployment.requested_at < now - timedelta(seconds=WINDOW_SECONDS),
        ClientFlowDeploymentEvent.event_type == QUALIFICATION_EVENT).limit(2)).all()
    managed.require(len(ids) <= 1, "Ambiguous expired recovery exercise")
    return ids[0] if ids else None


def reconcile_expired_unarmed(session, deployment_id, *, now):
    """Cancel only an expired, never delivered or armed order under locks.

    Armed or staged recovery is never treated as harmless expiry. Preserve the
    original row and receipt history; cancellation does not grant another test.
    """
    from . import clientflow_machine_install as machine
    from . import clientflow_qualification_authority as qualification
    from .clientflow_deployments import cancel_deployment, deployment_for_update

    observed = session.get(ClientFlowDeployment, deployment_id)
    managed.require(observed is not None, "Recovery exercise disappeared")
    managed.lock_system_client(session, observed.client_id)
    policy = qualification.marker(session, observed)
    managed.require(policy is not None and observed.requested_by_user_id is None,
                    "Expected a machine recovery exercise")
    machine.require_current_scope(policy)
    managed.require_control_binding(session, policy, lock=True)
    managed.require_managed_interlocks()
    row = deployment_for_update(session, deployment_id)
    session.refresh(row)
    managed.require(qualification.marker(session, row) == policy,
                    "Recovery exercise changed under lock")
    if (row.state != "authorized" or row.completed_at is not None
            or now <= row.requested_at + timedelta(seconds=qualification.WINDOW_SECONDS)
            or managed.has_slot(session, row)
            or managed._events(session, row.id, qualification.ARM_EVENT)):
        return False
    authenticated = session.exec(select(ClientFlowDeploymentEvent.id).where(
        ClientFlowDeploymentEvent.deployment_id == row.id,
        ClientFlowDeploymentEvent.credential_id.is_not(None)).limit(1)).first()
    managed.require(authenticated is None, "Expired exercise has authenticated activity")
    cancel_deployment(session, deployment_id=row.id,
                      reason="Machine recovery exercise expired before arm")
    return True
