"""Diagnostic-only machine browser readiness; never a qualification shortcut."""
from copy import deepcopy
import unittest

from service1 import clientflow_qualification_summary as summary


def fixture():
    rows = {name: {"check": name, "state": "PASS"}
            for name in summary.MACHINE_REQUIRED + summary.FUNCTIONAL_REQUIRED}
    rows[summary.RELEASE_BROWSER_GATE].update(
        source="authenticated_machine_release_surface_and_closed_order_journal")
    rows[summary.COORDINATED_GATE].update(state="NOT_OBSERVED",
        source="authenticated_coordinated_machine_browser_and_rd_journal",
        supporting_evidence={"coordinated_browser_receipt_version": 2,
            "browser_receipt_matches_server": True, "bounded_short_tab_switch_reverified": True,
            "physical_qualification": False, "promotion_authorized": False, "deployment_authorized": False})
    rows[summary.CONTROL_ROOM_GATE].update(state="NOT_OBSERVED",
        source="authenticated_control_room_projection_only",
        supporting_evidence={"projection": dict.fromkeys((
            "system_projection_verified", "network_projection_verified", "diagnostics_projection_verified",
            "configuration_projection_verified", "update_inventory_projection_verified"), True),
            "local_browser": {"local_control_receipt_version": 2, **dict.fromkeys((
                "local_control_read_pair_reverified", "local_control_worker_result_reverified",
                "exact_projection_digests_verified", "media_history_reverified",
                "rendered_domain_pair_receipt_reverified", "same_document_receipt_reverified",
                "coordinated_epoch_reverified", "coordinated_rd_livestream_control_pair_reverified", "coordinated_bounded_tab_switch_reverified"), True),
                "browser_qualification": False, "physical_qualification": False,
                "promotion_authorized": False, "deployment_authorized": False}})
    return rows


def state(rows):
    return summary.unattended_browser_candidate(list(rows.values()))


def aggregate(rows, candidate):
    return {"observed_client_count": 1,
            "checks": {name: {s: int(row["state"].lower()==s) for s in ("pass","fail","not_observed")}
                       for name,row in rows.items()},
            "blockers": sorted(name for name,row in rows.items() if row["state"]!="PASS"),
            "all_required_checks_passed": all(row["state"]=="PASS" for row in rows.values()),
            "promotion_authorized": False, "deployment_authorized": False,
            "unattended_browser_candidate": {name: int(name==candidate)
                                             for name in summary.UNATTENDED_CANDIDATE_STATES}}


