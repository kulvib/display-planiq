"""Create a historical policy fixture in a disposable CI worktree only.

The real candidate image is separately built and checked for fail-closed
activation. The ordinary Docker smoke uses this explicitly historical source
fixture, including a matching source ZIP and integrity manifest. Never use
this script for Render or a live checkout.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RENDER_SERVICE_ID"):
        raise SystemExit("CI fixture only")
    if len(sys.argv) != 2:
        raise SystemExit("Explicit disposable worktree required")
    root = Path(sys.argv[1]).resolve()
    runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve()
    if root.parent != runner_temp or root.name != "display-rotation-historical-fixture":
        raise SystemExit("Unexpected fixture path")
    assert (root / ".git").is_file()
    assert not subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"])
    registry = "backend/service1/clientflow_managed_release_registry.json"
    frozen = "backend/service1/clientflow_managed_release_registry_1252_closed.stage.json"
    loader = "backend/service1/clientflow_managed_release_registry.py"
    review = "backend/service1/clientflow_1254_rotation_review.json"
    startup = "scripts/clientflow_rotation_startup.py"
    old = (root / frozen).read_bytes()
    current = (root / registry).read_bytes()
    def sha(raw):
        return hashlib.sha256(raw).hexdigest()
    assert sha(old) == "607576b7fa1a10392e7f80886faf9509ead9862210092609b7dc9d52de58b6fa"
    data = json.loads((root / review).read_bytes())
    assert data["activation_enabled"] is True
    assert json.loads(old) == data["old_registry"]
    deployed = json.loads(current)
    # The real source now has the exact next private candidate registration.
    # The historical smoke fixture still exercises the immutable old edge.
    baseline = (root / "backend/service1/clientflow_managed_release_registry_1254_closed.stage.json").read_bytes()
    assert sha(baseline) == "096271a727fa6ca20753dc5ce2148b63ca7589a894a6f4aa17230ea6c687f8a5"
    assert json.loads(baseline) == data["new_registry"]
    candidate = (root / "backend/service1/clientflow_1255_successor_approval.json").read_bytes()
    assert sha(candidate) == "18d8cf2183add881b11aadff55adff0db460f73514234cc3b78425cc5f702689"
    expected = json.loads(baseline)
    expected["releases"].append(json.loads(candidate))
    expected["transitions"].append({"source_release_id": "clientflow-1.4.4-seq-1254",
        "target_release_id": "clientflow-1.4.5-seq-1255", "revision": 5})
    general = "backend/service1/clientflow_general_rotation_review.json"
    general_raw = (root / general).read_bytes()
    assert sha(general_raw) == "b55a3529a9397f79c7250780983a1e76f24eb4f8967c8fc52c9ada0801d095f5"
    general_data = json.loads(general_raw)
    assert general_data["old_registry"] == expected
    closed = general_data["new_registry"]
    next_review = "backend/service1/clientflow_next_rotation_review.json"
    next_raw = (root / next_review).read_bytes()
    next_data = json.loads(next_raw)
    assert next_data["old_registry"] == closed
    # The current release is the exact reviewed closed correction. Keep
    # the historical Docker fixture bound to its original predecessor.
    previous = next_data["new_registry"]
    def fingerprint(value):
        return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
    assert fingerprint(previous) == "541392831becfc15c55d4d68abdb9c8872a1ad8b5ae835dd443c8e7232985f72"
    # Resolve the current successor from the immutable chain, rather than
    # changing the historical smoke fixture when a new release is registered.
    sys.path[:0] = [str(root), str(root / "backend")]
    from service1.clientflow_fleet_review_chain import base_registry, reviewed_chain
    base = base_registry()
    assert fingerprint(base) == "08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
    assert deployed == reviewed_chain()[-1]["review"]["registry_draft"]
    assert base["releases"][:-1] == previous["releases"]
    assert base["transitions"][:-2] == previous["transitions"]
    assert general_data["activation_enabled"] is True
    assert deployed["active"]["enabled"] is False
    def replace_once(raw, before, after):
        assert raw.count(before) == 1
        return raw.replace(before, after)
    original_review = (root / review).read_bytes()
    data["activation_enabled"] = False
    data["activation_backup_review"] = None
    reviewed = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
    catalog = "backend/service1/clientflow_release_catalog.json"
    historic_catalog = (root / "backend/service1/clientflow_release_catalog_1252_closed.stage.json").read_bytes()
    assert sha(historic_catalog) == "5637e0c5de50c0310da4a2b4a3af150156a3903c452acdd5da2883e26e968c9c"
    assert sha((root / "backend/service1/clientflow_release_catalog_1254_closed.stage.json").read_bytes()) == "cb3785ea4e347f023f169207496b39f34babb09556880947a8294b11eb108757"
    assert sha((root / "backend/service1/clientflow_release_catalog_1255_closed.stage.json").read_bytes()) == "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4"
    assert sha((root / catalog).read_bytes()) == "bcf02e857debbc9279455a1833c50cef897899dc597d933c1da290245d93cf7d"
    selection = "backend/service1/clientflow_closed_selection.json"
    selected = (root / selection).read_bytes()
    assert sha(selected) == "ad9631668eb7a9895b47ee1ec44d13e523a587abab7e67f418322af88c03e66a"
    contents = {
        catalog: historic_catalog,
        registry: old,
        loader: replace_once((root / loader).read_bytes(), sha(current).encode(), sha(old).encode()),
        review: reviewed,
        startup: replace_once(replace_once((root / startup).read_bytes(),
            sha(original_review).encode(), sha(reviewed).encode()),
            ('GENERAL_REVIEW_SHA256 = "' + sha(general_raw) + '"').encode(),
            b"GENERAL_REVIEW_SHA256 = None"),
    }
    # The next restore-only pin is absent in this historical-only image.
    assert next_data["activation_enabled"] is True
    contents[startup] = replace_once(contents[startup],
        ('NEXT_REVIEW_SHA256 = "' + sha(next_raw) + '"').encode(),
        b"NEXT_REVIEW_SHA256 = None")
    manifest_path = root / "SHA256SUMS.txt"
    manifest = manifest_path.read_bytes()
    for name, new in contents.items():
        path = root / name
        before = path.read_bytes()
        manifest = replace_once(manifest, (sha(before) + "  " + name).encode(),
                                (sha(new) + "  " + name).encode())
        path.write_bytes(new)
    manifest = replace_once(manifest, (sha(general_raw) + "  " + general + "\n").encode(), b"")
    (root / general).unlink()
    manifest = replace_once(manifest, (sha(next_raw) + "  " + next_review + "\n").encode(), b"")
    (root / next_review).unlink()
    manifest = replace_once(manifest, (sha(selected) + "  " + selection + "\n").encode(), b"")
    (root / selection).unlink()
    manifest_path.write_bytes(manifest)
    print("DISPLAY_HISTORICAL_SMOKE_SOURCE_FIXTURE=READY")


if __name__ == "__main__":
    main()
