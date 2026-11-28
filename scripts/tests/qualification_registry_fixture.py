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
