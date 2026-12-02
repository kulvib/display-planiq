#!/usr/bin/env python3
"""Read-only source planning for the next general ClientFlow release.

This command cannot build, approve, deploy, rotate storage or open any gate.
The separate live promotion review still has to verify physical acceptance,
PostgreSQL control, installed clients and actual artifact availability.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT),str(ROOT / "backend")]

from clientflow_61b2g_release_source_gate import inspect
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_release_security_policy import read_release_security_policy
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_rollback_reentry import review_next_general_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollback-target",action="append",default=None,
                        help="Registered release ID for compatibility review; repeat as needed")
    args = parser.parse_args()
    source = inspect(ROOT)
    if not source["source_verified"]:
        print(json.dumps({"mode":"read_only_general_successor_plan","source_verified":False,
            "source_blockers":["source_integrity_unverified"],"build_authorized":False,
            "release_approved":False,"deployment_authorized":False,"rollback_authorized":False,
            "deletion_authorized":False},indent=2,sort_keys=True))
        return 2
    registry = load_registry()
    catalog = json.loads((ROOT / "backend/service1/clientflow_release_catalog.json").read_bytes())
    plan = review_next_general_release(registry,catalog,
        security_policy=read_release_security_policy(),
        archive_rows=load_reference(registry)["verified"],
        requested_rollback_targets=args.rollback_target)
    plan["source_verified"] = True
    plan["current_source_identity"] = {"version":source["version"],"release_sequence":source["release_sequence"]}
    plan["existing_candidate_gate_result"] = source["result"]
    plan["live_database_control_verified"] = False
    plan["live_artifact_store_verified"] = False
    print(json.dumps(plan,indent=2,sort_keys=True))
    return 0 if plan["source_base_closed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
