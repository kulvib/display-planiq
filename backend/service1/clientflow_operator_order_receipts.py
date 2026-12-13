"""Read-only, actor-scoped recovery of genuine historical order locators.

These are not new orders, delivery grants or proof of a successful install.
The existing browser receipt readers and the independent authenticated
physical cycle verifiers retain their respective responsibilities.
"""
import re

from sqlalchemy import and_, cast, exists, func, or_
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import select

from .clientflow_rd_qualification_binding import require, utc
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent
from .models import Client

KINDS = ("update", "server", "local")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{64}")
RELEASE = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-([1-9]\d*)")
MAX_HISTORY = 100


def _match(pattern, value):
    return isinstance(value,str) and pattern.fullmatch(value) is not None


def validate_references(value):
    require(isinstance(value,dict) and set(value)==set(KINDS)
            and all(item is None or _match(UUID,item) for item in value.values())
            and len({item for item in value.values() if item is not None})==
                sum(item is not None for item in value.values()),"Invalid order receipt references")
    return value


def _client(session,client_id,actor_id):
    require(type(client_id) is int and client_id>0 and type(actor_id) is int and actor_id>0,
            "Exact client and actor required")
    client=session.get(Client,client_id)
    require(client is not None and client.id==client_id and client.deleted_at is None
            and client.status=="approved","Approved client missing")
    return client


def update_locator(session, event, client_id, actor_id, now):
    from .routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT, _managed_order_receipt
    require(event is not None and event.event_type==MANAGED_ORDER_RECEIPT
            and event.credential_id is None and _match(UUID,event.id)
            and utc(event.received_at)<=utc(now),"Update receipt identity differs")
    payload=event.payload
    require(isinstance(payload,dict) and set(payload)=={"actor_user_id","request_sha256","result"}
            and payload["actor_user_id"]==actor_id and _match(SHA,payload["request_sha256"]),
            "Update receipt actor or digest differs")
    result=_managed_order_receipt(session,event.id,actor_id)
    require(isinstance(result,dict) and set(result)=={"request_id","target_release_id","deployments"}
            and result["request_id"]==event.id and _match(RELEASE,result["target_release_id"])
            and isinstance(result["deployments"],list) and 0<len(result["deployments"])<=200,
            "Update receipt result differs")
    seen=set()
    ids=set()
    targets=[]
    for row in result["deployments"]:
        require(isinstance(row,dict) and set(row)=={"deployment_id","client_id","state"}
                and type(row["client_id"]) is int and row["client_id"]>0
                and row["client_id"] not in seen and row["state"]=="authorized"
                and _match(UUID,row["deployment_id"]) and row["deployment_id"] not in ids,
                "Update receipt target differs")
        deployment=session.get(ClientFlowDeployment,row["deployment_id"])
        require(deployment is not None and deployment.id==row["deployment_id"]
                and deployment.client_id==row["client_id"] and deployment.requested_by_user_id==actor_id
                and deployment.target_release_id==result["target_release_id"]
                and deployment.allow_downgrade is False
                and utc(deployment.requested_at)<=utc(event.received_at),
                "Update receipt deployment binding differs")
        if row["client_id"]==client_id:
            require(deployment.completed_at is not None and utc(deployment.completed_at)<=utc(now),
                    "Update operation is not historical")
        seen.add(row["client_id"])
        ids.add(row["deployment_id"])
        targets.append({"client_id":row["client_id"]})
    require(client_id in seen and event.deployment_id==result["deployments"][0]["deployment_id"],
            "Update receipt anchor or client differs")
    return {"request_id":event.id,"target_release_id":result["target_release_id"],"targets":targets}


