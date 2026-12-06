"""General candidate gates: exact reviewed scope, no new authority."""
import json
from pathlib import Path
import shutil

import pytest

from scripts import clientflow_general_candidate_contract as gate

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def candidate(tmp_path):
    for relative in (gate.REGISTRY, gate.CATALOG, gate.POLICY, gate.INPUT,
                     gate.RUNTIME_LOCK, "client/VERSION"):
        dest = tmp_path / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, dest)
    registry = gate.document(tmp_path, gate.REGISTRY)
    high = max(row["snapshot"]["target_release_sequence"] for row in registry["releases"])
    inputs = gate.document(tmp_path, gate.INPUT)
    inputs["release_sequence"] = high + 1
    (tmp_path / gate.INPUT).write_text(json.dumps(inputs))
    (tmp_path / "client/VERSION").write_text("2.0.0\n")
    return tmp_path


def edit(repo, path, change):
    data = gate.document(repo, path)
    change(data)
    (repo / path).write_text(json.dumps(data))


def test_general_scope_uses_all_reviewed_ordinary_archives(candidate):
    registry, rows, refs = gate.general_candidate(candidate)
    assert registry["active"]["enabled"] is False
    assert len(registry["retained_release_ids"]) == 3
    assert rows[-1]["snapshot"]["target_release_id"] == registry["active"]["target_release_id"]
    assert {row["snapshot"]["target_release_id"] for row in rows} == (
        set(refs) - set(registry["archived_qualification_ids"]))
    assert len(rows) == 9


@pytest.mark.parametrize("case", ["sequence_reuse", "sequence_gap", "version_reuse",
    "changed_registry", "enabled", "retention", "catalog", "approval_lock",
    "runtime", "revoked", "floor", "duplicate_field"])
def test_general_admission_denies_inconsistent_or_unreviewed_candidate(candidate, case):
    if case == "sequence_reuse":
        edit(candidate, gate.INPUT, lambda d: d.update(release_sequence=1259))
    elif case == "sequence_gap":
        edit(candidate, gate.INPUT, lambda d: d.update(release_sequence=d["release_sequence"]+1))
    elif case == "version_reuse":
        (candidate / "client/VERSION").write_text("1.4.9\n")
    elif case == "changed_registry":
        edit(candidate, gate.REGISTRY, lambda d: d["releases"][0]["snapshot"].update(bundle_size=999))
    elif case == "enabled":
        edit(candidate, gate.REGISTRY, lambda d: d["active"].update(enabled=True))
    elif case == "retention":
        edit(candidate, gate.REGISTRY, lambda d: d["retained_release_ids"].pop())
    elif case == "catalog":
        edit(candidate, gate.CATALOG, lambda d: d["releases"][0].update(update_allowed=True))
    elif case == "approval_lock":
        seq = gate.document(candidate, gate.INPUT)["release_sequence"]
        (candidate / f"backend/service1/clientflow_{seq}_successor_approval.json").write_text("{}")
    elif case == "runtime":
        edit(candidate, gate.INPUT, lambda d: d.update(runtime_python="3.99.0"))
    elif case == "revoked":
        rid = gate.document(candidate, gate.REGISTRY)["active"]["target_release_id"]
        edit(candidate, gate.POLICY, lambda d: d.update(revoked_release_ids=[rid]))
    elif case == "floor":
        edit(candidate, gate.POLICY, lambda d: d.update(minimum_safe_release_sequence=1259))
    else:
        (candidate / gate.INPUT).write_text('{"schema_version":1,"schema_version":1}')
    with pytest.raises(ValueError):
        gate.general_candidate(candidate)


def test_current_registered_identity_is_not_a_new_candidate():
    with pytest.raises(ValueError):
        gate.general_candidate(ROOT)
