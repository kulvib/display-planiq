"""Immutable package and compatibility checks for managed manual rollback.

Not a delivery API or authorization to mutate a host. The managed issuer
must also hold live client/operation locks, establish authenticated installed
predecessor evidence and obtain a durable local execution claim.
"""
from __future__ import annotations

import tarfile

from clientflow_release_format.archive import ArchiveError
from clientflow_release_format.bundle import BundleFormatError, open_verified_bundle_structure
from clientflow_release_format.constants import INSTALL_MODE_UPDATE
from clientflow_release_format.rollback_permit import (
    RollbackPermitError, parse_rollback_trust, SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE,
)
from .clientflow_managed_release_registry import validate_registry, release_record, require
from .clientflow_release_security_policy import require_centrally_eligible_release
from .clientflow_release_artifacts import (
    _artifact_path, _artifact_from_verified_bundle, _validate_open_artifact_file,
)


def registered_reverse_edge(registry, *, source_id, target_id):
    """Only an ordinary retained predecessor of an approved forward edge."""
    validate_registry(registry)
    retained = set(registry["retained_release_ids"])
    archived = set(registry.get("archived_qualification_ids", []))
    require(source_id != target_id and {source_id, target_id} <= retained
            and not {source_id, target_id} & archived,
            "Rollback kræver to ordinære retained releases")
    require(any(edge["source_release_id"] == target_id
                and edge["target_release_id"] == source_id
                for edge in registry["transitions"]),
            "Rollback kræver en registreret fremadrettet forgænger")
    source, target = release_record(registry, source_id), release_record(registry, target_id)
    for row in (source, target):
        snap = row["snapshot"]
        require_centrally_eligible_release(release_id=snap["target_release_id"],
                                           release_sequence=snap["target_release_sequence"])
    require(source["snapshot"]["target_release_sequence"] >= SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE,
            "Historisk usigneret rollback er ikke tilladt")
    return source, target


def read_payload_trust(payload, root):
    """Read exactly one bounded trust file from the already verified inode."""
    name = root + "/release/rollback-trust.json"
    try:
        with payload.open() as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
            members = [member for member in archive.getmembers() if member.name == name]
            if (len(members) != 1 or not members[0].isfile()
                    or members[0].uid != 0 or members[0].gid != 0
                    or members[0].mode & 0o022 or not 1 <= members[0].size <= 4096):
                raise RollbackPermitError("Godkendt release mangler entydig sikker rollback-trust")
            handle = archive.extractfile(members[0])
            if handle is None:
                raise RollbackPermitError("Rollback-trust kan ikke læses")
            with handle:
                raw = handle.read(4097)
            if len(raw) != members[0].size:
                raise RollbackPermitError("Rollback-trust er afkortet")
        payload.assert_unchanged()
        return parse_rollback_trust(raw)
    except (OSError, tarfile.TarError, ArchiveError) as exc:
        raise RollbackPermitError("Release-trust kunne ikke verificeres") from exc


def approved_source_trust(row, *, expected_manifest_sha256=None):
    """Bind trust and optional reported manifest to the same verified inode."""
    from .clientflow_local_retention_review import digest
    snap = row["snapshot"]
    path = _artifact_path(snap["target_release_id"])
    handle = None
    try:
        manifest, payload, size, sha, handle = open_verified_bundle_structure(
            path, require_deployable=True, required_install_mode=INSTALL_MODE_UPDATE)
        _validate_open_artifact_file(handle)
        artifact = _artifact_from_verified_bundle(row["release"], path=path, manifest=manifest,
                                                   bundle_size=size, bundle_sha256=sha)
        require({
            "target_release_id": artifact.release_id,
            "target_version": artifact.version,
            "target_release_sequence": artifact.release_sequence,
            "bundle_size": artifact.bundle_size,
            "bundle_sha256": artifact.bundle_sha256,
            "release_approval_reference": artifact.approval_reference,
            "release_candidate_sha256": artifact.candidate_sha256,
            "source_commit": artifact.source_commit,
        } == snap, "Rollback trust-artifact matcher ikke godkendte bytes")
        require(expected_manifest_sha256 is None or digest(manifest) == expected_manifest_sha256,
                "Rollback artifact or reported manifest differs")
        return read_payload_trust(payload, manifest["payload"]["root"])
    except BundleFormatError as exc:
        raise RollbackPermitError("Rollback trust-artifact kunne ikke verificeres") from exc
    finally:
        if handle is not None:
            handle.close()


