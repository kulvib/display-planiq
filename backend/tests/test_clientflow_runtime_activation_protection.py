"""Host compatibility protections and mandatory authenticated rollback closure."""
from pathlib import Path
import os

import pytest

from clientflow_release import managed_rollback_closure as closure
from clientflow_release import transaction as txn


def test_historical_unit_bytes_and_host_protection_survive_materialization(tmp_path):
    layout = txn.Layout(tmp_path / "host")
    release = tmp_path / "historical"
    units = release / "client-runtime/systemd"
    units.mkdir(parents=True)
    name = "clientflow-platform-prepare.service"
    old = b"[Service]\nExecStart=/opt/clientflow/active/runtime/bin/clientflow-platform-prepare\n"
    (units / name).write_bytes(old)
    for folder in ("sysusers.d", "tmpfiles.d"):
        path = release / "client-runtime" / folder
        path.mkdir()
        (path / "clientflow.conf").write_bytes(b"# fixture\n")
    txn._apply_definitions(layout, release)
    paths = txn._runtime_protection_paths(layout)
    assert len(paths) == 4
    for path, content in paths.items():
        assert path.read_bytes() == content
        assert path.stat().st_mode & 0o777 == 0o644
    assert (layout.unit_root / name).read_bytes() == old
    assert (units / name).read_bytes() == old
    assert b"PYTHONDONTWRITEBYTECODE=1" in txn._RUNTIME_ENV_DROPIN
    assert b"ReadOnlyPaths=/opt/clientflow/releases" in txn._RUNTIME_MOUNT_DROPIN
    assert "clientflow-update-controller.service" not in txn._RUNTIME_MOUNT_UNITS
    independent = layout.unit_root / "clientflow-system-broker.service.d/80-planiq-runtime-protection.conf"
    independent.write_bytes(b"# independent host configuration\n")
    txn._apply_definitions(layout, release)
    txn._remove_definitions(layout)
    assert all(not path.exists() for path in paths)
    assert independent.read_bytes() == b"# independent host configuration\n"
    assert (units / name).read_bytes() == old


def test_runtime_protection_rejects_conflicting_or_symlink_file(tmp_path):
    layout = txn.Layout(tmp_path / "host")
    layout.unit_root.mkdir(parents=True)
    txn._install_runtime_protection(layout)
    path = next(iter(txn._runtime_protection_paths(layout)))
    path.write_bytes(b"unexpected")
    with pytest.raises(txn.TransactionError):
        txn._install_runtime_protection(layout)
    assert path.read_bytes() == b"unexpected"
    path.unlink()
    target = tmp_path / "untouched"
    target.write_bytes(b"keep")
    path.symlink_to(target)
    with pytest.raises(txn.TransactionError):
        txn._remove_runtime_protection(layout)
    assert target.read_bytes() == b"keep"


@pytest.mark.parametrize("flag", [None, "false", "true"])
def test_acknowledged_outcome_always_enters_existing_closure(monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv(closure.AUTO_FLAG, raising=False)
    else:
        monkeypatch.setenv(closure.AUTO_FLAG, flag)
    seen = []
    def existing(transport, config, **kwargs):
        seen.append((transport, config, kwargs))
        return {"status": "rollback_closed"}
    monkeypatch.setattr(closure, "run_once", existing)
    transport, config, layout, data, execution = (object() for _ in range(5))
    checkpoint = lambda _: None
    assert closure.maybe_start(transport, config, layout=layout, data=data,
                               execution=execution, checkpoint=checkpoint) == {"status": "rollback_closed"}
    assert seen == [(transport, config, {"layout": layout, "data": data,
                                          "execution": execution, "checkpoint": checkpoint})]


def test_runtime_integrity_failure_has_bounded_reason_not_path_or_text(tmp_path):
    release = tmp_path / "release"
    runtime = release / "runtime"
    runtime.mkdir(parents=True)
    runtime.chmod(0o555)
    try:
        runtime.chmod(0o755)
        with pytest.raises(txn.RuntimeIntegrityError) as error:
            txn._prepared_runtime_digest(release)
        assert txn._safe_failure_details(error.value, "health_check") == {
            "step": "health_check", "error_type": "RuntimeIntegrityError",
            "integrity_reason": "root_unsealed",
        }
        error = txn.RuntimeIntegrityError("seal_mismatch", "private diagnostic text")
        assert "private diagnostic text" not in str(txn._safe_failure_details(error, "health_check"))
    finally:
        runtime.chmod(0o755)
