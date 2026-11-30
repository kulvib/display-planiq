"""Frozen exact pre-registration source for historical qualification tests."""
import hashlib
import json
from pathlib import Path

BASELINE = Path(__file__).parent / "fixtures/clientflow_69f_prequalification_registry.json"


def baseline_bytes():
    raw = BASELINE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "26016fa5188ef86244ddba0d4e3e2dc9bd4252b885eebd7ecb09feab6ef5b1ad"
    return raw


def baseline_registry():
    return json.loads(baseline_bytes())


# The exact production register before 1254 rotation, including pending 1253.
PRE_ROTATION = Path(__file__).resolve().parents[2] / "backend/service1/clientflow_managed_release_registry_1252_closed.stage.json"


def pre_rotation_bytes():
    raw = PRE_ROTATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "607576b7fa1a10392e7f80886faf9509ead9862210092609b7dc9d52de58b6fa"
    return raw


def pre_rotation_registry():
    return json.loads(pre_rotation_bytes())


# Exact reviewed controller from af22ac72d88a85b42ab0addca0c0415151c276ad.
# Test data only: never substitute this for the live controller or repin a build.
def historical_1254_controller_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1254_update_controller.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "6357dad5ed3ea8f36ee5676e9a340c82b51abfed4529fa1fc6119f4cabb302c1"
    return raw
