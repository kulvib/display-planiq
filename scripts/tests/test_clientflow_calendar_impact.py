"""Calendar impact uses real Git objects; no synthetic calendar PASS or authority."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import os
import subprocess
from datetime import datetime, timezone

from scripts import clientflow_calendar_impact as impact
from service1 import clientflow_qualification_summary as summary


class TestCalendarImpact(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.write("client/VERSION", "1.4.20\n")
        self.input = {"schema_version": 1, "release_sequence": 1270,
                      "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
                      "runtime_python": "3.13.14"}
        self.write("client/release/release-input.json", json.dumps(self.input))
        self.write("backend/service1/calendar_control.py", "baseline\n")
        self.write("docs/runbook.md", "old\n")
        self.baseline = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL).decode().strip()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def classify(self, source, runtime=None, release="clientflow-1.4.20-seq-1270"):
        return impact.classify(self.root, source, runtime or source, release,
                               baseline_source=self.baseline, baseline_runtime=self.baseline)

    def test_docs_tests_and_tooling_changes_only(self):
        self.write("docs/runbook.md", "new\n")
        self.write("scripts/tests/test_qualification.py", "test\n")
        self.write("scripts/clientflow_qualification_control_room.py", "tool\n")
        self.assertEqual(self.classify(self.commit())["state"], "unchanged")

    def test_independent_runtime_change_blocks(self):
        self.write("backend/service1/calendar_control.py", "changed\n")
        runtime = self.commit()
        result = self.classify(self.baseline, runtime)
        self.assertEqual(result["state"], "retest_required")
        self.assertEqual(result["source_risk"], 0)
        self.assertEqual(result["runtime_risk"], 1)

    def test_unknown_shared_dependency_and_deletion_block(self):
        (self.root / "backend/service1/calendar_control.py").unlink()
        self.write("requirements-ci.lock.txt", "unknown\n")
        self.assertEqual(self.classify(self.commit())["source_risk"], 2)

    def test_symlink_or_executable_is_not_safe_doc(self):
        (self.root / "docs/runbook.md").unlink()
        (self.root / "docs/runbook.md").symlink_to("../client/VERSION")
        self.assertEqual(self.classify(self.commit())["state"], "retest_required")

    def test_version_bump_only_is_unaffected_platform_change_not(self):
        self.write("client/VERSION", "1.4.21\n")
        self.input["release_sequence"] = 1271
        self.write("client/release/release-input.json", json.dumps(self.input))
        self.assertEqual(self.classify(self.commit(), release="clientflow-1.4.21-seq-1271")["state"], "unchanged")
        self.input["runtime_python"] = "3.13.15"
        self.write("client/release/release-input.json", json.dumps(self.input))
        self.assertEqual(self.classify(self.commit(), release="clientflow-1.4.21-seq-1271")["state"], "retest_required")

    def test_partial_or_mismatched_metadata_unavailable(self):
        self.write("client/VERSION", "1.4.21\n")
        commit = self.commit()
        self.assertEqual(self.classify(commit)["state"], "unavailable")
        self.assertEqual(self.classify(commit, release="clientflow-1.4.21-seq-1270")["state"], "retest_required")

    def test_missing_commit_cannot_defer(self):
        self.assertEqual(self.classify("0"*40)["state"], "unavailable")

    def test_same_job_artifact_keeps_original_and_skips_fetch_when_pass(self):
        head = self.baseline
        value = report(calendar="pass")
        value.update(mode="read_only_oidc_qualification_evidence", runtime_commit=head,
                     source_commit=head, release_id=impact.BASELINE_RELEASE,
                     observed_at=datetime.now(timezone.utc).isoformat(),
                     operator_browser_readiness={"manual_key": "configured", "historical_orders": {
                         "complete_same_active_actor": 0, "partial_verified_in_scope": 0,
                         "no_verified_receipt_in_scope": 1, "bounded_incomplete": 0, "unavailable": 0}})
        value["qualification_counts"] = summary.aggregate_counts(value)
        evidence = self.root / "clientflow-live-qualification-evidence.json"
        evidence.write_text(json.dumps(value))
        original = evidence.read_bytes()
        with patch.object(impact, "ROOT", self.root), patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "kulvib/display-planiq", "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": head, "RUNNER_TEMP": str(self.root),
        }), patch.object(impact, "ensure_commits", side_effect=AssertionError("unexpected network fetch")):
            self.assertEqual(impact.main(), 0)
        self.assertEqual(evidence.read_bytes(), original)
        result = json.loads((self.root / "clientflow-calendar-impact-review.json").read_text())
        self.assertTrue(result["full_observation_pass"])
        self.assertTrue(result["qualification_review_complete"])
        self.assertFalse(result["calendar_deferred"])
        self.assertFalse(result["promotion_authorized"])


def report(calendar="not_observed", ordinary="pass"):
    names = summary.MACHINE_REQUIRED + summary.FUNCTIONAL_REQUIRED
    states = {name: "pass" for name in names}
    states[summary.CALENDAR_GATE] = calendar
    states["remote_desktop_connect_and_login"] = ordinary
    blockers = sorted(name for name, state in states.items() if state != "pass")
    return {"observed_client_count": 1, "checks": {
        name: {key: int(key == state) for key in ("pass", "fail", "not_observed")}
        for name, state in states.items()}, "blockers": blockers,
        "all_required_checks_passed": not blockers, "promotion_authorized": False,
        "deployment_authorized": False, "release_id": "clientflow-1.4.21-seq-1271",
        "observed_at": "2026-12-22T09:00:00+00:00",
        "source_commit": "a"*40, "runtime_commit": "b"*40}


def impact_result(state):
    if state in ("unchanged", "retest_required"):
        return {"state": state, "source_changes": 1, "source_risk": int(state == "retest_required"),
                "runtime_changes": 0, "runtime_risk": 0}
    return {"state": state}


class TestCalendarReview(TestCase):
    def test_only_verified_unchanged_pending_calendar_deferred(self):
        for state in ("retest_required", "unavailable", "not_needed"):
            result = impact.assess(report(), impact_result(state))
            self.assertFalse(result["qualification_review_complete"])
            self.assertFalse(result["calendar_deferred"])
        result = impact.assess(report(), impact_result("unchanged"))
        self.assertTrue(result["qualification_review_complete"])
        self.assertTrue(result["calendar_deferred"])
        self.assertEqual(result["calendar"]["state"], "not_observed")
        self.assertFalse(result["full_observation_pass"])
        self.assertFalse(result["promotion_authorized"])
        self.assertFalse(result["deployment_authorized"])

    def test_actual_fail_and_missing_ordinary_proof_not_excused(self):
        for value in (report(calendar="fail"), report(ordinary="not_observed")):
            result = impact.assess(value, impact_result("unchanged"))
            self.assertFalse(result["qualification_review_complete"])
            self.assertFalse(result["calendar_deferred"])

    def test_actual_calendar_pass_completes_review_without_exemption(self):
        result = impact.assess(report(calendar="pass"), {"state": "not_needed"})
        self.assertTrue(result["qualification_review_complete"])
        self.assertTrue(result["full_observation_pass"])
        self.assertFalse(result["calendar_deferred"])
        self.assertFalse(result["promotion_authorized"])

    def test_incomplete_or_inconsistent_impact_cannot_defer(self):
        for result in ({"state": "unchanged"}, {**impact_result("unchanged"), "source_risk": 1},
                       {**impact_result("unchanged"), "source_changes": True}):
            with self.assertRaises(impact.ImpactUnavailable):
                impact.assess(report(), result)
