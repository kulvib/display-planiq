"""Resolve Ubuntu packages against the pinned cloud image. No host mounts or package installs."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

PACKAGES = (
    "gnome-shell",
    "gnome-settings-daemon",
    "gdm3",
    "ubuntu-session",
    "dbus-user-session",
    "libpam-systemd",
    "kbd",
    "sudo",
    "xdg-utils",
    "libgl1-mesa-dri",
    "dbus-daemon",
    "libglib2.0-bin",
    "gir1.2-gdkpixbuf-2.0",
    "fonts-dejavu-core",
)


def inventory(directory):
    files = sorted(directory.iterdir())
    require(0 < len(files) <= 1200, "Invalid desktop package count")
    entries = {}
    total = 0
    for i, file in enumerate(files):
        info = file.lstat()
        total += info.st_size
        require(
            file.name == f"{i:04d}.deb"
            and stat.S_ISREG(info.st_mode)
            and info.st_size > 0
            and total <= 1024**3,
            "Unexpected desktop media",
        )
        with file.open("rb") as handle:
            entries[file.name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return fingerprint(entries)


def root_extent(table):
    require(
        table["label"] == "gpt" and table["unit"] == "sectors" and table["sectorsize"] == 512,
        "Unexpected Ubuntu partition table",
    )
    # Canonical's cloud root partition is the only multi-GiB filesystem.
    (root,) = [p for p in table["partitions"] if p["size"] >= 2 * 1024**3 // 512]
    offset, size = root["start"] * 512, root["size"] * 512
    require(0 < offset < offset + size <= 12 * 1024**3, "Unexpected root extent")
    return offset, size


def platform_packages(status):
    lock = Path(__file__).resolve().parents[1] / "client/release/runtime-platform-inputs.lock.json"
    host = json.loads(lock.read_bytes())["host_requirements"]
    names = [row["package"] for row in host["packages"]]
    require(
        host["version_id"] == "26.04"
        and host["architecture"] == "amd64"
        and names
        and all(re.fullmatch(r"[a-z0-9][a-z0-9.+-]+", n) for n in names),
        "Wrong platform package contract",
    )
    if not any(f"Package: {name}\n".encode() in status for name in ("chrony", "systemd-timesyncd")):
        names.append("chrony")
    return sorted(set(names).union(PACKAGES))


CUSTOMER = (
    "network-manager",
    "libnss3-tools",
    "gnome-session-bin",
    "xwayland",
    "nautilus",
    "ubuntu-settings",
    "gnome-shell-extension-desktop-icons-ng",
    "ca-certificates",
    "curl",
    "gnome-session",
    "accountsservice",
    "dconf-cli",
    "gdm3",
    "dbus-x11",
    "pipewire",
    "wireplumber",
)


def baseline_index(work):
    """Use Ubuntu's amd64 index for the amd64 guest, independent of host variants."""
    lists = work / "lists"
    (lists / "partial").mkdir(parents=True)
    config = work / "guest.conf"
    config.write_text(
        "#clear APT::Architecture-Variants;\n"
        "#clear APT::Architectures;\n"
        'APT::Architecture "amd64";\n'
        'APT::Architectures { "amd64"; };\n'
        # An unprivileged private download must not run host cache refresh hooks.
        "#clear APT::Update::Post-Invoke;\n"
        "#clear APT::Update::Post-Invoke-Success;\n"
        "#clear APT::Update::Pre-Invoke;\n"
        'Acquire::Languages "none";\n'
        'APT::Update::Error-Mode "any";\n'
        'Dir::Etc::sourcelist "/etc/apt/sources.list.d/ubuntu.sources";\n'
        'Dir::Etc::sourceparts "-";\n'
    )
    return ["-c", str(config), "-o", f"Dir::State::lists={lists}"]