def require_matching_signer(trust, *, key_id, public_key_b64, policy_revision,
                            minimum_safe_release_sequence, target_sequence):
    """No implicit key rotation or override of the source's pinned floors."""
    if trust["enabled"] is not True:
        raise RollbackPermitError("Godkendt kilderelease understøtter ikke manuel rollback")
    key = next((key for key in trust["keys"]
                if key["key_id"] == key_id and key["public_key_b64"] == public_key_b64), None)
    if key is None:
        raise RollbackPermitError("Signer matcher ikke kildereleasens pinned trust")
    if (type(policy_revision) is not int or policy_revision < key["min_policy_revision"]
            or type(minimum_safe_release_sequence) is not int
            or minimum_safe_release_sequence < key["minimum_safe_release_sequence"]
            or type(target_sequence) is not int or target_sequence < minimum_safe_release_sequence):
        raise RollbackPermitError("Rollback overtræder kildereleasens sikkerhedsgulv")
    return dict(key)



def review_managed_rollback(session, *, client_id):
    """Explicit, read-only review of the exact last successful forward edge.

    This cannot authorize rollback, generate permits or attest the current
    local predecessor. No fleet polling, no browser exposure of signer
    material. Expired unresolved permits remain blockers.
    """
    from sqlmodel import select
    from . import clientflow_managed_rollout as managed
    from .client_presence import load_client_presence
    from .clientflow_deployments import active_deployment, unacknowledged_recovery_failure
    from .clientflow_release_security_policy import read_release_security_policy
    from .clientflow_rollback_models import ClientFlowRollbackPermit
    from .clientflow_rollback_signing import configured_public_identity, enabled
    from .clientflow_update_auth import active_update_credential
    from .clientflow_retention_reservation import require_no_pending
    from .models import Client
    from .system_control import active_system_command

    checks = []
    result = {"mode": "read_only_managed_rollback_review", "client_id": client_id,
              "source": None, "target": None, "checks": checks,
              "rollback_authorized": False, "local_predecessor_verified": False,
              "execution_claim_verified": False, "signing_enabled": False}

    def check(name, action):
        try:
            value = action()
        except (ValueError, RuntimeError, OSError):
            checks.append({"id": name, "verified": False})
            return None
        checks.append({"id": name, "verified": True})
        return value

    def client_state():
        client = session.get(Client, client_id)
        require(client is not None and client.deleted_at is None and client.status == "approved",
                "Client is not approved")
        return client

    client = check("approved_client", client_state)
    if client is None:
        return result

    def idle():
        require_no_pending(session, client_id=client_id)
        require(active_system_command(session, client_id) is None
                and active_deployment(session, client_id=client_id) is None
                and unacknowledged_recovery_failure(session, client_id=client_id) is None,
                "Client has unresolved operations")
        require(session.exec(select(ClientFlowRollbackPermit.id).where(
            ClientFlowRollbackPermit.client_id == client_id,
            ClientFlowRollbackPermit.state == "issued").limit(1)).first() is None,
            "Unresolved rollback permit")
        return True

    check("operation_quiescence", idle)

    def credential():
        row = active_update_credential(session, client_id=client_id)
        require(row is not None, "Update credential missing")
        return True

    check("active_update_identity", credential)

    def history():
        row = managed.latest_order(session, client_id)
        require(row is not None and row.state == "succeeded" and row.completed_at is not None
                and row.allow_downgrade is False, "Exact successful managed installation missing")
        policy = managed.historical_order_policy(session, row)
        managed.require_success_evidence(session, row, policy)
        source, target = registered_reverse_edge(managed.load_registry(),
            source_id=policy.target["target_release_id"], target_id=policy.source["target_release_id"])
        require(source["snapshot"] == policy.target and target["snapshot"] == policy.source,
                "Registered reverse edge differs from installed history")
        require(all(client.ubuntu_version in r["release"]["ubuntu_compatibility"]["certified_versions"]
                    for r in (source, target)), "Ubuntu compatibility missing")
        return source, target

    edge = check("registered_predecessor", history)
    if edge is None:
        return result
    source, target = edge
    result["source"] = dict(source["snapshot"])
    result["target"] = dict(target["snapshot"])

    def presence():
        status = load_client_presence(session, client).status
        require(status.is_online and status.agent_version == source["snapshot"]["target_version"],
                "Fresh status differs")
        return True

    check("fresh_source_status", presence)
    trust = check("immutable_source_trust", lambda: approved_source_trust(source))
    if trust is not None:
        check("source_accepts_signed_rollback", lambda: require(trust["enabled"] is True,
                                                             "Source has rollback disabled"))
    identity = check("configured_signer", configured_public_identity)
    if trust is not None and identity is not None:
        def signer_matches():
            policy = read_release_security_policy()
            return require_matching_signer(trust, **identity, policy_revision=policy["revision"],
                minimum_safe_release_sequence=policy["minimum_safe_release_sequence"],
                target_sequence=target["snapshot"]["target_release_sequence"])
        check("pinned_signer_and_policy", signer_matches)
    try:
        result["signing_enabled"] = enabled()
    except RuntimeError:
        pass
    return result
