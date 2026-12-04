"""Server candidate reconstruction and safe pre-permit cancellation."""
from types import SimpleNamespace
from pathlib import Path
import hashlib

import pytest

from clientflow_release import server_rollback_stage as stage, transaction as txn
from clientflow_release.local_retention import _digest
from service1 import clientflow_server_rollback_artifact as server
from service1 import clientflow_selected_rollback as selected
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_authority as authority


def test_server_artifact_is_hard_closed_before_database_access():
    assert not server.enabled()
    with pytest.raises(prep.PreparationDenied, match="not released"):
        server.open_download(None, client_id=3, credential_id="unused",
                             operation_id="unused", request_sha256="unused")


@pytest.mark.parametrize("scenario", ["valid", "wrong_manifest", "wrong_tree", "wrong_download"])
def test_server_reconstruction_never_changes_installed_state(tmp_path, monkeypatch, scenario):
    from test_clientflow_staged_provenance_51j import _manifest, BUNDLE_SHA
    manifest = _manifest()
    provenance = txn._manifest_provenance(manifest,bundle_size=1234,bundle_sha256=BUNDLE_SHA)
    target = {"target_release_id":manifest["release_id"],"target_version":manifest["version"],
        "target_release_sequence":manifest["release_sequence"],**provenance}
    doc = {"schema_version":2,"installation_source":"server","rollback_authorized":False,
           "target":target, "target_manifest_sha256":txn._manifest_digest(manifest),
           "target_source_tree_sha256":"a"*64}
    if scenario=="wrong_manifest": doc["target_manifest_sha256"]="0"*64
    if scenario=="wrong_tree": doc["target_source_tree_sha256"]="0"*64
    operation = {"request":doc,"request_sha256":_digest(doc)}
    workspace = tmp_path/"workspace"; workspace.mkdir(mode=0o700)
    class Transport:
        def download_rollback_artifact(self,operation,dest):
            dest.write(b"synthetic bundle")
            return 1234, "0"*64 if scenario=="wrong_download" else BUNDLE_SHA
    class Payload:
        def assert_unchanged(self): pass
    handles=[]
    def open_bundle(path,**kwargs):
        handle=path.open("rb");handles.append(handle)
        return manifest,Payload(),1234,BUNDLE_SHA,handle
    def extract(payload,destination,*,expected_root):
        root=destination/expected_root
        root.mkdir(parents=True)
        (root/"marker").write_text("approved")
        return root
    def prepare(root,manifest):
        runtime=root/"runtime"; runtime.mkdir()
        (runtime/"interpreter").write_text("test runtime")
    monkeypatch.setattr(txn,"open_verified_bundle",open_bundle)
    monkeypatch.setattr(txn,"extract_verified_payload",extract)
    monkeypatch.setattr(txn,"_validate_release_tree",lambda *a:None)
    monkeypatch.setattr(txn,"_validate_prepared_release_tree",lambda *a:None)
    monkeypatch.setattr(txn,"prepare_runtime",prepare)
    monkeypatch.setattr(stage,"_bounded_source_tree",lambda path:"a"*64)
    monkeypatch.setattr(txn,"_prepared_runtime_digest",lambda path:"b"*64)
    if scenario=="valid":
        with stage.prepare_server_candidate(Transport(),operation,private_workspace=workspace) as (candidate,record):
            assert candidate.is_dir()
            assert record["bundle_sha256"]==BUNDLE_SHA
            assert record["prepared_runtime_sha256"]=="b"*64
            assert (candidate/"marker").read_text()=="approved"
    else:
        with pytest.raises(txn.TransactionError):
            with stage.prepare_server_candidate(Transport(),operation,private_workspace=workspace):
                pytest.fail("unverified candidate")
    assert not list(workspace.iterdir())
    assert all(handle.closed for handle in handles)


def test_expiry_requests_cancellation_but_never_clears_signed_or_local_claim(monkeypatch):
    doc={"schema_version":2,"installation_source":"local","client_id":3,"authorization_expires_at":100}
    body={"request":doc,"request_sha256":"a"*64}
    row=SimpleNamespace(id="op",deployment_id="deployment",credential_id="credential")
    events=[]
    class Session:
        permit=None
        def get(self,*a): return self.permit
        def flush(self): pass
    session=Session()
    monkeypatch.setattr(authority,"_now",lambda:100)
    monkeypatch.setattr(prep,"pending",lambda *a,**kw:"op")
    monkeypatch.setattr(prep,"event_id",lambda *a:"cancel")
    monkeypatch.setattr(prep,"_marker",lambda *a:None)
    monkeypatch.setattr(authority,"_marker",lambda *a:None)
    monkeypatch.setattr(selected,"append_event",lambda *a,**kw:events.append(kw))
    session.permit=object()
    assert not selected.expire_unissued_order(session,row,body)
    assert not events
    session.permit=None
    assert selected.expire_unissued_order(session,row,body)
    assert len(events)==1 and events[0]["event_type"]==prep.CANCELLED
    assert selected.valid_expiry_cancellation(doc,events[0]["payload"])
    assert "local_claim_released" not in events[0]["payload"]


def test_server_machine_preflight_denies_other_clients_before_db(monkeypatch):
    from service1 import clientflow_machine_install as install
    monkeypatch.setenv(install.PROOF_ENV,install.PLAN)
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setattr(server,"lock_system_client",lambda *a:pytest.fail("wrong client reached DB"))
    for cid in (4,True):
        with pytest.raises(prep.PreparationDenied,match="not released"):
            server.open_download(None,client_id=cid,credential_id="unused",operation_id="unused",
                                 request_sha256="unused")
    monkeypatch.delenv(install.PROOF_ENV)
    with pytest.raises(prep.PreparationDenied,match="not released"):
        server.open_download(None,client_id=3,credential_id="unused",operation_id="unused",
                             request_sha256="unused")
