"""Atomic consumption of a distinct reinstall permit at activation.

Called only under TransactionLock and the exact durable update coordinator
binding, after the normal canonical package approval check. The permit and
activation intent are saved in one atomic state write. No local expiry
exception is available before that write; only exact crash recovery may
resume afterwards. No network issuance or deployment admission here.
"""
import os

from clientflow_release_format.forward_reinstall_permit import require
from clientflow_release_format.rollback_permit import RollbackPermitError
from . import forward_reinstall as verify, transaction as txn
from .filesystem import load_secure_json
from .forward_reinstall_closure import receipt_path
from .local_retention import _digest, _trusted


def requires_permit(layout, state, release_id):
    """Preserve historical ordinary retry behavior outside selected rollback."""
    active = state.get("active_release_id")
    if active is None or active == release_id:
        return False
    if int(release_id.rsplit("-seq-",1)[1]) > state["highest_release_sequence"]:
        return False
    path = receipt_path(layout)
    if not path.exists() and not path.is_symlink():
        return False
    _trusted(path, owner=os.geteuid(), private=True)
    ack = load_secure_json(path, max_bytes=65536, forbidden_mode_bits=0o077)
    closure = ack["closure"]
    require(ack["closure_sha256"] == _digest(closure)
            and closure["closure_authorized"] is True
            and closure["local_claim_released"] is True, "Invalid selected rollback closure")
    installation = closure["installation"]
    return (installation["snapshot"]["target_release_id"] == active
            and installation["highest_release_sequence"] == state["highest_release_sequence"])


def authorize(layout, state, *, deployment_id, release_id, approval, permit_file, coordinator):
    """Return only after verifying and durably committing the exact authority.

    The caller invokes the existing health-gated transaction afterwards.
    Terminal activation never consumes the same deployment again.
    """
    required = requires_permit(layout, state, release_id)
    marker = state.get("forward_reinstall_activation")
    if not required and permit_file is None:
        return
    require(required and deployment_id is not None
            and coordinator == {"schema_version":1,"owner":"update_clientflow","operation_id":deployment_id}
            and state.get("staged_release_id") == release_id
            and state.get("active_release_id") != release_id
            and state["installed"][release_id]["release_sequence"] == state["highest_release_sequence"],
            "Reinstall requires exact approved update reservation and high-water")
    args = dict(deployment_id=deployment_id, expected_target=release_id,
                expected_bundle_sha256=state["installed"][release_id]["bundle_sha256"],
                expected_approval=approval)
    if state.get("activation_intent") is not None:
        require(isinstance(marker, dict) and set(marker) == {"deployment_id","envelope"}
                and marker["deployment_id"] == deployment_id
                and isinstance(marker["envelope"], str), "Reinstall durable intent differs")
        raw = marker["envelope"].encode("ascii")
        if permit_file is not None:
            require(permit_file.is_absolute()
                    and verify.verifier._regular_file(permit_file,max_bytes=8192,forbidden=0o077) == raw,
                    "Reinstall replacement permit denied")
        verify._verify_raw(layout,state,raw=raw,resume=True,**args)
        return
    require(not isinstance(marker,dict) or marker.get("deployment_id") != deployment_id,
            "Reinstall deployment permit already consumed")
    require(permit_file is not None and permit_file.is_absolute(), "Reinstall requires signed permit")
    raw = verify.verifier._regular_file(permit_file,max_bytes=8192,forbidden=0o077)
    verify._verify_raw(layout,state,raw=raw,**args)
    txn._assert_no_temporary_media_override(layout)
    state["forward_reinstall_activation"] = {"deployment_id":deployment_id,"envelope":raw.decode("ascii")}
    txn._append_history(state,"forward_reinstall_authorized",deployment_id=deployment_id,
                        release_id=release_id)
    # _activation_intent saves marker, history and activation intent together.
    txn._activation_intent(layout,state,release_id=release_id,
        release_approval_reference=approval,current_release_id=txn._read_active_release_id(layout))


def authorize_or_deny(*args, **kwargs):
    try:
        return authorize(*args, **kwargs)
    except (RollbackPermitError,OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
        raise txn.TransactionError("Exact forward reinstallation authorization denied") from exc
