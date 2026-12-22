#!/usr/bin/env python3
"""Read-only, fail-closed calendar impact assessment for exact qualification evidence.

Compares *both* the installed bundle source and deployed server/frontend source
to the independently observed, reviewed historical calendar baseline. This is
a review aid, never release authorization or current calendar PASS.
"""
from pathlib import Path
import json
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from service1.clientflow_qualification_summary import qualification_tracks  # noqa: E402

BASELINE_RELEASE = "clientflow-1.4.20-seq-1270"
BASELINE_SOURCE = "3f20487c2c957b453435f290115d79a5cc80ff54"
BASELINE_RUNTIME = "0019945a9107533b784cb674980d2f81faa3ce98"
REPOSITORY = "https://github.com/kulvib/display-planiq.git"
SHA = re.compile(r"[a-f0-9]{40}\Z")
RELEASE = re.compile(r"clientflow-(\d+\.\d+\.\d+)-seq-([1-9]\d*)\Z")
VERSION = re.compile(r"\d+\.\d+\.\d+\Z")
MAX_TREE_BYTES = 4_000_000
MAX_ENTRIES = 20_000
METADATA = frozenset({"client/VERSION", "client/release/release-input.json"})
SAFE_TOOLS = frozenset({
    "scripts/clientflow_qualification_control_room.py",
    "scripts/clientflow_qualification_release_administration.py",
    "frontend/scripts/liveOperatorAdministrativeEvidence.mjs",
    "frontend/scripts/liveOperatorQualificationContract.mjs",
    "frontend/scripts/liveOperatorSigningKey.mjs",
    "frontend/scripts/runLiveOperatorQualification.mjs",
})
# No client runtime, backend application, dependencies, API/DB, shared
# lifecycle, build/package, deployment or CI workflow prefix is exempt.
# Version-only metadata is handled separately, not by pathname alone.


class ImpactUnavailable(ValueError):
    pass


def require(ok):
    if not ok:
        raise ImpactUnavailable("Exact calendar impact unavailable")


def git(repo, *args, timeout=10, maximum=MAX_TREE_BYTES):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_LFS_SKIP_SMUDGE="1")
    result = subprocess.run(["git", "-C", str(repo), *args], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=timeout)
    require(len(result.stdout) <= maximum)
    return result.stdout


def exact_commit(repo, commit):
    require(isinstance(commit, str) and SHA.fullmatch(commit))
    require(git(repo, "cat-file", "-t", commit, maximum=32) == b"commit\n")
    require(git(repo, "rev-parse", "--verify", commit, maximum=64).decode().strip() == commit)


def ensure_commits(repo, commits):
    missing = []
    for commit in sorted(set(commits)):
        require(isinstance(commit, str) and SHA.fullmatch(commit))
        try:
            exact_commit(repo, commit)
        except subprocess.CalledProcessError:
            missing.append(commit)
    if missing:
        # Fixed public remote, exact immutable commit IDs, no checkout,
        # recursion, user-defined remote, broad history fetch or tag update.
        git(repo, "-c", "protocol.file.allow=never", "fetch", "--depth=1", "--no-tags",
            "--no-recurse-submodules", "--no-write-fetch-head", REPOSITORY, *missing,
            timeout=30, maximum=4096)
    for commit in commits:
        exact_commit(repo, commit)


def tree(repo, commit):
    exact_commit(repo, commit)
    raw = git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)
    require(not raw or raw.endswith(b"\0"))
    items = {}
    for entry in raw.split(b"\0")[:-1]:
        fields, path = entry.split(b"\t", 1)
        mode, kind, oid = fields.decode("ascii").split(" ")
        name = path.decode("utf-8")
        require(name and len(name) <= 1024 and name not in items
                and all(part not in ("", ".", "..") for part in name.split("/"))
                and SHA.fullmatch(oid))
        items[name] = (mode, kind, oid)
    require(len(items) <= MAX_ENTRIES)
    return items