def rollback_locator(session, event, client, actor_id, kind, now):
    from . import clientflow_managed_rollback_preparation as prep
    from . import clientflow_managed_rollback_closure as closure
    require(kind in ("server","local") and event is not None and _match(UUID,event.id)
            and utc(event.received_at)<=utc(now),"Rollback receipt identity differs")
    row,body=prep._get(session,client.id,event.id)
    doc=body["request"]
    require(doc.get("schema_version")==2 and doc["actor_user_id"]==actor_id
            and doc["organization_id"]==client.organization_id
            and doc["installation_source"]==kind and _match(UUID,doc["survey_id"])
            and type(doc["control_revision"]) is int and doc["control_revision"]>0,
            "Rollback receipt actor, organization or source differs")
    source,target=doc["source"]["target_release_id"],doc["target"]["target_release_id"]
    require(_match(RELEASE,source) and _match(RELEASE,target)
            and int(RELEASE.fullmatch(source)[1])>int(RELEASE.fullmatch(target)[1]),
            "Rollback receipt releases differ")
    # Use the same verified status function as the existing authenticated
    # receipt endpoint. Do not return the reason, credential or proof body.
    status=prep._status(session,row,body)
    closed=closure._closed_marker(session,row,body)
    cancelled=prep._marker(session,row,body,prep.CANCELLED)
    require(closed is not None or (cancelled is not None and
            prep.cancellation_ack(session,row,body,cancelled) is not None),
            "Rollback operation is not historically closed")
    require(status["request"]["operation_id"]==row.id and status["rollback_authorized"] is False,
            "Rollback receipt status differs")
    return {"request_id":row.id,"survey_id":doc["survey_id"],"client_id":client.id,
            "expected_revision":doc["control_revision"],"expected_organization_id":doc["organization_id"],
            "source_id":source,"target_id":target,"installation_source":kind}


def verify(session,client_id,actor_id,references,*,now):
    validate_references(references)
    client=_client(session,client_id,actor_id)
    for kind,identity in references.items():
        if identity is None:
            continue
        row=session.get(ClientFlowDeploymentEvent,identity)
        if kind=="update":
            update_locator(session,row,client_id,actor_id,now)
        else:
            rollback_locator(session,row,client,actor_id,kind,now)
    return all(references[k] is not None for k in KINDS)


def _historical_query(client_id, *, dialect, limit):
    """Select actual candidate receipts for one client, including batch non-anchors.

    Membership only admits a candidate; update_locator still verifies every
    referenced deployment and the original actor, digest and anchor. The
    bounded inventory is applied AFTER client membership, never to all fleet
    receipts. Unsupported storage engines must fail closed.
    """
    from .routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT
    from . import clientflow_managed_rollback_preparation as prep

    require(type(client_id) is int and client_id > 0
            and type(limit) is int and 0 < limit <= MAX_HISTORY + 1,
            "Invalid historical receipt scope")
    event = ClientFlowDeploymentEvent
    if dialect == "postgresql":
        # Explicit JSONB comparator (the model's default JSON comparator
        # would compile .contains() as a string LIKE instead).
        member = cast(event.payload, JSONB).contains(
            {"result": {"deployments": [{"client_id": client_id}]}})
    elif dialect == "sqlite":
        # SQLite is used by the local regression suite. Ignore malformed
        # scalar/array entries without interpreting them as JSON objects.
        items = func.json_each(event.payload, "$.result.deployments").table_valued(
            "value", "type").alias("order_target")
        # CASE protects JSON extraction even if the optimizer reorders
        # predicates and a malformed receipt contains a non-object item.
        from sqlalchemy import case
        safe_value = case((items.c.type == "object", items.c.value), else_="{}")
        member = exists(select(1).select_from(items).where(
            items.c.type == "object",
            func.json_type(safe_value, "$.client_id") == "integer",
            func.json_extract(safe_value, "$.client_id") == client_id))
    else:
        raise ValueError("Unsupported historical receipt storage")
    return (select(event)
        .join(ClientFlowDeployment, ClientFlowDeployment.id == event.deployment_id)
        .where(or_(
            and_(event.event_type == MANAGED_ORDER_RECEIPT,
                 or_(ClientFlowDeployment.client_id == client_id, member)),
            and_(event.event_type == prep.REQUESTED,
                 ClientFlowDeployment.client_id == client_id)))
        .order_by(event.received_at.desc(), event.id.desc()).limit(limit))


