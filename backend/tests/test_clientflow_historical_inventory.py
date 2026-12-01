from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

import pytest

from service1.clientflow_historical_inventory import PATH, load_historical_inventory
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_rotation_inventory import reconcile_rotation_surveys


def fixture():
    registry = load_registry()
    active = registry["active"]["target_release_id"]
    previous = registry["active"]["source_release_id"]
    records = [{**row["snapshot"], "manifest_sha256": "a"*64}
               for row in registry["releases"]]
    records.extend({**row["snapshot"], "manifest_sha256": row["manifest_sha256"]}
                   for row in load_historical_inventory().values())
    floor = max(row["target_release_sequence"] for row in records)
    db = {"database_snapshot_complete": True, "blockers": [],
          "clients": {3: {"release_id": active, "evidence": "durable_installation"}}}
    inventory = {"active_release_id": active, "previous_release_id": previous,
                 "highest_release_sequence": floor, "records": records}
    now = datetime.now(timezone.utc)
    return registry, db, inventory, now


def reconcile(registry, db, inventory, now):
    digest = hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()
    report = {"schema_version": 1, "client_id": 3, "observed_at": now.isoformat(),
              "inventory": inventory, "inventory_sha256": digest, "deletion_authorized": False}
    return reconcile_rotation_surveys(registry, db, {3: report}, now=now)


def test_historical_records_account_for_local_inventory_but_create_no_authority():
    registry, db, inventory, now = fixture()
    before = deepcopy(registry)
    result = reconcile(registry, db, inventory, now)
    assert result["installed"] == {3: inventory["active_release_id"]}
    assert result["installed_high_water"] == {3: inventory["highest_release_sequence"]}
    assert registry == before
    assert result["trusted_collection_required"] is True
    assert result["deletion_authorized"] is False
    assert result["rotation_authorized"] is False


@pytest.mark.parametrize("change", ["manifest", "bytes", "previous", "active", "unknown", "duplicate", "floor"])
def test_historical_inventory_remains_fail_closed(change):
    registry, db, inventory, now = fixture()
    legacy = inventory["records"][-1]
    if change == "manifest":
        legacy["manifest_sha256"] = "0"*64
    elif change == "bytes":
        legacy["bundle_sha256"] = "0"*64
    elif change == "previous":
        inventory["previous_release_id"] = legacy["target_release_id"]
    elif change == "active":
        inventory["active_release_id"] = legacy["target_release_id"]
        db["clients"][3]["release_id"] = legacy["target_release_id"]
    elif change == "unknown":
        legacy["target_release_id"] = "clientflow-1.3.42-seq-1243"
    elif change == "duplicate":
        inventory["records"].append(deepcopy(legacy))
    elif change == "floor":
        inventory["highest_release_sequence"] += 1
    with pytest.raises(ValueError):
        reconcile(registry, db, inventory, now)


def test_historical_inventory_pin_rejects_modified_file(tmp_path):
    path = tmp_path / "historical.json"
    path.write_bytes(PATH.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="digest differs"):
        load_historical_inventory(path)
