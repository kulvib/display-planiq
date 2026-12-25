#!/usr/bin/env python3
"""Operator review and explicit closed standard promotion.

Use only the deployed reviewed source on Render's local PostgreSQL host.
Default review modes never write. Explicit apply only rebinds closed control and audit.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402
from service1.clientflow_managed_rollout import (  # noqa: E402
    review_activation, review_promotion, apply_closed_promotion, require,
)
from scripts.reconcile_clientflow_1251_store import STORE  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--activation", action="store_true")
    modes.add_argument("--promotion", action="store_true")
    modes.add_argument("--machine-promotion", action="store_true",
                       help="Independently reverify the machine decision and preview a closed catalog")
    modes.add_argument("--formal-review", action="store_true",
                       help="Reverify I667 and evaluate approved archives and live direct upgrades")
    modes.add_argument("--prepare-closed-change", action="store_true",
                       help="Reverify an exact formal review and print a non-authorizing change")
    modes.add_argument("--record-closed-review", action="store_true",
                       help="Record an explicit operator review of the proposed Git change only")
    modes.add_argument("--authorize-closed-promotion", action="store_true",
                       help="Authorize only the previously recorded proposal for a separate Git change")
    parser.add_argument("--expected-proposal-sha256")
    parser.add_argument("--confirm-closed-promotion", action="store_true")
    parser.add_argument("--expected-review-sha256")
    modes.add_argument("--apply-promotion", action="store_true")
    parser.add_argument("--confirm-dependency-review", action="store_true")
    parser.add_argument("--expected-acceptance-id")
    parser.add_argument("--expected-revision", type=int)
    args = parser.parse_args()
    exact_review = args.prepare_closed_change or args.record_closed_review or args.authorize_closed_promotion
    require(args.authorize_closed_promotion == args.confirm_closed_promotion
            == (args.expected_proposal_sha256 is not None), "SEPARATE_CLOSED_AUTHORIZATION_REQUIRED")
    require(exact_review == (args.expected_review_sha256 is not None)
            and (not exact_review or args.expected_revision is not None),
            "EXACT_REVIEW_AND_REVISION_REQUIRED")
    require((args.apply_promotion or args.record_closed_review) == args.confirm_dependency_review
            and args.apply_promotion == (args.expected_acceptance_id is not None)
            and (args.apply_promotion or exact_review) == (args.expected_revision is not None),
            "EXPLICIT_PROMOTION_ATTESTATION_REQUIRED")
    require(ROOT == Path("/opt/display") and os.environ.get("CLIENTFLOW_RELEASE_ARTIFACT_DIR") == str(STORE),
            "WRONG_RENDER_SOURCE_OR_STORE")
    from service1.db import engine
    require(engine.dialect.name == "postgresql" and engine.url.database == "display"
            and engine.url.query.get("host") == "/run/display-postgres"
            and engine.url.host is None, "WRONG_LOCAL_DATABASE")
    if args.authorize_closed_promotion:
        from scripts.clientflow_machine_acceptance import run
        result = run(write=False, formal=True, operator=(args.expected_review_sha256, args.expected_revision,
                                                        args.expected_proposal_sha256))
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
        print("CLOSED_ONLY=AUTHORIZED GIT_CHANGE_REQUIRED=YES CONTROL_CHANGED=NO DISTRIBUTION=NO", flush=True)
        return 0
    if args.record_closed_review:
        from scripts.clientflow_machine_acceptance import run
        result = run(write=False, formal=True, operator=(args.expected_review_sha256, args.expected_revision))
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
        print("CLOSED_REVIEW=RECORDED CONTROL_CHANGED=NO PROMOTION_AUTHORIZED=NO", flush=True)
        return 0
    if args.formal_review or args.prepare_closed_change:
        from scripts.clientflow_machine_acceptance import run
        from scripts.clientflow_formal_review import prepare_closed_change
        result = run(write=False, formal=True)
        if args.prepare_closed_change:
            result = prepare_closed_change(result, expected_review=args.expected_review_sha256,
                                           expected_revision=args.expected_revision)
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
        if args.formal_review and not result["closed_review_ready"]:
            print("FORMAL_REVIEW=BLOCKED PROMOTION_AUTHORIZED=NO", flush=True)
            return 3
        print("FORMAL_REVIEW=VERIFIED_ONLY PROMOTION_AUTHORIZED=NO", flush=True)
        return 0
    if args.machine_promotion:
        from scripts.clientflow_machine_acceptance import run
        result = run(write=False)
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
        print("MACHINE_PROMOTION_REVIEW=VERIFIED_ONLY DEPLOYMENT_AUTHORIZED=NO", flush=True)
        return 0
    with Session(engine) as session, session.begin():
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ WRITE" if args.apply_promotion
                             else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL lock_timeout = '10s'"))
        session.execute(text("SET LOCAL statement_timeout = '30s'"))
        if args.apply_promotion:
            result = apply_closed_promotion(session, now=datetime.now(timezone.utc),
                expected_acceptance_id=args.expected_acceptance_id, expected_revision=args.expected_revision)
        else:
            result = review_activation(session) if args.activation else review_promotion(
                session, now=datetime.now(timezone.utc))
    print(json.dumps(result, sort_keys=True), flush=True)
    print(("MANAGED_PROMOTION=PASS; CLOSED_CONTROL_ONLY" if args.apply_promotion
           else "MANAGED_REVIEW=PASS; NO_MUTATION") + "; DEPLOYMENT_AUTHORIZED=NO", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Never disclose paths, connection configuration or SQL diagnostics.
        print("MANAGED_REVIEW_STOP=" + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit(2)
