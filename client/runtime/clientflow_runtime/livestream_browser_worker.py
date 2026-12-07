"""One-shot unprivileged Chrome process in a private network namespace.

The worker has no domain credential, external network or kiosk profile. A
socket activation request contains a finite in-memory HLS snapshot and the
exact locked frontend assets. Only content-free presentation metrics return.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import tempfile
import threading
import time

from . import livestream_browser_protocol as wire
from .socket_activation import activated_socket

CHROME = Path("/usr/bin/google-chrome-stable")
HTML = b"""<!doctype html><meta charset="utf-8"><title>ClientFlow qualification</title>
<video muted playsinline style="width:640px;height:360px;object-fit:contain;background:#000"></video>
<script src="./hls.js"></script><script type="module" src="./proof.mjs"></script>"""
CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; media-src 'self' blob:; "
       "worker-src blob: 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")


def resource_ready():
    try:
        line = next(s for s in Path("/proc/meminfo").read_text().splitlines() if s.startswith("MemAvailable:"))
        return int(line.split()[1]) >= 1024*1024 and len(os.sched_getaffinity(0)) >= 2
    except (OSError,ValueError,StopIteration,AttributeError):
        return False


def trusted_chrome(binary):
    binary = Path(binary).resolve(strict=True)
    meta = binary.stat()
    if not binary.is_file() or meta.st_uid != 0 or meta.st_mode & 0o022 or not os.access(binary,os.X_OK):
        raise RuntimeError("Untrusted Chrome executable")
    return binary


def run_browser(header, assets, *, binary=CHROME, spawn=subprocess.Popen, check_resources=True,
                validate_binary=trusted_chrome):
    wire.validate_header(header)
    for item in header["assets"]:
        wire.verify_asset(item,assets[item["name"]])
    wire.require(set(assets)=={item["name"] for item in header["assets"]})
    if check_resources and not resource_ready():
        raise RuntimeError("Browser qualification resource reserve unavailable")
    binary = validate_binary(binary)
    prefix = "/" + secrets.token_hex(24) + "/"
    config = json.dumps({k:header[k] for k in ("nonce","width","height")}).encode("ascii")
    bodies = {**assets,"":HTML,"config.json":config}
    completed = threading.Event()
    result = []
    gate = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_args):
            pass
        def do_GET(self):
            if not self.path.startswith(prefix):
                self.send_error(404); return
            name = self.path[len(prefix):]
            body = bodies.get(name)
            if body is None:
                self.send_error(404); return
            mime = ("text/html" if not name else "application/javascript" if name.endswith((".js",".mjs"))
                else "application/json" if name.endswith(".json") else
                "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else
                "video/mp2t" if name.endswith(".ts") else "video/mp4")
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Security-Policy",CSP)
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            if self.path != prefix+"result":
                self.send_error(404); return
            try:
                size = int(self.headers.get("Content-Length","0"))
                wire.require(0 < size <= 4096 and self.headers.get("Content-Type") == "application/json")
                payload = json.loads(self.rfile.read(size))
                wire.require(set(payload)=={"nonce","metrics"} and payload["nonce"]==header["nonce"])
                metrics = wire.validate_metrics(payload["metrics"],header)
                with gate:
                    wire.require(not result)
                    result.append(metrics)
                    completed.set()
                self.send_response(204)
                self.end_headers()
            except (ValueError,TypeError,KeyError,OSError):
                self.send_error(400)

    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix="clientflow-browser-qualification-") as directory:
            path = Path(directory)
            for name in ("config","cache","data","home"):
                (path/name).mkdir(mode=0o700)
            environment = {"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(path/"home"),
                "XDG_CONFIG_HOME":str(path/"config"),"XDG_CACHE_HOME":str(path/"cache"),
                "XDG_DATA_HOME":str(path/"data")}
            # No --no-sandbox, remote debugging port, human profile, arbitrary
            # navigation or credentials. PrivateNetwork=yes is the outer fence.
            command = [str(binary),"--headless=new","--disable-gpu","--disable-dev-shm-usage",
                "--disable-background-networking","--disable-component-update","--disable-sync",
                "--disable-breakpad","--no-first-run","--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required","--window-size=800,600",
                "--user-data-dir="+str(path/"profile"),
                f"http://127.0.0.1:{server.server_port}{prefix}"]
            try:
                process = spawn(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,env=environment,start_new_session=True,close_fds=True)
                deadline = time.monotonic()+26
                while not completed.wait(.1):
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Actual Chromium playback not observed")
                return {"job_id":header["job_id"],"nonce":header["nonce"],
                    "generation_id":header["generation_id"],"asset_sha256":wire.asset_fingerprint(header),
                    "metrics":result[0]}
            finally:
                if process is not None:
                    try:
                        os.killpg(process.pid,signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
                    try:
                        os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=3)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def main():
    server = activated_socket()
    with server:
        server.settimeout(10)
        try:
            connection,_ = server.accept()
        except TimeoutError:
            return 0
        with connection:
            connection.settimeout(12)
            try:
                header = wire.validate_header(wire.read_json(connection))
                assets = {}
                deadline = time.monotonic()+15
                for item in header["assets"]:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Local qualification asset transfer expired")
                    assets[item["name"]] = wire.verify_asset(item,wire.recv_exact(connection,item["size"]))
                result = run_browser(header,assets)
                wire.send_json(connection,{"ok":True,"result":result})
            except (ValueError,TypeError,KeyError,RuntimeError,OSError,subprocess.SubprocessError):
                try:
                    wire.send_json(connection,{"ok":False})
                except OSError:
                    pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
