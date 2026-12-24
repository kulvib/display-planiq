#!/usr/bin/env python3
"""Read the current independent Render observation using scoped GitHub OIDC.

No persistent signing key, user login, release writes, or claimed browser test.
An unavailable deployment/observation is pending, not physical PASS.
"""
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

AUDIENCE = "planiq-display-live-qualification-evidence"
ENDPOINT = "https://api.display.planiq.dk/api/clientflow/internal/live-qualification-evidence"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from service1.clientflow_qualification_summary import aggregate_counts  # noqa: E402

MAX_JSON = 16000
SNAPSHOT_BACKOFF = (20, 40)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def require(ok):
    if not ok:
        raise ValueError("Invalid live qualification evidence")


def read_json(request):
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        require(response.status == 200 and response.headers.get_content_type() == "application/json")
        raw = response.read(MAX_JSON + 1)
    require(0 < len(raw) <= MAX_JSON)
    result = json.loads(raw)
    require(isinstance(result, dict))
    return result


def fetch():
    url = urlsplit(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"])
    require(url.scheme == "https" and url.hostname and not url.username
            and not url.password and not url.fragment)
    query = parse_qsl(url.query, keep_blank_values=True)
    require(not any(k == "audience" for k, _ in query))
    address = urlunsplit(url._replace(query=urlencode(query + [("audience", AUDIENCE)])))
    credential = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    require(bool(credential))
    token = read_json(Request(address, headers={"Authorization": "Bearer " + credential,
                                                "Accept": "application/json"}))["value"]
    require(isinstance(token, str) and 0 < len(token) <= 16384)
    # Only the read-only, cached observation may be retried. Never replay
    # a browser challenge, a receipt submission or a different deployment.
    for attempt in range(len(SNAPSHOT_BACKOFF) + 1):
        try:
            return read_json(Request(ENDPOINT, data=b"", method="POST",
                                     headers={"Authorization": "Bearer " + token,
                                              "Accept": "application/json"}))
        except HTTPError as exc:
            if exc.code != 409:
                raise
            with exc:
                if attempt == len(SNAPSHOT_BACKOFF) or not _refresh_pending(exc):
                    return None
        print("LIVE_QUALIFICATION_SNAPSHOT=WAITING_FOR_REFRESH", flush=True)
        time.sleep(SNAPSHOT_BACKOFF[attempt])


def _refresh_pending(response):
    if response.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
        return False
    raw = response.read(257)
    if len(raw) > 256:
        return False
    try:
        return json.loads(raw.decode("utf-8")) == {"detail": "Fresh qualification observation pending"}
    except ValueError:
        return False


def validate(result, head):
    from service1.clientflow_qualification_evidence_snapshot import validate_browser_readiness
    from datetime import datetime, timezone

    required = {"mode", "runtime_commit", "source_commit", "release_id", "observed_at",
                "observed_client_count", "checks", "blockers", "all_required_checks_passed",
                "promotion_authorized", "deployment_authorized", "qualification_counts",
                "operator_browser_readiness"}
    optional = {"release_recovery", "qualification_scope", "kiosk_diagnostics", "calendar_diagnostics", "rd_diagnostics", "isolated_browser_read_receipts", "unattended_browser_candidate"}
    require(required <= set(result) <= required | optional)
    require(result.get("mode") == "read_only_oidc_qualification_evidence"
            and result.get("runtime_commit") == head
            and isinstance(result.get("source_commit"), str) and re.fullmatch(r"[a-f0-9]{40}", result["source_commit"])
            and isinstance(result.get("release_id"), str)
            and re.fullmatch(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*", result["release_id"]))
    observed = datetime.fromisoformat(result["observed_at"])
    require(observed.tzinfo is not None
            and 0 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 600)
    counts = aggregate_counts(result)
    require(result.get("qualification_counts") == counts)
    validate_browser_readiness(result["operator_browser_readiness"], counts["observed_clients"])
    return counts


def main():
    head = os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_REPOSITORY"] == "kulvib/display-planiq"
            and os.environ["GITHUB_REF"] == "refs/heads/main"
            and re.fullmatch(r"[a-f0-9]{40}", head))
    result = fetch()
    if result is None:
        print("LIVE_QUALIFICATION_EVIDENCE=PENDING")
        return 0
    counts = validate(result, head)
    path = Path(os.environ["RUNNER_TEMP"]) / "clientflow-live-qualification-evidence.json"
    with path.open("x", encoding="utf-8") as out:
        json.dump(result, out, sort_keys=True, allow_nan=False)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write("observed=true\n")
    print("LIVE_QUALIFICATION_EVIDENCE=OBSERVED_NOT_AUTHORIZED")
    print(json.dumps(counts, sort_keys=True))
    # validate() already enforces the exact allowlisted key state and bounded
    # aggregate historical receipt counts. Do not log any other snapshot data.
    print("OPERATOR_BROWSER_READINESS=" + json.dumps(
        result["operator_browser_readiness"], sort_keys=True, allow_nan=False))
    if "unattended_browser_candidate" in result:
        print("UNATTENDED_BROWSER_CANDIDATE=" + json.dumps(
            result["unattended_browser_candidate"], sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (HTTPError, OSError, ValueError, TypeError, KeyError) as exc:
        print("LIVE_QUALIFICATION_EVIDENCE=UNAVAILABLE:" + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
