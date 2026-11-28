"""Private immutable candidate serving; never resolve from public catalogue."""
from __future__ import annotations

import fcntl
import os
import stat

from clientflow_release_format.bundle import BundleFormatError, open_verified_bundle_structure
from clientflow_release_format.constants import INSTALL_MODE_UPDATE
from .clientflow_managed_release_registry import load_registry
from .clientflow_qualification_planning import registered_qualification
from .clientflow_release_artifacts import (
    ClientFlowReleaseArtifactError, _artifact_root, _artifact_from_verified_bundle,
    _validate_open_artifact_file,
)


def require(condition, reason):
    if not condition:
        raise ClientFlowReleaseArtifactError(reason)


def open_qualification_artifact(snapshot):
    _, row, _ = registered_qualification(load_registry())
    expected = row["snapshot"]
    require(dict(snapshot) == expected, "Kvalificeringsartifact matcher ikke registreret kandidat")
    root = _artifact_root()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stage_fd = None
    handle = None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        stage = root / ".managed-publication"
        stage_fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(stage_fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700
                and info.st_dev == os.fstat(fd).st_dev, "Usikkert kvalificeringskatalog")
        path = stage / (expected["target_release_id"] + ".ready")
        before = os.stat(path.name, dir_fd=stage_fd, follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                and not before.st_mode & 0o022 and before.st_size == expected["bundle_size"],
                "Usikker eller forkert kvalificeringspakke")
        manifest, _, size, sha, handle = open_verified_bundle_structure(
            path, require_deployable=True, required_install_mode=INSTALL_MODE_UPDATE)
        _validate_open_artifact_file(handle)
        after = os.fstat(handle.fileno())
        require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino),
                "Kvalificeringspakke ændrede identitet")
        require((stage.stat(follow_symlinks=False).st_dev, stage.stat(follow_symlinks=False).st_ino)
                == (info.st_dev, info.st_ino), "Kvalificeringskatalog ændrede identitet")
        artifact = _artifact_from_verified_bundle(row["release"], path=path, manifest=manifest,
                                                  bundle_size=size, bundle_sha256=sha)
        require((artifact.bundle_size, artifact.bundle_sha256, artifact.approval_reference,
                 artifact.candidate_sha256, artifact.source_commit) ==
                (expected["bundle_size"], expected["bundle_sha256"], expected["release_approval_reference"],
                 expected["release_candidate_sha256"], expected["source_commit"]),
                "Kvalificeringspakke matcher ikke godkendte bytes")
        handle.seek(0)
        result = artifact, handle
        handle = None
        return result
    except (OSError, BundleFormatError) as exc:
        raise ClientFlowReleaseArtifactError("Kvalificeringspakke kunne ikke verificeres") from exc
    finally:
        if handle is not None:
            handle.close()
        if stage_fd is not None:
            os.close(stage_fd)
        os.close(fd)
