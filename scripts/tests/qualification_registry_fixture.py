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
