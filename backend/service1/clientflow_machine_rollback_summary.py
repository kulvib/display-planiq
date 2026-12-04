"""Bounded machine rollback observation logging; no runtime or script dependencies."""

STATES = frozenset({"waiting_installation", "waiting_quiescence", "waiting_inventory",
                    "unverified", "observed"})
BLOCKERS = frozenset({"source_protocol_closed", "exact_pair_not_reviewed",
    "forward_edge_missing", "reinstall_protocol_closed", "signer_not_verified",
    "local_payload_requires_verification"})


def log_summary(report):
    """Bounded diagnostic output: no raw inventory, credentials, or key bytes."""
    if (not isinstance(report, dict) or set(report) != {
            "state","candidates","rollback_authorized","reinstall_authorized"}
            or report["state"] not in STATES or report["rollback_authorized"] is not False
            or report["reinstall_authorized"] is not False
            or not isinstance(report["candidates"],list) or len(report["candidates"]) > 128
            or (report["state"] != "observed" and report["candidates"])):
        raise ValueError("Invalid rollback observation")
    rows = report["candidates"]
    if any(not isinstance(row,dict) or set(row) != {"sequence","source","local_reported","blockers"}
        or type(row["sequence"]) is not int or not 0 < row["sequence"] <= 2147483647
        or row["source"] not in {"server","local"} or type(row["local_reported"]) is not bool
        or not isinstance(row["blockers"],list) or len(row["blockers"]) > len(BLOCKERS)
        or any(not isinstance(b,str) or b not in BLOCKERS for b in row["blockers"])
        for row in rows):
        raise ValueError("Invalid rollback candidate observation")
    if len({row["sequence"] for row in rows}) != len(rows):
        raise ValueError("Duplicate rollback candidate")
    return ";".join(str(row["sequence"])+":"+row["source"]+":"+(",".join(row["blockers"]) or "none")
                    for row in rows) or "none"

