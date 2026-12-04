"""Synthetic relocation comparison; actual approved bytes are checked in CI."""
import pytest

from clientflow_release import transaction as txn
from clientflow_release.runtime_prepare import (
    ACTIVE_RUNTIME_PYTHON, CLIENTFLOW_ENTRYPOINTS, generated_entrypoint_headers,
)
from clientflow_release.runtime_record_evidence import (
    _hash, _record_bytes, normalize_record, relocation_evidence,
)

MANIFEST = {"version": "1.4.4", "runtime": {"python": "3.13.16"}}
DIST = "clientflow_runtime-1.4.4.dist-info/RECORD"
SITE = "lib/python3.13/site-packages"


def fixture(root, old_python, *, change=None, wrapper=False):
    runtime = root / "runtime"
    (runtime / "bin").mkdir(parents=True)
    record = runtime / SITE / DIST
    record.parent.mkdir(parents=True)
    data = b"module bytes\n"
    module = runtime / SITE / "module.py"
    module.write_bytes(data)
    rows = [[DIST, "", ""], ["module.py", _hash(data), str(len(data))]]
    for name in CLIENTFLOW_ENTRYPOINTS:
        body = b"print('fixture')\n"
        old = generated_entrypoint_headers(old_python)[-1 if wrapper else 0] + body
        script = ("#!" + ACTIVE_RUNTIME_PYTHON + "\n").encode() + body
        path = runtime / "bin" / name
        path.write_bytes(script)
        path.chmod(0o755)
        rows.append(["../../../bin/" + name, _hash(old), str(len(old))])
    rows.sort()
    if change == "unknown":
        rows.append(["../../../bin/unknown", _hash(data), str(len(data))])
        rows.sort()
    if change == "duplicate":
        rows.insert(0, rows[0])
    if change == "hash":
        rows[0][1] = "sha256=" + "a"*43
    if change == "size":
        rows[0][2] = str(int(rows[0][2]) + 1)
    if change == "body":
        module.write_bytes(b"changed")
    if change == "other_metadata":
        next(row for row in rows if row[0] == "module.py")[1] = _hash(b"changed")
    record.write_bytes(_record_bytes(rows))
    txn._make_immutable(root)
    return record


def test_relocation_evidence_matches_only_known_generated_fields(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    one, two = "/tmp/staging-A/runtime/bin/python", "/tmp/long-staging-B/runtime/bin/python"
    first, second = fixture(a, one), fixture(b, two)
    before = first.read_bytes()
    x = relocation_evidence(a, MANIFEST, original_python=one)
    y = relocation_evidence(b, MANIFEST, original_python=two)
    assert x["original_runtime_sha256"] != y["original_runtime_sha256"]
    assert x["relocated_runtime_sha256"] == y["relocated_runtime_sha256"]
    assert x["pre_relocation_hashes_verified"] and y["pre_relocation_hashes_verified"]
    observed = relocation_evidence(a, MANIFEST)
    assert observed["relocated_runtime_sha256"] == y["relocated_runtime_sha256"]
    assert not observed["pre_relocation_hashes_verified"]
    assert first.read_bytes() == before and first.read_bytes() != second.read_bytes()


@pytest.mark.parametrize("change", ["unknown", "duplicate", "hash", "size"])
def test_fresh_relocation_rejects_bad_record(tmp_path, change):
    original = "/tmp/staging/runtime/bin/python"
    root = tmp_path / "release"
    fixture(root, original, change=change)
    with pytest.raises(txn.TransactionError):
        normalize_record(root / "runtime", MANIFEST, original_python=original)


@pytest.mark.parametrize("change", ["body", "other_metadata"])
def test_relocation_never_masks_other_file_or_metadata(tmp_path, change):
    original = "/tmp/staging/runtime/bin/python"
    a, b = tmp_path / "a", tmp_path / "b"
    fixture(a, original)
    fixture(b, original, change=change)
    x = relocation_evidence(a, MANIFEST, original_python=original)
    y = relocation_evidence(b, MANIFEST, original_python=original)
    assert x["relocated_runtime_sha256"] != y["relocated_runtime_sha256"]


def test_long_path_wrapper_record_matches_short_direct_record(tmp_path):
    a,b=tmp_path/"a",tmp_path/"b"
    short="/tmp/staging/runtime/bin/python"
    long="/opt/clientflow/.server-rollback-"+("a"*36)+"/server-rollback-abcdefgh/payload/"+("x"*70)+"/runtime/bin/python"
    fixture(a,short)
    fixture(b,long,wrapper=True)
    x=relocation_evidence(a,MANIFEST,original_python=short)
    y=relocation_evidence(b,MANIFEST,original_python=long)
    assert x["relocated_runtime_sha256"]==y["relocated_runtime_sha256"]
    assert x["pre_relocation_hashes_verified"] and y["pre_relocation_hashes_verified"]
    assert x["original_runtime_sha256"]!=y["original_runtime_sha256"]
    with pytest.raises(txn.TransactionError,match="pre-relocation bytes"):
        normalize_record(b/"runtime",MANIFEST,original_python=short)
