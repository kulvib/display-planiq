"""Bounded journal lookup scoped before LIMIT, never a proof or reset.

A long-lived installation may acquire many actual boot/runtime epochs.
Old attempts are immutable history, not current retry consumption. Retain
the existing full binding equality and server-owned start-event checks in
the caller. Missing/malformed scope fields cannot silently hide an attempt.
"""
from datetime import datetime
import re

from sqlalchemy import and_, or_
from sqlmodel import select

from .clientflow_rd_qualification_binding import require
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

MAX_HISTORY = 32
EPOCH_KEYS = ("boot_id", "runtime_commit", "deployment_id")


def _epoch_values(bound):
    require(isinstance(bound, dict)
            and all(isinstance(bound.get(k), str) and 0 < len(bound[k]) <= 128 for k in EPOCH_KEYS)
            and re.fullmatch(r"[a-f0-9]{40}", bound["runtime_commit"]) is not None,
            "Invalid qualification history epoch")
    return tuple(bound[k] for k in EPOCH_KEYS)


def epoch_predicate(column, bound):
    """SQL JSON lookup supports SQLite contract tests and PostgreSQL JSONB.

    Keep absent epoch fields visible for the fail-closed validator. The
    current boot/runtime/deployment subset is only a query prefilter; it
    never replaces complete binding comparisons or proof validation.
    """
    values = _epoch_values(bound)
    fields = [column["binding"][key].as_string() for key in EPOCH_KEYS]
    return or_(*(field.is_(None) for field in fields),
               and_(*(field == value for field, value in zip(fields, values))))


def valid_epoch(binding):
    _epoch_values(binding)
    return True


def rd_rows_query(bound, *, reason, start_kind):
    _epoch_values(bound)
    after = datetime.fromisoformat(bound["installation_completed_at"]).replace(tzinfo=None)
    # Include missing starts (outer join); duplicate current/old starts are
    # rejected by the caller's independent events lookup. DISTINCT prevents
    # duplicate join rows from displacing other candidate sessions.
    return (select(RemoteDesktopSession)
        .outerjoin(RemoteDesktopSessionEvent, and_(
            RemoteDesktopSessionEvent.remote_desktop_session_id == RemoteDesktopSession.id,
            RemoteDesktopSessionEvent.event_type == start_kind))
        .where(RemoteDesktopSession.client_id == bound["client_id"],
            RemoteDesktopSession.requested_by_user_id.is_(None),
            RemoteDesktopSession.user_agent == reason,
            RemoteDesktopSession.created_at >= after,
            or_(RemoteDesktopSessionEvent.id.is_(None),
                epoch_predicate(RemoteDesktopSessionEvent.details, bound)))
        .distinct().order_by(RemoteDesktopSession.created_at.desc(),
                             RemoteDesktopSession.id.desc()).limit(MAX_HISTORY + 1))


def rd_attempt_rows(session, bound, *, reason, start_kind):
    rows = session.exec(rd_rows_query(bound, reason=reason, start_kind=start_kind)).all()
    require(len(rows) <= MAX_HISTORY, "Current qualification epoch history exceeded")
    return rows
