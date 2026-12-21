"""Fixed, server-only diagnostics for the ordinary checkpoint GET.

No exception text, request/actor/credential data, SQL, tokens, challenge,
payloads or proof values are emitted. This tracer never makes an admission
decision and is private to one request across the sequential worker handoff.
"""
import logging
import time

logger = logging.getLogger(__name__)

PHASES = frozenset({
    "relay_before", "snapshot_acquire", "snapshot_configure", "snapshot_auth",
    "snapshot_observe", "installation", "rd_binding", "ls_binding", "shared_epoch",
    "release_projection", "control_projection", "rd_projection",
    "rd_credential", "rd_session", "rd_receipt", "rd_transport",
    "media_sample", "media_binding", "snapshot_result", "snapshot_release",
    "relay_after", "seal",
})
# Only exact, known server constants may be translated. Anything else is an
# opaque denial; never interpolate the underlying exception or its arguments.
REASONS = {
    "Read-only checkpoint transaction required": "snapshot_not_read_only",
    "Native RD control session already exists": "relay_not_open",
    "Native relay identity differs": "relay_identity",
    "Native relay belongs to a different principal": "relay_principal",
    "Native relay belongs to a different login": "relay_login",
    "Native relay sockets not ready": "relay_sockets",
    "Native relay observation pending": "relay_traffic",
    "Native relay control channel differs": "relay_control",
    "Native relay agent credential differs": "relay_credential",
    "Native relay managed request differs": "relay_managed_request",
    "Native relay managed channel not ready": "relay_managed_channel",
    "Native relay idle deadline expired": "relay_idle",
    "Native relay changed during checkpoint": "relay_replaced",
    "Current authenticated same-boot evidence missing": "same_boot_pending",
    "Remote Desktop identity not approved": "rd_admission",
    "Remote Desktop identity differs": "rd_identity",
    "Current RD binding missing": "rd_binding_missing",
    "Current Livestream binding missing": "ls_binding_missing",
    "Live installation identity differs": "ls_installation",
    "Live configuration identity differs": "ls_configuration",
    "Exact Livestream credential missing": "ls_credential",
    "RD and Livestream installation identity differs": "shared_epoch",
    "Exact closed installation required": "installation_not_closed",
    "Release administration projection differs": "release_projection_mismatch",
    "Control Room projection differs from authenticated runtime": "control_projection_mismatch",
    "Live administrative projections not verified": "administrative_projection_missing",
    "Live release projection not verified": "release_projection_missing",
    "Live control projection not verified": "control_projection_missing",
    "Live relay credential changed": "rd_credential_changed",
    "Live ordinary RD session changed": "rd_session_changed",
    "Native relay receipt identity differs": "rd_receipt_identity",
    "Unexpected native transport evidence": "rd_receipt_shape",
    "Native transport identity differs": "rd_transport_identity",
    "Invalid forwarded binary counters": "rd_transport_counters",
    "Native transport chronology differs": "rd_transport_chronology",
    "Native transport after session close": "rd_transport_closed",
    "Ordinary relay observation missing": "rd_transport_missing",
    "Livestream credential differs": "media_credential_changed",
    "Trusted runner not configured": "seal_unavailable",
}
DB_REASONS = {
    "40001": "database_serialization",
    "40P01": "database_deadlock",
    "55P03": "database_lock_unavailable",
    "57014": "database_query_cancelled",
}


def denial_reason(exc, *, database=False):
    if database:
        original = getattr(exc, "orig", None)
        code = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
        return DB_REASONS.get(code, "database_unavailable") if type(code) is str else "database_unavailable"
    if isinstance(exc, ValueError):
        args = exc.args
        if len(args) == 1 and type(args[0]) is str:
            return REASONS.get(args[0], "validation_denied")
        return "validation_denied"
    return "observation_unavailable"


class CheckpointTrace:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._started = self._phase_started = clock()
        self._phase = "relay_before"

    def mark(self, phase):
        # Even accidental future caller-supplied strings never reach logs.
        self._phase = phase if type(phase) is str and phase in PHASES else "unknown"
        self._phase_started = self._clock()

    def denied(self, exc, *, database=False):
        now = self._clock()
        target = logger if logger.isEnabledFor(logging.INFO) else logging.getLogger("uvicorn.error")
        target.info(
            "operator_browser_checkpoint_denied phase=%s reason=%s elapsed_ms=%d phase_ms=%d",
            self._phase, denial_reason(exc, database=database),
            max(0, int((now-self._started)*1000)),
            max(0, int((now-self._phase_started)*1000)),
        )