def prepare(directory, cloud, chrome, *, customer=False):
    lock = Path(__file__).resolve().parents[1] / "client/release/runtime-platform-inputs.lock.json"
    (package,) = [
        pkg
        for pkg in json.loads(lock.read_bytes())["platform_artifacts"]
        if pkg["package"] == "google-chrome-stable"
    ]
    require(
        chrome.resolve(strict=True) == chrome
        and chrome.name == package["file"]
        and chrome.stat().st_size == package["size"],
        "Unexpected Chrome package",
    )
    with chrome.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == package["sha256"], "Wrong Chrome bytes")
    require(
        os.geteuid() != 0 and shutil.disk_usage(directory).free > 10 * 1024**3,
        "Nonroot desktop scratch required",
    )
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        disk, part, status, cache = (work / n for n in ("disk", "part", "status", "archives"))
        subprocess.run(
            ["qemu-img", "convert", "-f", "qcow2", "-O", "raw", cloud, disk], check=True, timeout=100
        )
        table = json.loads(subprocess.check_output(["/usr/sbin/sfdisk", "--json", disk], timeout=15))
        offset, size = root_extent(table["partitiontable"])
        subprocess.run(
            [
                "dd",
                f"if={disk}",
                f"of={part}",
                "bs=4M",
                f"skip={offset}B",
                f"count={size}B",
                "conv=sparse",
                "status=none",
            ],
            check=True,
            timeout=100,
        )
        disk.unlink()
        with status.open("xb") as handle:
            subprocess.run(
                ["/usr/sbin/debugfs", "-R", "cat /var/lib/dpkg/status", part],
                stdout=handle,
                timeout=20,
                check=True,
            )
        part.unlink()
        require(b"Package: cloud-init\n" in status.read_bytes(), "Missing cloud package state")
        cache.mkdir()
        (cache / "partial").mkdir()
        apt = [
            "/usr/bin/apt-get",
            *(baseline_index(work) if customer else []),
            "-o",
            f"Dir::State::status={status}",
            "-o",
            f"Dir::Cache::archives={cache}",
            "-o",
            "Dir::Cache::pkgcache=",
            "-o",
            "Dir::Cache::srcpkgcache=",
            "-o",
            "Debug::NoLocking=true",
            "-o",
            "Acquire::Retries=2",
        ]
        env = dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LANG="C.UTF-8")
        if customer:
            subprocess.run([*apt, "-q", "update"], check=True, timeout=180, env=env)
            indexes = [p.name for p in (work / "lists").glob("*_binary-*_Packages*")]
            require(
                any("_binary-amd64_Packages" in p for p in indexes)
                and not any("_binary-amd64v" in p for p in indexes),
                "Missing amd64 baseline or inherited runner variants",
            )
        subprocess.run(
            [
                *apt,
                "--no-install-recommends",
                "--no-remove",
                "--download-only",
                "-qy",
                "install",
                *platform_packages(status.read_bytes()),
                *(CUSTOMER if customer else []),
                str(chrome),
            ],
            check=True,
            timeout=900,
            env=env,
        )
        dest = directory / "graphics"
        dest.mkdir()
        for i, path in enumerate(sorted(cache.glob("*.deb"))):
            require(not path.name.startswith("google-chrome-"), "Unexpected external Chrome source")
            path.rename(dest / f"{i:04d}.deb")
        print(("PR_CUSTOMER_MEDIA=" if customer else "PR_GNOME_MEDIA=") + inventory(dest), flush=True)


def snapshot_versions(index, count):
    """Select the exact indexed versions, never interpret fields as APT switches."""
    versions = {}
    for entry in index.strip().split("\n\n"):
        names = re.findall(r"^Package: ([a-z0-9][a-z0-9.+-]+)$", entry, re.M)
        values = re.findall(r"^Version: ([0-9][a-zA-Z0-9.+:~-]*)$", entry, re.M)
        require(
            len(names) == len(values) == 1 and names[0] not in versions,
            "Ambiguous desktop version",
        )
        versions[names[0]] = values[0]
    require(len(versions) == count > 0, "Incomplete desktop snapshot")
    return versions