class CandidateTests(unittest.TestCase):
    def test_complete_candidate_is_review_ready_but_never_green_gates(self):
        rows=fixture()
        self.assertEqual(state(rows),"review_ready")
        result=aggregate(rows,state(rows))
        self.assertEqual(summary.aggregate_counts(result)["gate_counts"],
                         {"pass":31,"fail":0,"not_observed":2})
        self.assertFalse(result["all_required_checks_passed"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(set(result["blockers"]),{summary.COORDINATED_GATE,summary.CONTROL_ROOM_GATE})

    def test_recovery_progresses_in_order_without_creating_pass(self):
        rows = fixture()
        coordinated = rows[summary.COORDINATED_GATE]["supporting_evidence"]
        local = rows[summary.CONTROL_ROOM_GATE]["supporting_evidence"]["local_browser"]
        coordinated["browser_receipt_matches_server"] = False
        local["same_document_receipt_reverified"] = False
        local["coordinated_rd_livestream_control_pair_reverified"] = False
        for expected, repair in (
            ("coordinated_receipt_pending", (coordinated, "browser_receipt_matches_server")),
            ("control_room_receipt_pending", (local, "same_document_receipt_reverified")),
            ("shared_window_pending", (local, "coordinated_rd_livestream_control_pair_reverified")),
            ("review_ready", None),
        ):
            self.assertEqual(state(rows), expected)
            result = aggregate(rows, expected)
            self.assertEqual(summary.aggregate_counts(result)["gate_counts"],
                             {"pass": 31, "fail": 0, "not_observed": 2})
            self.assertFalse(result["all_required_checks_passed"])
            self.assertFalse(result["deployment_authorized"])
            self.assertFalse(result["promotion_authorized"])
            if repair is not None:
                target, key = repair
                target[key] = True

    def test_legacy_or_unverified_receipts_never_claim_candidate(self):
        for key in ("coordinated_browser_receipt_version","bounded_short_tab_switch_reverified",
                    "browser_receipt_matches_server","promotion_authorized"):
            rows=fixture()
            rows[summary.COORDINATED_GATE]["supporting_evidence"].pop(key)
            self.assertEqual(state(rows),"coordinated_receipt_pending")
        for key in ("local_control_receipt_version","rendered_domain_pair_receipt_reverified",
                    "same_document_receipt_reverified","exact_projection_digests_verified",
                    "media_history_reverified","browser_qualification"):
            rows=fixture()
            rows[summary.CONTROL_ROOM_GATE]["supporting_evidence"]["local_browser"].pop(key)
            self.assertEqual(state(rows),"control_room_receipt_pending")

    def test_same_window_requires_epoch_pair_and_switch(self):
        for key in ("coordinated_epoch_reverified", "coordinated_rd_livestream_control_pair_reverified",
                    "coordinated_bounded_tab_switch_reverified"):
            rows=fixture()
            rows[summary.CONTROL_ROOM_GATE]["supporting_evidence"]["local_browser"][key]=False
            self.assertEqual(state(rows),"shared_window_pending")

    def test_release_machine_proof_is_independent_of_an_ordinary_receipt(self):
        rows=fixture()
        rows[summary.RELEASE_BROWSER_GATE]["source"]="trusted_browser_historical_receipt_recovery_and_authenticated_current_cycles"
        self.assertEqual(state(rows),"machine_release_pending")
        rows=fixture()
        rows[summary.RELEASE_BROWSER_GATE]["state"]="NOT_OBSERVED"
        self.assertEqual(state(rows),"machine_release_pending")

    def test_each_projection_domain_must_pass(self):
        for key in fixture()[summary.CONTROL_ROOM_GATE]["supporting_evidence"]["projection"]:
            rows=fixture()
            rows[summary.CONTROL_ROOM_GATE]["supporting_evidence"]["projection"][key]=False
            self.assertEqual(state(rows),"control_room_receipt_pending")

    def test_required_live_rd_and_frame_evidence_must_pass(self):
        for name in summary.UNATTENDED_PREREQUISITES:
            rows=fixture()
            rows[name]["state"]="NOT_OBSERVED"
            self.assertEqual(state(rows),"prerequisites_pending")
            rows[name]["state"]="FAIL"
            self.assertEqual(state(rows),"failed")

    def test_ordinary_or_mixed_path_not_an_unattended_candidate(self):
        rows=fixture()
        rows[summary.COORDINATED_GATE]["state"]="PASS"
        self.assertEqual(state(rows),"prerequisites_pending")
        rows[summary.CONTROL_ROOM_GATE]["state"]="PASS"
        self.assertEqual(state(rows),"ordinary_path_observed")
        self.assertEqual(summary.aggregate_counts(aggregate(rows,state(rows)))["gate_counts"]["pass"],33)

    def test_review_preserves_all_three_unobserved_gates_including_calendar(self):
        rows = fixture()
        rows[summary.CALENDAR_GATE]["state"] = "NOT_OBSERVED"
        before = deepcopy(rows)
        self.assertEqual(state(rows), "review_ready")
        result = summary.aggregate_counts(aggregate(rows, state(rows)))
        self.assertEqual(result["gate_counts"], {"pass": 30, "fail": 0, "not_observed": 3})
        self.assertEqual(before, rows)
        values = list(rows.values())
        for broken in (values[:-1], values + [values[0]], values[:-1] + [values[0]]):
            with self.assertRaises(ValueError):
                summary.unattended_browser_candidate(broken)

    def test_bad_coverage_cannot_claim_review_ready(self):
        for name in (*summary.UNATTENDED_PREREQUISITES,summary.RELEASE_BROWSER_GATE,
                     summary.COORDINATED_GATE,summary.CONTROL_ROOM_GATE):
            rows=fixture()
            rows[name]["state"]="PASS" if name in (summary.COORDINATED_GATE,summary.CONTROL_ROOM_GATE) else "NOT_OBSERVED"
            with self.assertRaises(ValueError):
                summary.aggregate_counts(aggregate(rows,"review_ready"))
        result=aggregate(fixture(),"review_ready")
        for change in ({"review_ready":True},{"unknown":1},{"review_ready":0},{"failed":1}):
            broken=deepcopy(result)
            broken["unattended_browser_candidate"].update(change)
            with self.assertRaises(ValueError):
                summary.aggregate_counts(broken)

    def test_verified_machine_pair_requires_both_sources_and_independent_read_coverage(self):
        rows = fixture()
        rows[summary.CALENDAR_GATE]["state"] = "NOT_OBSERVED"
        for name, source in summary.MACHINE_PAIR_SOURCES.items():
            row = rows[name]
            row.update(state="PASS", source=source, evidence=row.pop("supporting_evidence"))
        with self.assertRaises(ValueError):
            state(rows)
        rows[summary.CONTROL_ROOM_GATE]["evidence"]["local_browser"]["rendered_before_viewer_expiry"] = True
        assert state(rows) == "machine_pair_verified"
        report = aggregate(rows, state(rows))
        with self.assertRaises(ValueError):
            summary.aggregate_counts(report)
        report["isolated_browser_read_receipts"] = {"verified":1, "not_observed":0, "unavailable":0}
        assert summary.aggregate_counts(report)["gate_counts"] == {"pass":32, "fail":0, "not_observed":1}
        for name in (*summary.PAIR_INSTALLATION_CHECKS, *summary.UNATTENDED_PREREQUISITES,
                     summary.RELEASE_BROWSER_GATE, *summary.MACHINE_PAIR_SOURCES):
            broken = deepcopy(rows)
            broken[name]["state"] = "NOT_OBSERVED"
            with self.assertRaises(ValueError):
                state(broken)
            partial = aggregate(broken, "machine_pair_verified")
            partial["isolated_browser_read_receipts"] = report["isolated_browser_read_receipts"]
            with self.assertRaises(ValueError):
                summary.aggregate_counts(partial)
        rows[summary.CONTROL_ROOM_GATE]["source"] = "trusted_live_control_room_rendering_and_current_runtime"
        with self.assertRaises(ValueError):
            state(rows)
