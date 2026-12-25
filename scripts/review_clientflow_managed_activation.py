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
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--activation", action="store_true")
    modes.add_argument("--promotion", action="store_true")
    modes.add_argument("--machine-promotion", action="store_true",
                       help="Independently reverify the machine decision and preview a closed catalog")
    modes.add_argument("--apply-promotion", action="store_true")
    parser.add_argument("--confirm-dependency-review", action="store_true")
    parser.add_argument("--expected-acceptance-id")
    parser.add_argument("--expected-revision", type=int)
    args = parser.parse_args()
    require(args.apply_promotion == args.confirm_dependency_review
            and args.apply_promotion == bool(args.expected_acceptance_id)
            and args.apply_promotion == (args.expected_revision is not None),
            "EXPLICIT_PROMOTION_ATTESTATION_REQUIRED")
    require(ROOT == Path("/opt/display") and os.environ.get("CLIENTFLOW_RELEASE_ARTIFACT_DIR") == str(STORE),
            "WRONG_RENDER_SOURCE_OR_STORE")
    from service1.db import engine
    require(engine.dialect.name == "postgresql" and engine.url.database == "display"
            and engine.url.query.get("host") == "/run/display-postgres"
            and engine.url.host is None, "WRONG_LOCAL_DATABASE")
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
