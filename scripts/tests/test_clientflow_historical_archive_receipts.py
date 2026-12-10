from copy import deepcopy
import pytest

from scripts import verify_clientflow_historical_archive_receipts as historical


def endpoints():
    result = {}
    for row, proof in historical.receipts().values():
        snap = row["snapshot"]
        tag = proof["tag"]
        prefix = f"repos/{historical.archive.REPOSITORY}"
        result[f"{prefix}/releases/tags/{tag}"] = {
            "id": proof["github_release_id"], "tag_name": tag,
            "prerelease": True, "draft": False, "target_commitish": snap["source_commit"],
            "assets": [{"id": proof["asset_id"], "state": "uploaded",
                        "name": f"clientflow-approved-{snap['target_version']}-{snap['target_release_sequence']}.tar",
                        "size": snap["bundle_size"], "digest": "sha256:" + snap["bundle_sha256"]}]}
        result[f"{prefix}/git/ref/tags/{tag}"] = {
            "ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": snap["source_commit"]}}
    return result


def test_replays_all_four_historical_receipts_without_expiring_actions_run(monkeypatch):
    rows = historical.receipts()
    api = endpoints()
    seen = []
    def fetch(asset, path, size):
        seen.append(asset)
        path.write_bytes(b"fixture")
    def verify(path, row):
        proof = rows[row["snapshot"]["target_release_id"]][1]
        return {key: proof[key] for key in ("source_tree_sha256", "manifest_sha256")}
    monkeypatch.setattr(historical.archive, "verify_download", verify)
    report = historical.review(get=api.__getitem__, fetch=fetch)
    assert seen == [p["asset_id"] for _, p in rows.values()]
    assert len(report["verified"]) == 4
    assert all(p["fresh_archive_bytes_verified"] for p in report["verified"])
    assert not any(report[k] for k in historical.DENIED_AUTHORITY)


@pytest.mark.parametrize("change", ["release", "asset", "tag", "digest", "size", "manifest", "tree", "api_error"])
def test_historical_receipts_fail_closed_on_fresh_mismatch(monkeypatch, change):
    rows = historical.receipts()
    api = deepcopy(endpoints())
    release, tag = list(api)[:2]
    asset = api[release]["assets"][0]
    if change == "release":
        api[release]["id"] += 1
    if change == "asset":
        asset["id"] += 1
    if change == "tag":
        api[tag]["object"]["sha"] = "0"*40
    if change == "digest":
        asset["digest"] = "sha256:" + "0"*64
    if change == "size":
        asset["size"] += 1
    if change == "api_error":
        del api[release]
    def verify(path, row):
        proof = rows[row["snapshot"]["target_release_id"]][1]
        result = {key: proof[key] for key in ("source_tree_sha256", "manifest_sha256")}
        if change == "manifest":
            result["manifest_sha256"] = "0"*64
        if change == "tree":
            result["source_tree_sha256"] = "0"*64
        return result
    monkeypatch.setattr(historical.archive, "verify_download", verify)
    with pytest.raises((ValueError, KeyError)):
        historical.review(get=api.__getitem__, fetch=lambda asset, path, size: path.write_bytes(b"fixture"))


def test_receipt_digest_is_mandatory(tmp_path):
    path = tmp_path / historical.RECEIPT_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes((historical.ROOT / historical.RECEIPT_PATH).read_bytes() + b"\n")
    with pytest.raises(historical.archive.ArchiveDenied, match="digest"):
        historical.receipts(tmp_path)