def package_diagnostics(output, mark):
    # This is the pre-enrollment simulation. Only package names, counts
    # and fixed categories, never process output, reach the host.
    for key in ("downgraded", "upgraded", "newly installed", "to remove"):
        for count in re.findall(rb"\b(\d+) " + key.encode() + rb"\b", output):
            mark("plan_" + key.replace(" ", "_") + "_" + count.decode()[:5])
    if b"without --allow-downgrades" in output:
        mark("downgrade_refused")
    for action, name in re.findall(rb"^(Inst|Remv) ([a-z0-9.+-]+) ", output, re.M)[:8]:
        mark(action.decode() + "_" + re.sub("[.+-]", "_", name.decode())[:40])
    for name in re.findall(rb"^E: (?:Package )?([a-z0-9][a-z0-9.+-]+) ", output, re.M)[:3]:
        mark("apt_error_" + re.sub("[.+-]", "_", name.decode())[:40])


def provision(expected, mark, *, api=None):
    # Called only by the verified first-boot service supervisor. Mount the
    # read-only ISO again, verify the entire package set before invoking dpkg.
    seed = Path("/run/cf-seed")
    require(seed.is_dir() and not seed.is_mount() and not seed.is_symlink(), "Invalid seed mount")
    subprocess.run(
        ["mount", "-o", "ro,nosuid,nodev,noexec", "/dev/disk/by-label/cidata", seed], check=True, timeout=15
    )
    try:
        media = seed / "graphics"
        require(not media.is_symlink() and inventory(media) == expected, "Changed desktop media")
        if api:
            from scripts.clientflow_lab_customer import repository

            repository(seed, api)
            # Use the same signed file source for provisioning and all later
            # customer APT transactions. Local .deb arguments are a different
            # APT source and can change the solver's view of installed packages.
            versions = snapshot_versions(
                Path("/var/local/cf-ubuntu/Packages").read_text(), len(list(media.iterdir()))
            )
            requested = [f"{name}={version}" for name, version in sorted(versions.items())]
            options = []
        else:
            requested = sorted(media.iterdir())
            options = ["-o", "Dir::Etc::sourcelist=/dev/null", "-o", "Dir::Etc::sourceparts=-"]
        mark("desktop_packages")
        # No remote sources, recommendations or removals.
        result = subprocess.run(
            [
                "/usr/bin/apt-get",
                *options,
                "-o",
                "Dpkg::Options::=--force-confold",
                "--no-install-recommends",
                "--no-remove",
                "-qy",
                "install",
                *requested,
            ],
            capture_output=True,
            timeout=480,
            umask=0o022,
            env=dict(
                PATH="/usr/sbin:/usr/bin:/sbin:/bin",
                LANG="C.UTF-8",
                DEBIAN_FRONTEND="noninteractive",
                NEEDRESTART_MODE="l",
            ),
        )
        if result.returncode:
            package_diagnostics(result.stdout + result.stderr, mark)
            if api:
                from scripts.clientflow_lab_customer import terminal_diagnostics

                terminal_diagnostics(result.stdout + result.stderr)
            for name in re.findall(
                rb"(?:Setting up |Unpacking |E: Package )([a-z0-9-]+)", result.stdout + result.stderr
            )[-3:]:
                mark("apt_" + name.decode().replace("-", "_")[:32])
            result.check_returncode()
        if api:
            rows = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Package}=${Version} ${Status}\n", *sorted(versions)],
                text=True,
                timeout=30,
            )
            require(
                set(rows.splitlines()) == {item + " install ok installed" for item in requested},
                "Desktop differs from signed snapshot",
            )
            mark("verified_snapshot")
    finally:
        subprocess.run(["umount", seed], check=True, timeout=15)
