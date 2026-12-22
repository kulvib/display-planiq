"""Non-authorizing track separation and coalesced observation notifications."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from service1 import clientflow_qualification_summary as summary
from service1 import clientflow_qualification_evidence_snapshot as snapshot


def report(count=1, calendar="pass", ordinary="pass"):
    names = summary.MACHINE_REQUIRED + summary.FUNCTIONAL_REQUIRED
    states = {name: "pass" for name in names}
    states[summary.CALENDAR_GATE] = calendar
    states["remote_desktop_connect_and_login"] = ordinary
    checks = {name: {s: count if s == state else 0 for s in ("pass", "fail", "not_observed")}
              for name, state in states.items()}
    blockers = sorted(name for name, state in states.items() if count and state != "pass")
    return {"observed_client_count": count, "checks": checks, "blockers": blockers,
            "all_required_checks_passed": bool(count) and not blockers,
            "promotion_authorized": False, "deployment_authorized": False}


class TestQualificationTracks(TestCase):
    def test_all_33(self):
        value = summary.qualification_tracks(report())
        self.assertEqual(value["ordinary"]["gate_counts"], {"pass": 32, "fail": 0, "not_observed": 0})
        self.assertTrue(value["ordinary"]["all_observed_pass"])
        self.assertEqual(value["calendar"]["state"], "pass")
        self.assertTrue(value["full_observation_pass"])
        self.assertFalse(value["promotion_authorized"])
        self.assertFalse(value["deployment_authorized"])

    def test_calendar_pending_and_failed_remain_visible(self):
        for state in ("not_observed", "fail"):
            value = report(calendar=state)
            original = deepcopy(value)
            tracks = summary.qualification_tracks(value)
            self.assertEqual(value, original)
            self.assertTrue(tracks["ordinary"]["all_observed_pass"])
            self.assertEqual(tracks["calendar"]["state"], state)
            self.assertFalse(tracks["full_observation_pass"])
            self.assertFalse(tracks["promotion_authorized"])
            self.assertFalse(tracks["deployment_authorized"])
            self.assertEqual(value["blockers"], [summary.CALENDAR_GATE])

    def test_ordinary_failure_not_excused_by_calendar(self):
        for state in ("not_observed", "fail"):
            value = summary.qualification_tracks(report(calendar="not_observed", ordinary=state))
            self.assertEqual(value["ordinary"]["gate_counts"][state], 1)
            self.assertFalse(value["ordinary"]["all_observed_pass"])
            self.assertEqual(value["ordinary"]["blockers"], ["remote_desktop_connect_and_login"])

    def test_empty_fleet_never_passes(self):
        tracks = summary.qualification_tracks(report(count=0))
        self.assertEqual(tracks["ordinary"]["gate_counts"]["not_observed"], 32)
        self.assertFalse(tracks["ordinary"]["all_observed_pass"])
        self.assertEqual(tracks["calendar"]["state"], "not_observed")
        self.assertFalse(tracks["full_observation_pass"])

    def test_mixed_fleet_calendar(self):
        value = report(count=2, calendar="not_observed")
        value["checks"][summary.CALENDAR_GATE] = {"pass": 1, "fail": 0, "not_observed": 1}
        self.assertEqual(summary.qualification_tracks(value)["calendar"]["state"], "not_observed")
        value["checks"][summary.CALENDAR_GATE] = {"pass": 1, "fail": 1, "not_observed": 0}
        self.assertEqual(summary.qualification_tracks(value)["calendar"]["state"], "fail")

    def test_invalid_report_is_denied_before_split(self):
        for changes in ({"promotion_authorized": True}, {"deployment_authorized": True},
                        {"blockers": []}, {"all_required_checks_passed": True}):
            with self.assertRaises(ValueError):
                summary.qualification_tracks({**report(calendar="not_observed"), **changes})

    def test_recovery_scope_preserved(self):
        value = report(count=2)
        value["checks"]["authenticated_recovery"] = {"pass": 1, "fail": 1, "not_observed": 0}
        value["release_recovery"] = {"verified": 1, "absent": 1, "unavailable": 0, "not_observed": 0}
        self.assertTrue(summary.qualification_tracks(value)["ordinary"]["all_observed_pass"])


class TestObservationRequests(TestCase):
    def setUp(self):
        snapshot.take_refresh_request()

    def tearDown(self):
        snapshot.take_refresh_request()

    def test_concurrent_requests_coalesce(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: snapshot.request_refresh(), range(100)))
        self.assertTrue(snapshot.take_refresh_request())
        self.assertFalse(snapshot.take_refresh_request())

    def test_request_after_consume_survives_observer_clear(self):
        snapshot.request_refresh()
        self.assertTrue(snapshot.take_refresh_request())
        snapshot.request_refresh()
        # Clear only evidence, never lose notifications received after consume.
        with patch.object(snapshot, '_snapshot', None):
            snapshot.clear()
        self.assertTrue(snapshot.take_refresh_request())
        self.assertFalse(snapshot.take_refresh_request())
