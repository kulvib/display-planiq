"""Real lock contention on disposable GitHub CI PostgreSQL only."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from scripts.clientflow_rotation_lock_review import lock_authority


def test_rotation_locks_fence_insert_update_and_delete_until_rollback():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Disposable GitHub CI PostgreSQL only")
    raw = os.environ.get("DATABASE_URL", "")
    url = make_url(raw)
    assert (url.get_backend_name() == "postgresql" and url.host in ("127.0.0.1", "localhost")
            and url.port == 5432 and url.database == "planiq_ci"
            and os.environ.get("ENVIRONMENT") == "development")
    engine = create_engine(raw)
    schema = "rotation_ci_" + uuid4().hex[:16]
    table = f'"{schema}".clientflow_deployment'
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f"CREATE TABLE {table} (id integer primary key)"))
            conn.execute(text(f"INSERT INTO {table} VALUES (1)"))
        with engine.connect() as holder:
            transaction = holder.begin()
            try:
                lock_authority(holder, schema=schema, tables=("clientflow_deployment",))
                for sql in (f"INSERT INTO {table} VALUES (2)",
                            f"UPDATE {table} SET id=2 WHERE id=1",
                            f"DELETE FROM {table} WHERE id=1"):
                    with engine.connect() as contender:
                        with pytest.raises(DBAPIError) as err:
                            with contender.begin():
                                contender.execute(text("SET LOCAL lock_timeout = '100ms'"))
                                contender.execute(text(sql))
                        assert getattr(err.value.orig, "sqlstate",
                            getattr(err.value.orig, "pgcode", None)) == "55P03"
                with engine.connect() as contender:
                    with pytest.raises(DBAPIError):
                        with contender.begin():
                            lock_authority(contender, schema=schema, tables=("clientflow_deployment",))
                assert holder.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
            finally:
                transaction.rollback()
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO {table} VALUES (2)"))
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 2
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_dependency_review_uses_actual_1254_record_and_rejects_unclassified_or_archived_clients():
    from copy import deepcopy
    from scripts import verify_clientflow_managed_archive as audit
    from scripts.clientflow_rotation_lock_review import validate_locked_dependencies
    from service1.clientflow_managed_release_registry import closed_managed_catalog, release_record
    from service1.clientflow_successor_planning import propose_successor
    from service1.clientflow_rotation_planning import plan_rotation, review_generalized_rotation, fingerprint

    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    current = pre_rotation_registry()
    candidate = audit.pinned_json(audit.ROOT, audit.SUCCESSOR_FILE, audit.SUCCESSOR_SHA256)
    stable = audit.STABLE
    stable_snapshot = release_record(current, stable)["snapshot"]
    control = dict(stable_release_id=stable, stable_bundle_sha256=stable_snapshot["bundle_sha256"],
        revision=4, cutover_enabled=False, fleet_open=False, fresh_install_open=False)
    security = dict(minimum_safe_release_sequence=1239, revoked_release_ids=[])
    # Synthetic observations of the real registered snapshots: independent
    # downloads themselves are covered by the separate archive audit workflow.
    archive = {r["snapshot"]["target_release_id"]: r["snapshot"]
               for r in current["releases"] + [candidate]}
    proposed = propose_successor(current, catalog=closed_managed_catalog(current, stable),
        control=control, candidate=candidate, certified_sources=[stable], security_policy=security,
        verified_archive=archive, archive_pending_qualification=audit.QUALIFICATION)["registry"]
    observations = dict(stable_release_id=stable, control_revision=4,
        installed={3: stable}, verified_render={rid: archive[rid] for rid in current["retained_release_ids"]},
        verified_archive=archive, verified_staged={audit.INCOMING: archive[audit.INCOMING]},
        required_artifacts=[stable], security_policy=security,
        database_blockers=[], unclassified_archive_tags=[])
    plan = plan_rotation(current, proposed, **observations)
    db = dict(database_snapshot_complete=True, blockers=[], stable_release_id=stable,
        control_revision=4, clients={3: dict(release_id=stable, evidence="durable_installation")},
        required_artifacts=[stable])
    assert not validate_locked_dependencies(current, proposed, plan, db, archive,
        security, {3: stable})["blockers"]
    for changed, external in [
        ({**db, "blockers": ["active deployment"]}, {3: stable}),
        ({**db, "control_revision": 5}, {3: stable}),
        ({**db, "clients": {3: dict(release_id=None, evidence="unresolved")}}, {3: None}),
        ({**db, "clients": {3: dict(release_id=audit.QUALIFICATION, evidence="durable_installation")}},
         {3: audit.QUALIFICATION}),
        (deepcopy(db), {3: stable, 4: stable}),
        ({**db, "required_artifacts": [plan["outgoing"]]}, {3: stable}),
    ]:
        with pytest.raises(RuntimeError):
            validate_locked_dependencies(current, proposed, plan, changed, archive, security, external)
    incomplete = {rid: snap for rid, snap in archive.items() if rid != audit.QUALIFICATION}
    with pytest.raises(RuntimeError, match="archive evidence"):
        validate_locked_dependencies(current, proposed, plan, db, incomplete, security, {3: stable})


    # The historical pinned plan still has its original contract. Future
    # rotations need independently observed, exact per-client high-water.
    high_water = {3: stable_snapshot["target_release_sequence"]}
    generalized = review_generalized_rotation(current, proposed,
        inventory_complete=True, installed_high_water=high_water, **observations)
    assert generalized["mode"] == "review_only_generalized_rotation"
    assert not validate_locked_dependencies(current, proposed, generalized, db, archive,
        security, {3: stable}, external_high_water=high_water)["blockers"]
    for bad in (None, {}, {3: None}, {3: True}, {3: high_water[3]+1}, {3: high_water[3], 4: high_water[3]}):
        with pytest.raises(RuntimeError, match="high-water"):
            validate_locked_dependencies(current, proposed, generalized, db, archive,
                security, {3: stable}, external_high_water=bad)
    for altered in ({**generalized, "inventory_complete":False},
                    {**generalized, "installation_inventory_sha256":"a"*64},
                    {**generalized, "mode":"review_only_rotation"}):
        with pytest.raises(RuntimeError):
            validate_locked_dependencies(current, proposed, altered, db, archive,
                security, {3:stable}, external_high_water=high_water)
    # Even matching a changed digest cannot manufacture a compatible route:
    # recompute the actual forward path with the observed floor under lock.
    too_high={3: archive[audit.INCOMING]["target_release_sequence"]}
    altered={**generalized,"high_water_inventory_sha256":fingerprint(too_high)}
    with pytest.raises(RuntimeError, match="Locked client dependencies"):
        validate_locked_dependencies(current, proposed, altered, db, archive,
            security, {3:stable}, external_high_water=too_high)
