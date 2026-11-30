"""Default-closed authenticated retention protocol request contracts."""
from __future__ import annotations

import os
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .clientflow_local_retention_review import LocalRetentionReviewRequest, ID, SHA

ENABLE_FLAG = "CLIENTFLOW_LOCAL_RETENTION_ENABLED"
Hash = Annotated[str, Field(pattern=SHA)]
ReleaseID = Annotated[str, Field(pattern=ID, max_length=160)]
OperationID = Annotated[str, Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")]


def enabled():
    return os.environ.get(ENABLE_FLAG, "false").strip().lower() == "true"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReservationRequest(Strict):
    operation_id: OperationID
    expected_inventory_sha256: Hash
    inventory: LocalRetentionReviewRequest
    recover_only: bool = False


class StatusRequest(Strict):
    reservation_sha256: Hash


class RuntimeObservation(Strict):
    release_id: ReleaseID
    manifest_sha256: Hash
    source_tree_sha256: Hash
    bundle_sha256: Hash
    record_path: str = Field(min_length=1, max_length=512)
    relocated_runtime_sha256: Hash
    normalized_script_rows: Literal[31]
    observed_runtime_sha256: Hash
    observed_record_sha256: Hash
    original_preparation_seal_verified: bool
    historical_pre_relocation_hashes_verified: Literal[False]
    journal_record_sha256: Hash


class LocalIntegrityReport(Strict):
    schema_version: Literal[2]
    operation_id: OperationID
    reservation_sha256: Hash
    inventory_sha256: Hash
    archive_reference_sha256: Hash
    runtime_reference_sha256: Hash
    comparison_schema: Literal["clientflow-relocated-record-v1"]
    verified: list[RuntimeObservation] = Field(min_length=3, max_length=3)
    source_payload_matches_archive: Literal[True]
    relocated_runtime_matches_independent_reference: Literal[True]
    historical_pre_relocation_hashes_verified: Literal[False]
    deletion_authorized: Literal[False]


class ExecutionRequest(StatusRequest):
    local_report: LocalIntegrityReport


class ReconcileRequest(StatusRequest):
    inventory: LocalRetentionReviewRequest
    # The receipt binds the entire historical journal record; it may contain
    # release-specific metadata. Validate its exact shape and digest in ledger.
    local_receipt: dict = Field(max_length=3)