def regular(entry):
    return entry is None or entry[:2] == ("100644", "blob")


def safe_path(name, old, new):
    if not regular(old) or not regular(new):
        return False
    if name == "SHA256SUMS.txt" or name in SAFE_TOOLS:
        return True
    if name.startswith("docs/") and name.endswith(".md"):
        return True
    # Narrowly scoped source-only test code, not fixtures, generated assets,
    # scripts with other names, workflow definitions or shared dependencies.
    return (name.startswith(("backend/tests/", "scripts/tests/"))
            and Path(name).name.startswith("test_") and name.endswith(".py"))


def blob(repo, inventory, name):
    item = inventory.get(name)
    require(item is not None and regular(item))
    return git(repo, "cat-file", "blob", item[2], maximum=4096)


def distinct_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def metadata(repo, inventory):
    raw_version = blob(repo, inventory, "client/VERSION").decode("ascii")
    version = raw_version.removesuffix("\n")
    require(VERSION.fullmatch(version) and raw_version == version + "\n")
    value = json.loads(blob(repo, inventory, "client/release/release-input.json"),
                       object_pairs_hook=distinct_pairs)
    require(isinstance(value, dict) and set(value) == {"schema_version", "release_sequence",
        "minimum_ubuntu_lts", "architecture", "runtime_python"}
        and type(value["schema_version"]) is int and value["schema_version"] == 1
        and type(value["release_sequence"]) is int and value["release_sequence"] > 0
        and all(isinstance(value[k], str) for k in ("minimum_ubuntu_lts", "architecture", "runtime_python")))
    return version, value


def release_matches(repo, inventory, release):
    m = RELEASE.fullmatch(release)
    require(m is not None)
    version, data = metadata(repo, inventory)
    require(version == m[1] and data["release_sequence"] == int(m[2]))


def comparison(repo, old, new):
    changed = {p for p in set(old) | set(new) if old.get(p) != new.get(p)}
    unsafe = {p for p in changed - METADATA if not safe_path(p, old.get(p), new.get(p))}
    if changed & METADATA:
        before_version, before = metadata(repo, old)
        after_version, after = metadata(repo, new)
        before_seq, after_seq = before.pop("release_sequence"), after.pop("release_sequence")
        # Only a paired increasing version/sequence change, with identical
        # platform and runtime inputs, may be classified as metadata-only.
        if (changed & METADATA != METADATA or before != after or after_seq <= before_seq
                or tuple(map(int, after_version.split("."))) <= tuple(map(int, before_version.split(".")))):
            unsafe.update(changed & METADATA)
    return len(changed), len(unsafe)


def classify(repo, source, runtime, release, *, baseline_source=BASELINE_SOURCE,
             baseline_runtime=BASELINE_RUNTIME, baseline_release=BASELINE_RELEASE):
    """Complete immutable tree comparison; unknown paths require fresh evidence."""
    counts = {"source_changes": 0, "source_risk": 0, "runtime_changes": 0, "runtime_risk": 0}
    try:
        # Only the canonical workflow calls ensure_commits. A failed or partial
        # comparison can never become an unaffected result.
        commits = {baseline_source, baseline_runtime, source, runtime}
        inventories = {sha: tree(repo, sha) for sha in commits}
        release_matches(repo, inventories[baseline_source], baseline_release)
        release_matches(repo, inventories[source], release)
        for label, base, head in (("source", baseline_source, source),
                                  ("runtime", baseline_runtime, runtime)):
            changes, risk = comparison(repo, inventories[base], inventories[head])
            counts[label + "_changes"], counts[label + "_risk"] = changes, risk
        state = "retest_required" if counts["source_risk"] or counts["runtime_risk"] else "unchanged"
    except (ImpactUnavailable, subprocess.SubprocessError, OSError, UnicodeError, ValueError, TypeError):
        return {"state": "unavailable"}
    return {"state": state, **counts}


