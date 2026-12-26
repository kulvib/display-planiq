"""Exercise both retained hops in the same private installation with stock archive code."""

from pathlib import Path
import json
import subprocess
import tempfile
import os

from service1.clientflow_distribution_route import retained_route, next_hop
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint
from scripts.clientflow_legacy_preparation import checked_library

# No target code executes until the currently installed transaction has
# staged and activated it. Systemd remains confined to the separate KVM job.
HOP = r"""
from pathlib import Path
import json,sys,runpy,os
library,root,helper=map(Path,sys.argv[1:])
sys.path.insert(0,str(library))
from clientflow_release import transaction as tx
if not Path(tx.__file__).resolve().is_relative_to(library) or root==Path("/") or os.geteuid()==0:
    raise RuntimeError("Not a historical test")
config=json.load(sys.stdin)
client=runpy.run_path(str(helper))["Client"](config,library)
probe=runpy.run_path(str(helper))["runtime_health"]
layout=tx.Layout(root)
source,target=config["source"],config["target"]
sid,tid=source["target_release_id"],target["target_release_id"]
identity=layout.path("/etc/clientflow/identity.json")
def stage(path,snap):
    result=tx.stage_bundle(Path(path),release_id=snap["target_release_id"],layout=layout,expected_bundle_sha256=snap["bundle_sha256"])
    if result["status"]!="staged":raise RuntimeError("Unexpected stage")
if config["first"]:
    stage(config["origin"],source)
    state=tx.load_state(layout)
    state.update(active_release_id=sid,staged_release_id=None)
    layout.active.symlink_to("releases/"+sid)
    tx.save_state(layout,state)
    tx.atomic_write_json(identity,config["identity"],mode=0o600)
if tx._read_active_release_id(layout)!=sid or json.loads(identity.read_bytes())!=config["identity"]:raise RuntimeError("Wrong previous installation")
binding=dict(owner="update_clientflow",operation_id=client.operations[0],root=layout.path("/var/lib/clientflow/install-coordinator"))
tx.install_coordinator.claim(**binding)
stage(client.download(0),target)
apply,health=tx._apply_definitions,tx._health_check
def definitions(value,release):
    if value!=layout or release!=layout.releases/tid:raise RuntimeError("Unexpected definitions")
    return apply(value,release,kiosk_user="ci-kiosk",kiosk_uid=424243,client_id=424242)
def runtime(value,rid,*,timeout):
    health(value,rid,timeout=timeout)
    if rid!=tid or not probe(value,rid,target["target_version"],False):raise RuntimeError("Unhealthy")
def denied(*a,**kw):
    raise RuntimeError("Host operation denied")
tx._apply_definitions,tx._health_check,tx._run=definitions,runtime,denied
result=tx.activate_release(tid,layout=layout,expected_release_approval_reference=target["release_approval_reference"],expected_update_deployment_id=client.operations[0])
tx.install_coordinator.release(**binding)
if result["status"]!="active" or tx._read_active_release_id(layout)!=tid or json.loads(identity.read_bytes())!=config["identity"]:raise RuntimeError("Failed hop")
"""


def exercise(directory, plan, sid, root, commit):
    from scripts.clientflow_isolated_authority import authority
    from scripts.clientflow_legacy_preparation import match
    from clientflow_release import transaction as tx

    route = retained_route(plan, sid)
    helper = Path(__file__).with_name("clientflow_isolated_client.py").resolve()
    media = directory / "media"
    require(
        os.geteuid() != 0 and not os.getenv("GH_TOKEN") and not os.getenv("GITHUB_TOKEN"),
        "Unsafe route runner",
    )
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as tmp:
        layout = tx.Layout(Path(tmp))
        identity = dict(client_id=424242, kiosk_user="ci-kiosk")
        operations = []
        for i, source in enumerate([route["source"], route["via"]]):
            active = source["target_release_id"]
            target = next_hop(
                route,
                source,
                active=active,
                highest=source["target_release_sequence"],
                staged=None,
                busy=False,
            )
            tid = target["target_release_id"]
            library = checked_library(root, source)
            with (
                tempfile.TemporaryDirectory(dir="/tmp") as work,
                authority(Path(work), source, target, media / (tid + ".tar")) as (exchange, settings),
            ):
                config = dict(
                    source=source,
                    target=target,
                    first=i == 0,
                    origin=str(media / (sid + ".tar")),
                    identity=identity,
                    operations=exchange.operations,
                    binding=exchange.binding,
                    settings=settings,
                )
                subprocess.run(
                    [root / "runtime/bin/python", "-IB", "-c", HOP, library, layout.root, helper],
                    input=json.dumps(config),
                    cwd=work,
                    timeout=300,
                    text=True,
                    check=True,
                    env=dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", PIP_NO_INDEX="1"),
                )
                require(
                    not exchange.failed
                    and exchange.ticket is None
                    and exchange.downloads == 1
                    and not exchange.events,
                    "Unverified hop",
                )
                operations.append(exchange.operations[0])
            state = tx.load_state(layout)
            require(
                state["active_release_id"] == tid
                and state["previous_release_id"] == active
                and not state["staged_release_id"]
                and state["highest_release_sequence"] == target["target_release_sequence"]
                and len(state["installed"]) == i + 2,
                "Route changed high water or exceeded retention",
            )
            for snap in (route["source"], source, target):
                match(state["installed"][snap["target_release_id"]], snap)
            root = layout.releases / tid
        receipt = state["installed"][tid]
        tx._verify_prepared_runtime_seal(root, receipt, required=True)
        return dict(
            route_sha256=fingerprint(route),
            source=sid,
            commit=commit,
            operations=operations,
            seal=receipt["prepared_runtime_sha256"],
            permanent=3,
            downloads=2,
            host_health_simulated=True,
            deployment_authorized=False,
        )
