"""Exercise the preactivation GUI on CI or the packaged GUI in a networkless guest."""

import json
import os
from pathlib import Path
import pwd
import runpy
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SIZE = (1920, 1080)
ACTIVE = Path("/opt/clientflow/active")
REGISTERED = os.environ.get("CF_LAB_RELEASE")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def gui():
    # GTK derives GType names from the Python module. The default <run_path> is invalid.
    program = (
        ACTIVE / "client-runtime/libexec/local-gui" if REGISTERED else ROOT / "client/libexec/local-gui"
    )
    code = runpy.run_path(str(program), run_name="clientflow_local_gui")
    app = code["ClientFlowApplication"]()
    loop = code["GLib"]
    seen = []
    errors = []

    def sample():
        try:
            window = app.window
            if window is None or not window.get_mapped():
                return True
            display = window.get_display()
            monitor = display.get_monitors().get_item(0).get_geometry()
            status = json.loads(code["GUI_STATUS_PATH"].read_bytes())
            require(display.__gtype__.name == "GdkWaylandDisplay", "Unexpected display backend")
            require((monitor.width, monitor.height) == SIZE, "Wrong logical dimensions")
            require(
                window.get_surface().get_mapped() and window.get_width() > 0 and window.get_height() > 0,
                "No visible GTK surface",
            )
            require(not window.get_deletable(), "Unlocked window")
            if REGISTERED:
                version, sequence = REGISTERED.removeprefix("clientflow-").split("-seq-")
                require(
                    not code["PREACTIVATION_MODE"]
                    and window.labels["client_id"].get_text() == "424242"
                    and window.labels["version"].get_text() == f"v{version} · seq {sequence}"
                    and window.labels["backend_sync"].get_text() == "Afventer sync"
                    and (
                        sequence != "1274"
                        or (
                            window.labels["backend"].get_text() == "Registreret / status afventer"
                            and window.labels["operational_status"].get_text()
                            == "Registreret – henter status"
                        )
                    ),
                    "Incorrect registered GUI identity or status unit",
                )
            else:
                require(
                    not window.start_button.get_sensitive() and not window.stop_button.get_sensitive(),
                    "Unlocked preactivation controls",
                )
            require(len(window.calendar_labels) == 7, "Missing calendar rows")
            require(
                status["pid"] == os.getpid() and status["state"] == "running" and not status["error"],
                "GUI failed its health check",
            )
            if not seen:
                seen.append(status["updated_at"])
                window.close()
                return True
            if status["updated_at"] <= seen[0]:
                return True
            seen.append(status["updated_at"])
        except Exception as exc:
            errors.append(exc)
        app.quit()
        return False

    loop.timeout_add(500, sample)
    loop.timeout_add_seconds(22, app.quit)
    result = app.run([])
    if errors:
        raise errors[0]
    require(result == 0 and len(seen) == 2, "GUI failed to refresh after close request")
    print("GNOME_GUI_MAPPED", os.getpid(), flush=True)


