from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from scripts import clientflow_qualification_release_administration as admin


def sample():
    now = datetime(2026,12,12,10,tzinfo=timezone.utc)
    policy = SimpleNamespace(enabled=False,revision=14,
        target={"target_release_id":"clientflow-1.4.14-seq-1264","target_version":"1.4.14"})
    p = {"phase":"standard_baseline","managed_catalog":True,
         "closed_standard_transition_pending":False,"client_inventory_complete":True,
         "active_deployments_complete":True,"revision":14,"stable_release_id":"clientflow-1.4.5-seq-1255",
         "stable_version":"1.4.5","available_releases":[{"release_id":"clientflow-1.4.5-seq-1255",
             "version":"1.4.5","status":"stable","deployment_authorized":False}],
         "managed_rollout":{"review_available":False,"revision":14,**{
             "target_release_id":policy.target["target_release_id"],"target_version":"1.4.14"}},
         "available_clients":[{"id":3,"reported_version":"1.4.14","version_reported_at":now,
                               "name":"private-name","locality":"private-room"}],
         "active_deployments":[]}
    p.update(dict.fromkeys(("cutover_enabled","fleet_open","authorization_active",
        "standard_order_review_available","successor_pilot_review_available","fresh_install_open",
        "rollback_available"),False))
    return p,policy,{"client_id":3,"now":now,"completed_at":now-timedelta(minutes=1)}


def test_current_projection_is_content_free_support_only():
    p,policy,kw=sample()
    proof=admin.compare_projection(p,policy,**kw)
    assert proof["closed_release_projection_verified"]
    assert proof["installed_version_projection_verified"]
    assert not proof["browser_ui_verified"] and not proof["browser_order_receipt_verified"]
    assert not proof["promotion_authorized"] and not proof["deployment_authorized"]
    assert "private" not in repr(proof)


@pytest.mark.parametrize("key",["cutover_enabled","fleet_open","authorization_active",
    "standard_order_review_available","successor_pilot_review_available","fresh_install_open","rollback_available",
    "closed_standard_transition_pending"])
def test_open_or_changed_authority_is_rejected(key):
    p,policy,kw=sample()
    p[key]=True
    with pytest.raises(ValueError):
        admin.compare_projection(p,policy,**kw)


@pytest.mark.parametrize("case",["duplicate","wrong_version","future","wrong_revision","wrong_target",
    "incomplete","open_review","open_stable"])
def test_mismatched_projection_fails_closed(case):
    p,policy,kw=sample()
    if case=="duplicate": p["available_clients"]*=2
    elif case=="wrong_version": p["available_clients"][0]["reported_version"]="1.4.13"
    elif case=="future": p["available_clients"][0]["version_reported_at"]+=timedelta(seconds=1)
    elif case=="wrong_revision": p["revision"]+=1
    elif case=="wrong_target": p["managed_rollout"]["target_release_id"]="different"
    elif case=="incomplete": p["client_inventory_complete"]=False
    elif case=="open_review": p["managed_rollout"]["review_available"]=True
    else: p["available_releases"][0]["deployment_authorized"]=True
    with pytest.raises(ValueError):
        admin.compare_projection(p,policy,**kw)


@pytest.mark.parametrize("case",["absent","stale","missing_version","active","unsupported"])
def test_missing_current_evidence_stays_pending(case):
    p,policy,kw=sample()
    if case=="absent": p["available_clients"]=[]
    elif case=="stale": p["available_clients"][0]["version_reported_at"]=kw["completed_at"]-timedelta(seconds=1)
    elif case=="missing_version": p["available_clients"][0]["reported_version"]=None
    elif case=="active": p["active_deployments"]=[{"client_id":3}]
    else: p=None
    assert admin.compare_projection(p,policy,**kw) is None


@pytest.mark.parametrize("count",[1,25,100,200])
def test_one_snapshot_per_transaction_not_per_client(monkeypatch,count):
    p,policy,kw=sample()
    p["available_clients"]=[{**deepcopy(p["available_clients"][0]),"id":cid}
                            for cid in range(1,count+1)]
    calls=[]
    session=object()
    monkeypatch.setattr(admin,"load_catalog",lambda:{"managed_closed_standard":True})
    def project(s,catalog):
        assert s is session
        calls.append(s)
        return p
    monkeypatch.setattr(admin,"_managed_standard_status",project)
    reader=admin.reader(session)
    for cid in range(1,count+1):
        assert admin.compare_projection(reader(),policy,**{**kw,"client_id":cid})["current_client_id"]==cid
    assert calls==[session]
    assert admin.reader(session)() is p
    assert len(calls)==2
