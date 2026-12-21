"""Regression independent of the SQL/HTTP stack: the trace cannot leak content."""
from types import SimpleNamespace
import unittest

from service1.clientflow_operator_checkpoint_diagnostics import (
    CheckpointTrace, denial_reason,
)


class TestCheckpointDiagnostics(unittest.TestCase):
    def test_only_fixed_codes_for_exact_messages_and_database_states(self):
        for message, reason in [
            ("Native relay managed request differs", "relay_managed_request"),
            ("Current RD binding missing", "rd_binding_missing"),
            ("Current Livestream binding missing", "ls_binding_missing"),
            ("Live release projection not verified", "release_projection_missing"),
            ("Live control projection not verified", "control_projection_missing"),
            ("Native transport chronology differs", "rd_transport_chronology"),
        ]:
            self.assertEqual(denial_reason(ValueError(message)), reason)
        self.assertEqual(denial_reason(ValueError("credential=secret")), "validation_denied")
        self.assertEqual(denial_reason(RuntimeError("token=secret")), "observation_unavailable")
        self.assertEqual(denial_reason(ValueError("Native relay managed request differs: secret")), "validation_denied")
        for code, reason in [
            ("40001", "database_serialization"), ("40P01", "database_deadlock"),
            ("55P03", "database_lock_unavailable"), ("57014", "database_query_cancelled"),
            ("secret", "database_unavailable"), (None, "database_unavailable"),
        ]:
            error = SimpleNamespace(orig=SimpleNamespace(sqlstate=code))
            self.assertEqual(denial_reason(error, database=True), reason)
        legacy = SimpleNamespace(orig=SimpleNamespace(pgcode="55P03"))
        self.assertEqual(denial_reason(legacy, database=True), "database_lock_unavailable")

    def test_per_request_phase_timing_and_no_unknown_phase_or_exception_content(self):
        timestamps = iter([0.0, 0.125, 0.5, 0.75, 1.0, 1.25])
        one = CheckpointTrace(clock=lambda: next(timestamps))
        two = CheckpointTrace(clock=lambda: next(timestamps))
        one.mark("control_projection")
        two.mark("untrusted phase with secret")
        with self.assertLogs("service1.clientflow_operator_checkpoint_diagnostics", level="INFO") as logs:
            one.denied(ValueError("secret request token"))
            two.denied(ValueError("Live ordinary RD session changed"))
        self.assertEqual([r.getMessage() for r in logs.records], [
            "operator_browser_checkpoint_denied phase=control_projection reason=validation_denied elapsed_ms=1000 phase_ms=500",
            "operator_browser_checkpoint_denied phase=unknown reason=rd_session_changed elapsed_ms=1125 phase_ms=500",
        ])
        self.assertNotIn("secret", "\n".join(logs.output))
        self.assertTrue(all(r.exc_info is None for r in logs.records))


if __name__ == "__main__":
    unittest.main()
