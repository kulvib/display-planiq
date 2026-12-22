"""Credential-free local Control Room browser execution core.

Only call from the dedicated socket-activated, private-network worker.
The asynchronous caller supplies the next exact server projection, not a
credential, lease, arbitrary URL or script. No physical gate authority.
"""
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import socket
import struct
import subprocess
import tempfile
import threading
import time
import sys

from websockets.legacy.client import connect

from .browser_document import _rpc, _frame, _url_identity
from .livestream_browser_worker import CHROME, resource_ready, trusted_chrome
from .local_control_room_assets import ENTRY, OBSERVER, MAX_FILES, MAX_ARCHIVE, asset_name, require
from .native_rdp_qualification_worker import wait_cdp, retire
from .native_rdp_qualification_wire import Wire
from .socket_activation import activated_socket
from .local_control_room_wire import validate_job, decode_projection, projection_digest, validate_result, validate_domains

READ_PATH = "/control-projection.json"
MAX_PROJECTION = 16384
MIN_REFRESH = 20
MAX_READ_ATTEMPTS = 16
FLAGS = {"browser_qualification", "physical_qualification", "deployment_authorized", "promotion_authorized"}
SCOPE_KEYS = {"runtime_commit", "source_commit", "release_id", "client_id", "epoch"}


def exact_keys(value, keys):
    require(isinstance(value, dict) and set(value) == set(keys))


def encode_projection(value, sequence):
    # Strict allowlist before a private response can be handed to Chrome.
    exact_keys(value, FLAGS | {"schema_version", "scope", "sequence", "sampled_at", "control", "private_fields", "media"})
    require(type(value["schema_version"]) is int and value["schema_version"] == 2
            and type(value["sequence"]) is int and value["sequence"] == sequence
            and all(value[k] is False for k in FLAGS))
    exact_keys(value["scope"], SCOPE_KEYS)
    exact_keys(value["private_fields"], {"active_network_type", "active_network_ip",
                                         "active_network_interface", "kiosk_url"})
    require(all(isinstance(v, str) and 0 < len(v) <= 2048 for v in value["private_fields"].values()))
    exact_keys(value["media"], {"generation_id", "generation_state", "generation_current",
                               "agent_fresh", "media_recent", "producer_state", "last_manifest_at",
                               "last_upload_at", "agent_reported_at", "sequence"})
    control = value["control"]
    exact_keys(control, {"client_id", "client_version", "ubuntu_version", "network_status",
                         "network_has_connection", "browser_fullscreen", "system_timezone",
                         "ntp_enabled", "ntp_synchronized", "browser_refresh_interval_sec",
                         "presence", "diagnostics", "ubuntu_update_inventory", "firmware"})
    exact_keys(control["presence"], {"is_online", "system", "status"})
    exact_keys(control["presence"]["system"], {"is_online"})
    exact_keys(control["presence"]["status"], {"reported_at", "status_reported_at"})
    exact_keys(control["diagnostics"], {"uptime", "updated_at", "client_time_utc", "services"})
    exact_keys(control["diagnostics"]["services"], {"service_clientflow_status", "service_browser_guard_status",
                                                   "service_remote_terminal_status", "service_remote_desktop_status"})
    exact_keys(control["ubuntu_update_inventory"], {"state", "error", "update_count"})
    exact_keys(control["firmware"], {"supported", "error", "stale", "update_count", "update_available"})
    raw = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    require(0 < len(raw) <= MAX_PROJECTION)
    return raw


class LocalReads:
    def __init__(self, first, read_second, loop):
        self.first = encode_projection(first, 1)
        self.scope = first["scope"].copy()
        self.read_second = read_second
        self.loop = loop
        self.lock = threading.Lock()
        self.first_at = None
        self.first_observed = False
        self.last = None
        self.attempts = 0

    def read(self):
        with self.lock:
            if self.first_at is None:
                self.first_at = time.monotonic()
                return 200, self.first
            if self.last is not None or self.attempts >= MAX_READ_ATTEMPTS:
                return 403, b""
            if not self.first_observed or time.monotonic() - self.first_at < MIN_REFRESH:
                return 409, b""
            self.attempts += 1
            future = asyncio.run_coroutine_threadsafe(self.read_second(), self.loop)
            try:
                value = future.result(timeout=8)
            except FutureTimeout:
                future.cancel()
                raise ValueError("Local measured read timed out") from None
            if value is None:
                return 409, b""
            require(value["scope"] == self.scope)
            self.last = encode_projection(value, 2)
            return 200, self.last

    def mark_first(self):
        with self.lock:
            require(self.first_at is not None and not self.first_observed)
            self.first_observed = True


class PrivateServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def handle_error(self, request, client_address):
        # Never log raw request, private response or exception details.
        pass


def local_server(assets, reads):
    require(ENTRY in assets and OBSERVER in assets and 0 < len(assets) <= MAX_FILES
            and all(asset_name(k) and type(v) is bytes and len(v) > 0 for k, v in assets.items())
            and sum(map(len, assets.values())) <= MAX_ARCHIVE)
    bodies = {"/"+k: v for k, v in assets.items() if k != OBSERVER}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if (self.headers.get_all("Host") != [f"localhost:{self.server.server_port}"]
                    or self.headers.get("Authorization") is not None or self.headers.get("Cookie") is not None
                    or self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0"):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                if self.path == READ_PATH:
                    status, raw = reads.read()
                    mime = "application/json"
                elif self.path in bodies:
                    status, raw = 200, bodies[self.path]
                    mime = ("text/html; charset=utf-8" if self.path.endswith(".html") else
                            "text/css" if self.path.endswith(".css") else "application/javascript")
                else:
                    status, raw, mime = 404, b"", "text/plain"
            except Exception:
                status, raw, mime = 503, b"", "text/plain"
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                             "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                             "base-uri 'none'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if raw:
                self.wfile.write(raw)

    return PrivateServer(("127.0.0.1", 0), Handler)


async def render_check(ws, observer, context, projection, url, *, deadline):
    expression = ("(()=>{" + observer + "\nreturn ClientFlowLocalObservation.observeDomains("
                  + projection.decode("ascii") + "," + json.dumps(url) + ");})()")
    while time.monotonic() < deadline:
        result = await _rpc(ws, 20, "Runtime.evaluate", {"expression": expression,
                            "contextId": context, "returnByValue": True, "silent": True})
        require("exceptionDetails" not in result)
        value = result.get("result", {}).get("value")
        if isinstance(value, dict):
            try:
                return validate_domains(value)
            except ValueError:
                pass
        await asyncio.sleep(.2)
    raise ValueError("Local Control Room render not observed")


async def run_browser(assets, first, read_second, *, deadline, startup_timeout=35):
    require(os.geteuid() != 0 and resource_ready()
            and type(startup_timeout) is int and 1 <= startup_timeout <= 90
            and 0 < deadline-time.monotonic() <= 180)
    chrome = trusted_chrome(CHROME)
    reads = LocalReads(first, read_second, asyncio.get_running_loop())
    observer = assets[OBSERVER].decode("utf-8")
    require(0 < len(observer) <= 262144)
    server = local_server(assets, reads)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    url = f"http://localhost:{server.server_port}/{ENTRY}"
    try:
        async with asyncio.timeout_at(deadline):
            with tempfile.TemporaryDirectory(prefix="clientflow-local-control-") as directory:
                root = Path(directory)
                for name in ("config", "cache", "data", "home"):
                    (root/name).mkdir(mode=0o700)
                profile = root/"profile"
                environment = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(root/"home"),
                               "XDG_CONFIG_HOME": str(root/"config"), "XDG_CACHE_HOME": str(root/"cache"),
                               "XDG_DATA_HOME": str(root/"data")}
                process = subprocess.Popen([str(chrome), "--headless=new", "--disable-gpu",
                    "--disable-dev-shm-usage", "--disable-background-networking", "--disable-component-update",
                    "--disable-sync", "--disable-breakpad", "--no-first-run", "--no-default-browser-check",
                    "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                    "--window-size=1280,1200", "--remote-debugging-address=127.0.0.1",
                    "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env=environment, start_new_session=True, close_fds=True)
                try:
                    address = await wait_cdp(process, profile, "about:blank", startup_timeout=startup_timeout)
                    async with connect(address, open_timeout=2, close_timeout=1, max_size=65536) as ws:
                        before = (await _rpc(ws, 1, "Page.getFrameTree"))["frameTree"]
                        blank = before["frame"]
                        require(blank.get("url") == "about:blank" and not blank.get("parentId")
                                and not before.get("childFrames"))
                        nav = await _rpc(ws, 2, "Page.navigate", {"url": url})
                        require(not nav.get("errorText") and not nav.get("isDownload")
                                and nav.get("frameId") == blank["id"]
                                and isinstance(nav.get("loaderId"), str) and nav["loaderId"])
                        expected = (blank["id"], nav["loaderId"], _url_identity(url))
                        require(await wait_cdp(process, profile, url, startup_timeout=startup_timeout) == address)
                        require(_frame(await _rpc(ws, 3, "Page.getFrameTree")) == expected)
                        world = await _rpc(ws, 4, "Page.createIsolatedWorld",
                                           {"frameId": blank["id"], "worldName": "clientflow-local-control-observation"})
                        context = world["executionContextId"]
                        require(type(context) is int and context > 0)
                        first_domains = await render_check(ws, observer, context, reads.first, url,
                                           deadline=min(deadline, time.monotonic()+18))
                        require(_frame(await _rpc(ws, 23, "Page.getFrameTree")) == expected)
                        reads.mark_first()
                        while reads.last is None:
                            require(process.poll() is None)
                            await asyncio.sleep(.2)
                        last_domains = await render_check(ws, observer, context, reads.last, url,
                                           deadline=min(deadline, time.monotonic()+10))
                        expression = ("(()=>{" + observer + "\nreturn ClientFlowLocalObservation.pair("
                                      + reads.first.decode("ascii") + "," + reads.last.decode("ascii") + ");})()")
                        pair = await _rpc(ws, 21, "Runtime.evaluate", {"expression": expression,
                                          "contextId": context, "returnByValue": True, "silent": True})
                        require("exceptionDetails" not in pair and pair.get("result", {}).get("value") is True
                                and _frame(await _rpc(ws, 22, "Page.getFrameTree")) == expected)
                finally:
                    await asyncio.to_thread(retire, process)
            require(not root.exists())
    finally:
        await asyncio.to_thread(server.shutdown)
        thread.join(timeout=3)
        server.server_close()
        require(not thread.is_alive())
    return {"schema_version": 2, "first_domains": first_domains, "last_domains": last_domains,
            "same_document_verified": True,
            "rendered_first": True, "rendered_second": True, "measured_pair": True,
            "cleanup_verified": True, "browser_qualification": False, "physical_qualification": False,
            "deployment_authorized": False, "promotion_authorized": False,
            "first_projection_sha256": projection_digest(json.loads(reads.first)),
            "last_projection_sha256": projection_digest(json.loads(reads.last))}


async def serve_job(wire, *, startup_timeout=35):
    header = validate_job(await wire.expect("local_control_job",
        ("asset_size", "asset_sha256", "deadline"), timeout=5))
    async with asyncio.timeout_at(header["deadline"]):
        raw = await asyncio.wait_for(wire.reader.readexactly(header["asset_size"]), timeout=15)
        from .local_control_room_assets import validate_archive
        assets = validate_archive(raw, size=header["asset_size"], sha256=header["asset_sha256"])
        del raw
        first = decode_projection(await asyncio.wait_for(wire.recv(), timeout=5), 1)
        encode_projection(first, 1)

        async def read_second():
            await wire.send({"type": "read_second"})
            value = await asyncio.wait_for(wire.recv(), timeout=7)
            if value == {"type": "pending"}:
                return None
            last = decode_projection(value, 2)
            encode_projection(last, 2)
            return last

        result = validate_result(await run_browser(assets, first, read_second,
            deadline=header["deadline"], startup_timeout=startup_timeout))
        await wire.send({"type": "local_control_result", "result": result})


async def accept_job(server):
    server.setblocking(False)
    connection, _ = await asyncio.wait_for(asyncio.get_running_loop().sock_accept(server), timeout=10)
    try:
        uid = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        require(uid == pwd.getpwnam("clientflow-status").pw_uid and uid != 0)
        reader, writer = await asyncio.open_connection(sock=connection)
    except BaseException:
        connection.close()
        raise
    wire = Wire(reader, writer)
    try:
        await serve_job(wire)
    finally:
        await wire.close()


def main():
    with activated_socket() as server:
        try:
            asyncio.run(accept_job(server))
        except Exception:
            print("CLIENTFLOW_LOCAL_CONTROL_WORKER=FAILED", file=sys.stderr, flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
