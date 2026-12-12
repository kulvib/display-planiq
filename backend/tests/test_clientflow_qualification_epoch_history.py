"""Execute the existing producer queries across actual stored boot epochs.

No mocked PASS or reset of historical journals. SQLite exercises the real
ORM lookups and PostgreSQL compilation checks the JSONB query shape.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlmodel import Session, create_engine, select

from service1 import clientflow_file_qualification as files
from service1 import clientflow_native_rdp_qualification as rd
from service1 import clientflow_visual_shout_qualification as visual
from service1 import clientflow_livestream_browser_qualification as ls
from service1 import clientflow_qualification_epoch_history as history
from service1.remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent
from service1.livestream_v2_models import LivestreamV2Command

NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
BOUND = {"client_id": 3, "deployment_id": "installation", "boot_id": "new-boot",
         "runtime_commit": "a" * 40, "credential_id": "credential", "token_version": 1,
         "installation_completed_at": (NOW - timedelta(days=40)).isoformat()}


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    # FK metadata is loaded by the actual producers. No physical rows or
    # credentials are needed to exercise these internal journal queries.
    for model in (RemoteDesktopSession, RemoteDesktopSessionEvent, LivestreamV2Command):
        model.__table__.create(engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def rd_row(session, binding, stamp, reason, start_kind, *, missing=False, actor=None):
    row = RemoteDesktopSession(id=str(uuid4()), client_id=3, user_agent=reason,
        created_at=stamp, expires_at=stamp+timedelta(seconds=360), status="failed")
    session.add(row)
    if not missing:
        session.add(RemoteDesktopSessionEvent(id=str(uuid4()), remote_desktop_session_id=row.id,
            event_type=start_kind, actor_user_id=actor, created_at=stamp, details={"binding":binding}))
    return row.id


def ls_row(session, binding, stamp):
    row = LivestreamV2Command(id=str(uuid4()), client_id=3, command_type=ls.COMMAND,
        created_at=stamp, updated_at=stamp, available_at=stamp, state=ls.FAILED,
        payload={"binding":binding})
    session.add(row)
    return row.id


CASES = (
    (rd.FUNCTIONAL_REASON, rd.FUNCTIONAL_START, rd._functional_attempts),
    (files.REASON, files.START, lambda s,b:list(files.attempts(s,b))),
    (visual.REASON, visual.START, lambda s,b:list(visual.attempts(s,b))),
    (visual.LS_REASON, visual.START, lambda s,b:list(visual.attempts(s,b,reason=visual.LS_REASON))),
)


@pytest.mark.parametrize(("reason","start_kind","attempts"), CASES)
def test_old_calendar_boots_cannot_exhaust_current_graphical_or_file_epoch(database, reason, start_kind, attempts):
    for i in range(35):
        rd_row(database, {**BOUND,"boot_id":"old-"+str(i)}, NOW.replace(tzinfo=None)-timedelta(days=36-i),
               reason,start_kind)
    # Old server deployment on the current boot is not current-runtime proof.
    rd_row(database, {**BOUND,"runtime_commit":"b"*40}, NOW.replace(tzinfo=None)-timedelta(hours=2),
           reason,start_kind)
    current = rd_row(database, BOUND, NOW.replace(tzinfo=None)-timedelta(minutes=30),reason,start_kind)
    database.commit()
    assert [row.id for row,_ in attempts(database,BOUND)] == [current]
    assert len(database.exec(select(RemoteDesktopSession)).all()) == 37
    # Same boot/runtime but changed credential/geometry still cannot substitute
    # for the complete current binding.
    rd_row(database, {**BOUND,"token_version":2}, NOW.replace(tzinfo=None)-timedelta(minutes=10),reason,start_kind)
    database.commit()
    assert [row.id for row,_ in attempts(database,BOUND)] == [current]


@pytest.mark.parametrize(("reason","start_kind","attempts"), CASES)
@pytest.mark.parametrize("damage", ["missing","duplicate","actor","incomplete"])
def test_current_ambiguous_start_never_disappears_from_bounded_inventory(database,reason,start_kind,attempts,damage):
    stamp = NOW.replace(tzinfo=None)-timedelta(minutes=10)
    binding = {k:v for k,v in BOUND.items() if k != "boot_id"} if damage=="incomplete" else BOUND
    sid = rd_row(database,binding,stamp,reason,start_kind,missing=damage=="missing",
                 actor=7 if damage=="actor" else None)
    if damage=="duplicate":
        database.add(RemoteDesktopSessionEvent(id=str(uuid4()),remote_desktop_session_id=sid,
            event_type=start_kind,created_at=stamp,details={"binding":{**BOUND,"boot_id":"old"}}))
    database.commit()
    with pytest.raises(ValueError):
        attempts(database,BOUND)


def test_livestream_current_epoch_remains_bounded_without_deleting_old_attempts(database):
    for i in range(35):
        ls_row(database,{**BOUND,"boot_id":"old-"+str(i)},NOW.replace(tzinfo=None)-timedelta(days=36-i))
    for i in range(ls.MAX_ATTEMPTS):
        ls_row(database,BOUND,NOW.replace(tzinfo=None)-timedelta(minutes=30-10*i))
    database.commit()
    assert len(ls._jobs(database,BOUND))==ls.MAX_ATTEMPTS
    assert len(database.exec(select(LivestreamV2Command)).all())==35+ls.MAX_ATTEMPTS
    ls_row(database,BOUND,NOW.replace(tzinfo=None))
    database.commit()
    with pytest.raises(ValueError):
        ls._jobs(database,BOUND)


def test_incomplete_livestream_binding_is_not_a_free_retry(database):
    ls_row(database,{k:v for k,v in BOUND.items() if k!="runtime_commit"},NOW.replace(tzinfo=None))
    database.commit()
    with pytest.raises(ValueError):
        ls._jobs(database,BOUND)


def test_current_rd_epoch_still_enforces_journal_and_attempt_limits(database):
    for i in range(rd.MAX_ATTEMPTS+1):
        rd_row(database,BOUND,NOW.replace(tzinfo=None)-timedelta(minutes=10*i),
               rd.FUNCTIONAL_REASON,rd.FUNCTIONAL_START)
    database.commit()
    with pytest.raises(ValueError):
        rd._functional_attempts(database,BOUND)


def test_postgresql_lookup_filters_before_bounded_limit():
    stmt=history.rd_rows_query(BOUND,reason=rd.FUNCTIONAL_REASON,start_kind=rd.FUNCTIONAL_START)
    sql=str(stmt.compile(dialect=postgresql.dialect(),compile_kwargs={"literal_binds":True}))
    assert "LEFT OUTER JOIN" in sql and "LIMIT 33" in sql
    assert all(key in sql for key in ("boot_id","runtime_commit","deployment_id"))
    assert sql.index("boot_id") < sql.index("LIMIT 33")


@pytest.mark.parametrize(("status","offset","attempt_count","expected"), [
    ("authorized",60,1,"rd_attempt_active"),
    ("failed",60,1,"rd_attempt_cooldown"),
    ("failed",-rd.COOLDOWN_SECONDS-1,1,"rd_retry_eligible"),
    ("failed",-rd.COOLDOWN_SECONDS-1,rd.MAX_ATTEMPTS,"rd_attempts_exhausted"),
])
def test_actual_attempt_history_reports_precise_pending_reason_without_proof(
        database, monkeypatch, status, offset, attempt_count, expected):
    end = NOW.replace(tzinfo=None)+timedelta(seconds=offset)
    for i in range(attempt_count):
        sid = rd_row(database,BOUND,end-timedelta(seconds=360+i*1000),rd.FUNCTIONAL_REASON,rd.FUNCTIONAL_START)
        row = database.get(RemoteDesktopSession,sid)
        row.status = status if i==0 else "failed"
        database.add(row)
    database.commit()
    monkeypatch.setattr(rd,"functional_context",lambda *a,**k:BOUND)
    diagnostic={}
    assert rd.observe_functional(database,3,runtime_commit=BOUND["runtime_commit"],now=NOW,
                                 diagnostics=diagnostic) is None
    assert diagnostic == {"diagnostic":expected}


def test_missing_binding_or_attempt_reports_pending_without_proof(database,monkeypatch):
    for bound,expected in ((None,"rd_current_binding_pending"),(BOUND,"rd_no_current_attempt")):
        monkeypatch.setattr(rd,"functional_context",lambda *a,**k:bound)
        diagnostic={}
        assert rd.observe_functional(database,3,runtime_commit=BOUND["runtime_commit"],now=NOW,
                                     diagnostics=diagnostic) is None
        assert diagnostic == {"diagnostic":expected}


def test_retry_diagnostics_cannot_override_gate_state_or_counts():
    from service1.clientflow_qualification_summary import rd_diagnostic_counts
    pending={"pass":0,"fail":0,"not_observed":1}
    assert rd_diagnostic_counts({"rd_attempts_exhausted":1},count=1,row=pending)
    for invalid in ({"rd_attempts_exhausted":2},{"rd_journal_invalid":1},
                    {"unknown":1},{"rd_no_current_attempt":1,"rd_retry_eligible":1}):
        with pytest.raises(ValueError):
            rd_diagnostic_counts(invalid,count=1,row=pending)
