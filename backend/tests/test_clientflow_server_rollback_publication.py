"""Actual state/inode publication and restart boundaries with synthetic bytes."""
from contextlib import contextmanager
from copy import deepcopy
import os

import pytest

from test_clientflow_managed_rollback_preparation import setup
from test_clientflow_local_release_inventory_140 import OLDER, ACTIVE, PREVIOUS
from clientflow_release import (managed_rollback_preparation as prep,
    server_rollback_publication as publication, server_rollback_stage as stage,
    transaction as txn, install_coordinator)
from clientflow_release.local_retention import _digest, _inventory


def scenario(tmp_path, monkeypatch, *, absent=False):
    layout,state,config,central=setup(tmp_path,monkeypatch)
    record=deepcopy(state["installed"][OLDER])
    record["prepared_runtime_sha256"]="b"*64
    manifest=(layout.releases/OLDER/"release-manifest.json").read_bytes()
    if absent:
        (layout.releases/OLDER/"release-manifest.json").unlink()
        (layout.releases/OLDER).rmdir()
        del state["installed"][OLDER]
        txn.save_state(layout,state)
    original=_inventory(state,layout,owner=os.geteuid())
    target=publication._snapshot(OLDER,record)
    doc=central.body["request"]
    doc.update(schema_version=2,installation_source="server",target=target,
        inventory_sha256=_digest(original),highest_release_sequence=state["highest_release_sequence"],
        target_manifest_sha256=record["manifest_sha256"],target_source_tree_sha256="a"*64)
    central.body["request_sha256"]=_digest(doc)
    downloads=[]
    @contextmanager
    def reconstruct(transport,operation,*,private_workspace):
        downloads.append(operation)
        candidate=private_workspace/"new"
        candidate.mkdir()
        (candidate/"release-manifest.json").write_bytes(manifest)
        (candidate/"server-marker").write_text("reconstructed from Server")
        candidate.chmod(0o555)
        yield candidate,deepcopy(record)
    monkeypatch.setattr(stage,"prepare_server_candidate",reconstruct)
    monkeypatch.setattr(publication,"_bounded_source_tree",lambda path:"a"*64)
    monkeypatch.setattr(txn,"_verify_prepared_runtime_seal",lambda path,r:"b"*64)
    return layout,state,config,central,downloads


@pytest.mark.parametrize("absent", [False,True])
@pytest.mark.parametrize("interrupt", [None,"server_order_durable","server_claim_durable",
    "server_candidate_durable","server_candidate_published","server_state_durable",
    "server_workspace_cleaned","server_preparation_durable"])
def test_server_install_preparation_recovers_without_changing_active_or_highwater(tmp_path,monkeypatch,absent,interrupt):
    layout,before,config,central,downloads=scenario(tmp_path,monkeypatch,absent=absent)
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            prep.run_once(central,config,layout=layout,start=True,checkpoint=checkpoint)
    result=prep.run_once(central,config,layout=layout,start=True)
    assert result["status"]=="rollback_prepared"
    after=txn.load_state(layout)
    assert after["active_release_id"]==ACTIVE and after["previous_release_id"]==PREVIOUS
    assert after["highest_release_sequence"]==before["highest_release_sequence"]
    assert txn._read_active_release_id(layout)==ACTIVE
    assert after["staged_release_id"] is None and after["activation_intent"] is None
    assert after["installed"][OLDER]["prepared_runtime_sha256"]=="b"*64
    assert (layout.releases/OLDER/"server-marker").read_text()=="reconstructed from Server"
    assert len(downloads)==1
    assert not publication.has_pending(layout)
    assert not publication.workspace(layout,central.body).exists()
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)
    publication.verify_published(after,central.body)
    central.cancelled=True
    assert prep.run_once(central,config,layout=layout)["status"]=="rollback_preparation_cancelled"
    assert txn.load_state(layout)==after
    assert install_coordinator.snapshot(root=prep._root(layout)) is None


def test_server_replacement_recovers_after_parking_existing_copy(tmp_path,monkeypatch):
    layout,before,config,central,downloads=scenario(tmp_path,monkeypatch)
    (layout.releases/OLDER).chmod(0o555)
    def interrupt(stage):
        if stage=="server_old_parked":
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        prep.run_once(central,config,layout=layout,start=True,checkpoint=interrupt)
    assert not (layout.releases/OLDER).exists()
    assert (publication.workspace(layout,central.body)/"parked").is_dir()
    assert txn.load_state(layout)==before
    assert prep.run_once(central,config,layout=layout,start=True)["status"]=="rollback_prepared"
    assert len(downloads)==1
    assert (layout.releases/OLDER/"server-marker").is_file()


def test_server_cancelled_before_download_preserves_original_inventory(tmp_path,monkeypatch):
    layout,before,config,central,downloads=scenario(tmp_path,monkeypatch,absent=True)
    central.cancelled=True
    assert prep.run_once(central,config,layout=layout,start=True)["status"]=="rollback_preparation_cancelled"
    assert not downloads
    assert txn.load_state(layout)==before
    assert not prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout)) is None

def test_sealed_server_rename_checks_inode_and_reseals_on_error(tmp_path, monkeypatch):
    layout, _, _, _, _ = scenario(tmp_path, monkeypatch)
    src = layout.releases / OLDER
    src.chmod(0o555)
    owner = os.geteuid()
    dst = layout.install_root / "parked"
    active = layout.releases / ACTIVE
    with pytest.raises(txn.TransactionError):
        publication._move_directory(layout, active, dst, publication._identity(active, owner), owner)
    assert active.is_dir() and not dst.exists()
    identity = publication._identity(src, owner)
    with pytest.raises(txn.TransactionError):
        publication._move_directory(layout, src, dst, [identity[0], identity[1] + 1], owner)
    assert src.stat().st_mode & 0o777 == 0o555
    def fail(*args):
        raise InterruptedError("move")
    with monkeypatch.context() as m:
        m.setattr(publication.os, "replace", fail)
        with pytest.raises(InterruptedError):
            publication._move_directory(layout, src, dst, identity, owner)
    assert src.stat().st_mode & 0o777 == 0o555 and not dst.exists()
    publication._move_directory(layout, src, dst, identity, owner)
    assert dst.stat().st_mode & 0o777 == 0o555 and publication._identity(dst, owner) == identity