def validate_impact(impact):
    require(isinstance(impact, dict))
    state = impact.get("state")
    if state in ("not_needed", "unavailable"):
        require(set(impact) == {"state"})
        return
    require(state in ("unchanged", "retest_required")
            and set(impact) == {"state", "source_changes", "source_risk", "runtime_changes", "runtime_risk"})
    for key in ("source", "runtime"):
        changes, risk = impact[key + "_changes"], impact[key + "_risk"]
        require(type(changes) is int and type(risk) is int and 0 <= risk <= changes <= 2 * MAX_ENTRIES)
    require((state == "unchanged") == (impact["source_risk"] == impact["runtime_risk"] == 0))


def assess(report, impact):
    validate_impact(impact)
    tracks = qualification_tracks(report)
    state = tracks["calendar"]["state"]
    ordinary = tracks["ordinary"]["all_observed_pass"]
    # A recorded real failure cannot be deferred, even when source was
    # unaffected. Unknown impact is never an exemption. No pending result
    # is rewritten as PASS, and the historical baseline is not current proof.
    deferred = ordinary and state == "not_observed" and impact["state"] == "unchanged"
    return {"schema_version": 1, "mode": "read_only_calendar_impact_review",
            "release_id": report["release_id"], "source_commit": report["source_commit"],
            "runtime_commit": report["runtime_commit"], "observed_at": report["observed_at"],
            "baseline_release": BASELINE_RELEASE, "baseline_source": BASELINE_SOURCE,
            "baseline_runtime": BASELINE_RUNTIME,
            "ordinary": tracks["ordinary"], "calendar": tracks["calendar"], "impact": impact,
            "calendar_deferred": deferred, "qualification_review_complete": ordinary and (state == "pass" or deferred),
            "full_observation_pass": tracks["full_observation_pass"],
            "promotion_authorized": False, "deployment_authorized": False}


def main():
    # Consume only the same-job evidence just obtained from scoped Render
    # OIDC. Revalidate exact deployed main, freshness, complete gate counts.
    from scripts.clientflow_live_qualification_evidence import validate
    require(os.environ["GITHUB_REPOSITORY"] == "kulvib/display-planiq"
            and os.environ["GITHUB_REF"] == "refs/heads/main")
    head = os.environ["GITHUB_SHA"]
    require(SHA.fullmatch(head) and git(ROOT, "rev-parse", "HEAD", maximum=64).decode().strip() == head)
    base = Path(os.environ["RUNNER_TEMP"])
    with (base / "clientflow-live-qualification-evidence.json").open("rb") as f:
        raw = f.read(16001)
    require(0 < len(raw) <= 16000)
    report = json.loads(raw, object_pairs_hook=distinct_pairs)
    validate(report, head)
    tracks = qualification_tracks(report)
    impact = {"state": "not_needed"}
    if tracks["ordinary"]["all_observed_pass"] and tracks["calendar"]["state"] == "not_observed":
        try:
            ensure_commits(ROOT, (BASELINE_SOURCE, BASELINE_RUNTIME, report["source_commit"], head))
            impact = classify(ROOT, report["source_commit"], head, report["release_id"])
        except (ImpactUnavailable, OSError, subprocess.SubprocessError, ValueError):
            impact = {"state": "unavailable"}
    # Tree retrieval can take time. Do not retain a stale decision.
    validate(report, head)
    review = assess(report, impact)
    with (base / "clientflow-calendar-impact-review.json").open("x", encoding="utf-8") as f:
        json.dump(review, f, sort_keys=True, allow_nan=False)
    print("CALENDAR_IMPACT_REVIEW=" + json.dumps({
        "impact": impact["state"], "calendar": review["calendar"]["state"],
        "calendar_deferred": review["calendar_deferred"],
        "qualification_review_complete": review["qualification_review_complete"],
        "promotion_authorized": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ImpactUnavailable, OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
        print("CALENDAR_IMPACT_REVIEW=UNAVAILABLE:" + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
