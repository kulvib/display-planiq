"""Package the independently built local browser with the client validator."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client/runtime"))
from clientflow_runtime import local_control_room_assets as assets


def build(root, output):
    root = root.resolve(strict=True)
    paths = sorted(p for p in root.rglob("*") if not p.is_dir() or p.is_symlink())
    assets.require(0 < len(paths) <= assets.MAX_FILES)
    with tarfile.open(output, mode="x", format=tarfile.USTAR_FORMAT) as archive:
        for path in paths:
            name = path.relative_to(root).as_posix()
            assets.require(assets.asset_name(name) and not path.is_symlink()
                           and path.resolve(strict=True).is_relative_to(root)
                           and all(not p.is_symlink() for p in path.parents if p != root))
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                assets.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= assets.MAX_ARCHIVE)
                item = tarfile.TarInfo(name)
                item.size = info.st_size
                item.mode = 0o644
                item.mtime = 0
                archive.addfile(item, stream)
    assets.require(output.stat().st_size <= assets.MAX_ARCHIVE)
    raw = output.read_bytes()
    assets.validate_archive(raw, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    print("LOCAL_CONTROL_ROOM_QUALIFICATION_ARCHIVE=PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.root, args.output)