def session():
    environment = dict(os.environ)
    runtime = Path(environment["XDG_RUNTIME_DIR"])
    require(
        runtime.is_dir()
        and runtime.stat().st_uid == os.geteuid()
        and not runtime.stat().st_mode & 0o077
        and os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        and not (runtime / "wayland-0").exists(),
        "Non-private session",
    )
    detect = runpy.run_path(str(ROOT / "client/runtime/clientflow_runtime/display_resolution.py"))["detect"]
    options = subprocess.check_output(["gnome-shell", "--help-all"], text=True, timeout=10)
    args = ["gnome-shell", "--headless", "--virtual-monitor=1920x1080"]
    if "--wayland " in options:
        args.append("--wayland")
    if "--no-x11" in options:
        args.append("--no-x11")
    with subprocess.Popen(args, stdin=subprocess.DEVNULL) as shell:
        try:
            deadline = time.monotonic() + 50
            while time.monotonic() < deadline and shell.poll() is None:
                sockets = [p for p in runtime.glob("wayland-*") if p.is_socket()]
                if len(sockets) == 1:
                    state = detect(environment=environment)
                    if state["ok"] and (state["width"], state["height"]) == SIZE:
                        break
                time.sleep(0.5)
            else:
                raise RuntimeError("Mutter did not expose a 1920x1080 Wayland display")
            environment.update(
                GDK_BACKEND="wayland",
                GSK_RENDERER="cairo",
                WAYLAND_DISPLAY=sockets[0].name,
                CLIENTFLOW_GUI_STATUS_PATH=str(runtime / "status.json"),
                CLIENTFLOW_GUI_MODE="preactivation",
                CLIENTFLOW_PREACTIVATION_HANDOFF_PATH=str(runtime / "absent"),
                CLIENTFLOW_VERSION_PATH=str(ROOT / "client/VERSION"),
                CLIENTFLOW_RELEASE_INPUT_PATH=str(ROOT / "client/release/release-input.json"),
            )
            if REGISTERED:
                environment["CLIENTFLOW_GUI_MODE"] = "active"
                for key in ("CLIENTFLOW_VERSION_PATH", "CLIENTFLOW_RELEASE_INPUT_PATH"):
                    del environment[key]
            for _ in range(1 if REGISTERED else 2):
                subprocess.run(
                    [sys.executable, "-IB", __file__, "gui"], check=True, timeout=32, env=environment
                )
                require(shell.poll() is None and detect(environment=environment)["ok"], "Compositor lost")
            if REGISTERED:
                print("PR_GNOME_REGISTERED=" + REGISTERED, flush=True)
                return
            print(
                "PR_GNOME_GUI="
                + json.dumps(
                    dict(
                        size=SIZE,
                        launches=2,
                        preactivation=True,
                        commit=environment["GITHUB_SHA"],
                        counts_as_live=False,
                        desktop_matrix_complete=False,
                    )
                ),
                flush=True,
            )
        finally:
            if shell.poll() is None:
                shell.terminate()
                try:
                    shell.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    shell.kill()


def main():
    require(os.geteuid() != 0, "Unprivileged GUI required")
    if REGISTERED:
        require(
            ROOT == Path("/opt/cf-lab")
            and REGISTERED in {"clientflow-1.4.23-seq-1273", "clientflow-1.4.24-seq-1274"}
            and ACTIVE.resolve(strict=True) == Path("/opt/clientflow/releases") / REGISTERED
            and pwd.getpwuid(os.geteuid()).pw_name == "clientflow-kiosk"
            and {n.name for n in Path("/sys/class/net").iterdir()} == {"lo"}
            and subprocess.check_output(["systemd-detect-virt", "--vm"], timeout=5).strip() == b"kvm",
            "Wrong desktop guest",
        )
    else:
        require(
            os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "kulvib/display-planiq"
            and not Path("/etc/clientflow").exists()
            and not Path("/opt/clientflow").exists(),
            "Disposable GitHub runner required",
        )
    if sys.argv[1:] == ["gui"]:
        gui()
    elif sys.argv[1:] == ["session"]:
        session()
    else:
        require(
            not sys.argv[1:]
            and (
                REGISTERED
                or os.environ["GITHUB_SHA"]
                == subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
            ),
            "Wrong desktop source",
        )
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work) / "run"
            runtime.mkdir(mode=0o700)
            env = dict(
                PATH="/usr/bin:/bin",
                LANG="C.UTF-8",
                HOME=work,
                XDG_RUNTIME_DIR=str(runtime),
                XDG_SESSION_TYPE="wayland",
                XDG_CURRENT_DESKTOP="GNOME",
                GSETTINGS_BACKEND="memory",
                LIBGL_ALWAYS_SOFTWARE="1",
                GTK_A11Y="none",
                **(
                    {"CF_LAB_RELEASE": REGISTERED}
                    if REGISTERED
                    else {k: os.environ[k] for k in ("GITHUB_SHA", "GITHUB_ACTIONS", "GITHUB_REPOSITORY")}
                ),
            )
            subprocess.run(
                ["dbus-run-session", "--", sys.executable, "-IB", __file__, "session"],
                check=True,
                timeout=145,
                env=env,
                cwd=work,
            )


if __name__ == "__main__":
    main()