def _historical_rows(session, client_id, *, limit):
    return session.exec(_historical_query(
        client_id, dialect=session.get_bind().dialect.name, limit=limit)).all()


def discover(session,client_id,actor_id,*,now):
    from .routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT
    from . import clientflow_managed_rollback_preparation as prep
    client=_client(session,client_id,actor_id)
    result=dict.fromkeys(KINDS)
    rows=_historical_rows(session, client_id, limit=MAX_HISTORY)
    for row in rows:
        try:
            if row.event_type==MANAGED_ORDER_RECEIPT and result["update"] is None:
                if row.payload.get("actor_user_id")!=actor_id:
                    continue
                result["update"]=update_locator(session,row,client_id,actor_id,now)
            elif row.event_type==prep.REQUESTED:
                doc=row.payload.get("request",{})
                kind=doc.get("installation_source")
                if kind in ("server","local") and result[kind] is None and doc.get("actor_user_id")==actor_id:
                    result[kind]=rollback_locator(session,row,client,actor_id,kind,now)
        except (ValueError,RuntimeError,OSError,TypeError,KeyError,AttributeError):
            # An ineligible historical candidate supplies no evidence.
            continue
        if all(result.values()):
            break
    return {"client_id":client_id,"actor_id":actor_id,"locators":result,
            "deployment_authorized":False,"promotion_authorized":False}


def historical_coverage(session, client_id, active_actor_ids, *, now):
    """Diagnostic only: verify bounded, actual same-client historical receipts.

    Keep the human actor binding. Never issue or recover an actor's session.
    Older records outside the bounded selected-client inventory remain unknown.
    """
    from .routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT
    from . import clientflow_managed_rollback_preparation as prep

    client = session.get(Client, client_id)
    if client is None or client.deleted_at is not None or client.status != "approved":
        return "unavailable"
    rows = _historical_rows(session, client_id, limit=MAX_HISTORY + 1)
    verified = {}
    for row in rows[:MAX_HISTORY]:
        try:
            if row.event_type == MANAGED_ORDER_RECEIPT:
                actor = row.payload["actor_user_id"]
                kind = "update"
            elif row.event_type == prep.REQUESTED:
                doc = row.payload["request"]
                actor, kind = doc["actor_user_id"], doc["installation_source"]
                if kind not in ("server", "local"):
                    continue
            else:
                continue
            if type(actor) is not int or actor not in active_actor_ids:
                continue
            if kind == "update":
                update_locator(session, row, client_id, actor, now)
            else:
                rollback_locator(session, row, client, actor, kind, now)
            verified.setdefault(actor, set()).add(kind)
            if verified[actor] == set(KINDS):
                return "complete_same_active_actor"
        except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
            continue
    if len(rows) > MAX_HISTORY:
        return "bounded_incomplete"
    return "partial_verified_in_scope" if verified else "no_verified_receipt_in_scope"


def observe_historical_coverage(session, client_ids, *, now):
    from .models import User
    from . import clientflow_operator_browser_receipt as browser
    from .clientflow_qualification_evidence_snapshot import HISTORY_STATES, validate_browser_readiness

    counts = dict.fromkeys(HISTORY_STATES, 0)
    try:
        key_state = "configured" if browser.key_bytes() is not None else "missing"
    except ValueError:
        key_state = "invalid"
    actors = session.exec(select(User.id).where(User.role == "superadmin", User.is_active.is_(True))
        .order_by(User.id).limit(1001)).all() if client_ids else []
    if len(actors) > 1000:
        counts["unavailable"] = len(client_ids)
    else:
        active = set(actors)
        for cid in sorted(client_ids):
            counts[historical_coverage(session, cid, active, now=now)] += 1
    return validate_browser_readiness(
        {"manual_key": key_state, "historical_orders": counts}, len(client_ids))
