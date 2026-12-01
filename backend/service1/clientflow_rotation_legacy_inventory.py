"""One-time, separately authenticated inventory bridge for immutable 1254.

The installed source predates the System survey protocol. Reuse its Update
DPoP identity, not a forged System status/command or pasted operator JSON.
Only the attended 1254 -> 1255 outgoing recovery on the sole test client is
eligible. The append-only observation grants no release or deletion authority.
All observations are revalidated under the ordinary rotation authority locks.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import os

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_deployments import append_event
from .clientflow_local_retention_review import LocalReleaseObservation, ID
from .clientflow_managed_release_registry import transition_record
from .clientflow_qualification_evidence import require_acceptance_recovery
from .clientflow_release_admin_models import ClientFlowPhysicalAcceptance, ClientFlowReleaseControl
from .clientflow_rotation_inventory import _aware, _uuid, reconcile_rotation_surveys
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeploymentEvent, ClientFlowUpdateCredential
from .models import Client

FLAG = "CLIENTFLOW_LEGACY_ROTATION_INVENTORY_ENABLED"
PROTOCOL = "legacy_update_v1"
EVENT = "legacy_rotation_inventory_observed"
CLIENT_ID = 3
PREVIOUS = "clientflow-1.4.2-seq-1252"
SOURCE = "clientflow-1.4.4-seq-1254"
TARGET = "clientflow-1.4.5-seq-1255"
SOURCE_SHA = "47506835d899e7e6f826c80281862adff20056174721e182c81126042fb18637"
TARGET_SHA = "2b00fdeae09e28fd216f114a6dba53ec02607c63c8af9040e06124b7b2baa57a"


class LegacyInventory(BaseModel):
    # The immutable 1254 automatic rollback transaction deliberately clears
    # its prior previous pointer. Never invent or rewrite that pointer.
    model_config = ConfigDict(extra="forbid", strict=True)
    active_release_id: str = Field(pattern=ID, max_length=160)
    previous_release_id: None
    highest_release_sequence: int = Field(gt=0, le=2147483647)
    records: list[LocalReleaseObservation] = Field(min_length=2, max_length=128)


class LegacyInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    registry_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    boot_id: str = Field(min_length=36, max_length=36)
    observed_at: str = Field(min_length=20, max_length=64)
    inventory_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    inventory: LegacyInventory


def require_scope(registry):
    """Pure scope check: never enable a general-purpose legacy channel."""
    active = registry["active"]
    before = {"source_release_id": PREVIOUS, "target_release_id": SOURCE,
              "revision": 4, "enabled": False}
    after = {"source_release_id": SOURCE, "target_release_id": TARGET,
             "revision": 5, "enabled": False}
    managed.require(active in (before, after), "Legacy survey transition differs")
    src, dst = transition_record(registry, source=SOURCE, target=TARGET, revision=5)
    previous, installed = transition_record(registry, source=PREVIOUS, target=SOURCE, revision=4)
    managed.require(installed == src
                    and src["snapshot"]["bundle_sha256"] == SOURCE_SHA
                    and dst["snapshot"]["bundle_sha256"] == TARGET_SHA
                    and dst["snapshot"]["target_release_sequence"] == 1255,
                    "Legacy survey approved bytes differ")
    if active == before:
        from .clientflow_qualification_planning import registered_qualification
        managed.require(registered_qualification(registry) == (src, dst, 5),
                        "Legacy survey requires exact preregistered target")
    else:
        managed.require({SOURCE, TARGET} <= set(registry["retained_release_ids"]),
                        "Legacy survey requires exact retained successor")
    return managed.ReleasePolicy(previous["snapshot"], installed["snapshot"],
                                 installed["release"], 4, False)


def _live(session, registry, *, deployment_id, credential_id=None, now, lock=False):
    managed.require(os.environ.get(FLAG) == "1", "Legacy inventory bridge is closed")
    policy = require_scope(registry)
    if lock:
        managed.lock_system_client(session, CLIENT_ID)
    ids = session.exec(select(Client.id).order_by(Client.id).limit(2)).all()
    managed.require(ids == [CLIENT_ID], "Legacy inventory requires the sole reviewed test client")
    query = select(ClientFlowReleaseControl).where(ClientFlowReleaseControl.id == 1)
    if lock:
        query = query.with_for_update()
    control = session.exec(query).one_or_none()
    managed.require(control is not None
                    and managed.require_managed_binding(managed.load_catalog(), control) == policy.target
                    and control.revision == 5, "Legacy survey requires promoted closed 1254")
    managed.require_transition_security(policy)
    managed.require_centrally_eligible_release(release_id=TARGET, release_sequence=1255)
    managed.require_quiescent_release_authority(session, now=now)
    latest = managed.latest_order(session, CLIENT_ID)
    managed.require(latest is not None and latest.id == deployment_id
                    and latest.state == "rolled_back" and latest.completed_at is not None,
                    "Legacy survey recovery is not the latest completed order")
    client = managed.require_physical_target(session, CLIENT_ID, policy)
    managed.require_scope_binding(session, latest, client)
    credentials = session.exec(select(ClientFlowUpdateCredential).where(
        ClientFlowUpdateCredential.client_id == CLIENT_ID,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(len(credentials) == 1 and (credential_id is None or credentials[0].id == credential_id),
                    "Legacy survey credential changed")
    credential = credentials[0]
    managed.require_credential(session, latest, credential.id)
    rows = session.exec(select(ClientFlowPhysicalAcceptance).where(
        ClientFlowPhysicalAcceptance.client_id == CLIENT_ID,
        ClientFlowPhysicalAcceptance.release_id == SOURCE,
        ClientFlowPhysicalAcceptance.bundle_sha256 == SOURCE_SHA,
        ClientFlowPhysicalAcceptance.decision == "accepted").limit(2)).all()
    managed.require(len(rows) == 1, "Legacy survey physical acceptance missing")
    acceptance = rows[0]
    proof = require_acceptance_recovery(session, acceptance, policy)
    managed.require(proof == {"kind": "outgoing_qualification_restore", "deployment_id": latest.id,
        "client_id": CLIENT_ID, "failed_release_id": TARGET, "failed_bundle_sha256": TARGET_SHA,
        "restored_release_id": SOURCE, "restored_bundle_sha256": SOURCE_SHA, "policy_revision": 5},
        "Legacy survey recovery proof differs")
    return client, credential, latest, acceptance, proof


def validate_report(registry, report, *, now):
    database = {"database_snapshot_complete": True, "blockers": [],
                "clients": {CLIENT_ID: {"release_id": SOURCE, "evidence": "durable_installation"}}}
    result = reconcile_rotation_surveys(registry, database, {CLIENT_ID: report}, now=_aware(now))
    managed.require(result["installed"] == {CLIENT_ID: SOURCE}
                    and result["installed_high_water"] == {CLIENT_ID: 1255}
                    and report["inventory"]["previous_release_id"] is None
                    and any(row["target_release_id"] == PREVIOUS for row in report["inventory"]["records"]),
                    "Legacy survey lacks exact staged retry or historical predecessor")
    return result


def record(session, *, client_id, credential_id, deployment_id, body, now):
    managed.require(type(client_id) is int and client_id == CLIENT_ID, "Wrong legacy survey client")
    registry = managed.load_registry()
    managed.require(body.registry_fingerprint == fingerprint(registry), "Legacy survey registry changed")
    # Reject malformed or stale reports before taking database authority locks.
    # The same report is checked again by the locked collector before rotation.
    report = {"schema_version": 1, "client_id": CLIENT_ID, "observed_at": body.observed_at,
              "inventory": body.inventory.model_dump(), "inventory_sha256": body.inventory_sha256,
              "deletion_authorized": False}
    validate_report(registry, report, now=now)
    client, credential, latest, acceptance, proof = _live(session, registry,
        deployment_id=deployment_id, credential_id=credential_id, now=now, lock=True)
    managed.require(_uuid(body.boot_id) == client.last_boot_id, "Legacy survey boot changed")
    observed = datetime.fromisoformat(body.observed_at)
    managed.require(_aware(acceptance.created_at) <= observed
                    and _aware(latest.completed_at) <= observed,
                    "Legacy survey predates completed acceptance")
    # An authenticated observation event, not an ordinary System completion
    # or deployment-state transition. No credentials or token bytes stored.
    event = append_event(session, deployment_id=latest.id, event_type=EVENT,
        credential_id=credential.id, occurred_at=observed,
        payload={"registry_fingerprint": body.registry_fingerprint, "boot_id": body.boot_id,
                 "organization_id": client.organization_id, "recovery": proof, "report": report})
    session.flush()
    return {"survey_id": event.id, "registry_fingerprint": body.registry_fingerprint,
            "inventory_sha256": body.inventory_sha256, "protocol": PROTOCOL,
            "rotation_authorized": False, "deletion_authorized": False}


def collect(session, registry, database, *, source_registry_fingerprint, now, survey_id=None):
    """Revalidate the latest exact legacy observation while authority is locked."""
    managed.require(database.get("database_snapshot_complete") is True
                    and database.get("blockers") == []
                    and set(database["clients"]) == {CLIENT_ID}
                    and database["clients"][CLIENT_ID]["release_id"] == SOURCE
                    and database["clients"][CLIENT_ID]["evidence"] == "durable_installation",
                    "Legacy inventory does not cover the locked fleet")
    latest = managed.latest_order(session, CLIENT_ID)
    managed.require(latest is not None, "Legacy survey recovery missing")
    client, credential, latest, acceptance, proof = _live(session, registry,
        deployment_id=latest.id, now=now)
    event = session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == latest.id,
        ClientFlowDeploymentEvent.event_type == EVENT,
        ClientFlowDeploymentEvent.payload["registry_fingerprint"].as_string() == source_registry_fingerprint,
    ).order_by(ClientFlowDeploymentEvent.received_at.desc(),
               ClientFlowDeploymentEvent.id.desc()).limit(1)).first()
    managed.require(event is not None and (survey_id is None or _uuid(survey_id) == event.id)
                    and event.credential_id == credential.id
                    and isinstance(event.payload, dict)
                    and set(event.payload) == {"registry_fingerprint", "boot_id", "organization_id", "recovery", "report"}
                    and event.payload["registry_fingerprint"] == source_registry_fingerprint
                    and event.payload["boot_id"] == client.last_boot_id
                    and event.payload["organization_id"] == client.organization_id
                    and event.payload["recovery"] == proof
                    and event.occurred_at is not None and event.received_at is not None
                    and _aware(now)-timedelta(minutes=10) <= _aware(event.received_at) <= _aware(now)+timedelta(seconds=30),
                    "Legacy inventory receipt stale, missing or changed")
    report = event.payload["report"]
    managed.require(_aware(event.occurred_at) == datetime.fromisoformat(report["observed_at"])
                    and _aware(acceptance.created_at) <= _aware(event.occurred_at)
                    and _aware(latest.completed_at) <= _aware(event.occurred_at)
                    and _aware(event.occurred_at) <= _aware(event.received_at)+timedelta(seconds=30),
                    "Legacy inventory receipt time differs")
    result = validate_report(registry, report, now=now)
    return {**result, "survey_id": event.id}
