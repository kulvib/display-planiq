#!/usr/bin/env python3
"""Build a source-only ZIP from the clean Docker build context.

Render supplies the checked-out commit as a non-secret build argument. CI
compares the ZIP against git ls-files; no GitHub credentials or .git are needed
at runtime. Build-context provenance relies on the trusted Render checkout.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import zipfile

MAX_SOURCE = 128 * 1024**2
FORBIDDEN = {".git", ".env", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}


def build(root, output, commit):
    output.mkdir(mode=0o755)
    if not commit:
        # Non-Render local builds may run normally, without backup authority.
        return
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid source commit")
    paths = []
    total = 0
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root)
        if path.is_symlink() or any(p in FORBIDDEN or p.startswith(".env.") for p in name.parts):
            raise ValueError("Unsafe build context")
        if path.is_dir():
            continue
        if not stat.S_ISREG(path.stat().st_mode) or path.suffix in {".pem", ".key", ".zip", ".tar", ".gz"}:
            raise ValueError("Unexpected build context file")
        paths.append(path)
        total += path.stat().st_size
    if not 0 < total <= MAX_SOURCE or len(paths) > 10000:
        raise ValueError("Source context limit")
    names = {p.relative_to(root).as_posix() for p in paths}
    required = {"SHA256SUMS.txt", ".github/workflows/ci.yml", "frontend/src/App.jsx",
                "backend/service1/main.py", "scripts/display_managed_backup.py"}
    if not required <= names:
        raise ValueError("Incomplete source context")
    # SHA manifest covers a reviewed subset, not the complete Git inventory.
    for line in (root / "SHA256SUMS.txt").read_text().splitlines():
        sha, name = line.split("  ", 1)
        if name not in names or hashlib.sha256((root / name).read_bytes()).hexdigest() != sha:
            raise ValueError("Source manifest mismatch: " + name)
    archive = output / "repo.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
        z.comment = commit.encode()
        for path in paths:
            z.write(path, path.relative_to(root).as_posix())
    metadata = {"commit": commit, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "size": archive.stat().st_size, "file_count": len(paths)}
    (output / "source.json").write_text(json.dumps(metadata, sort_keys=True))
    archive.chmod(0o444)
    (output / "source.json").chmod(0o444)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(Path.cwd(), args.output, args.commit)
