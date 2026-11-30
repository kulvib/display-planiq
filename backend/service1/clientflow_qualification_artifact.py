"""Exact qualification bytes: retained incoming or private outgoing artifact."""
from __future__ import annotations

import fcntl
import os
import stat

from clientflow_release_format.bundle import BundleFormatError, open_verified_bundle_structure
from clientflow_release_format.constants import INSTALL_MODE_UPDATE
from .clientflow_managed_release_registry import load_registry
from .clientflow_qualification_planning import registered_qualification, registered_incoming_qualification
from .clientflow_release_artifacts import (
    ClientFlowReleaseArtifactError, _artifact_root, _artifact_from_verified_bundle,
    _validate_open_artifact_file, open_artifact_matches_deployment,
)


def require(condition, reason):
    if not condition:
        raise ClientFlowReleaseArtifactError(reason)


def _open_retained_qualification(row):
    expected = row["snapshot"]
    root = _artifact_root()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    handle = None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        artifact, handle = open_artifact_matches_deployment(
            row["release"], deployment_release_id=expected["target_release_id"],
            bundle_sha256=expected["bundle_sha256"], bundle_size=expected["bundle_size"],
            approval_reference=expected["release_approval_reference"])
        require((artifact.version, artifact.release_sequence, artifact.candidate_sha256,
                 artifact.source_commit) ==
                (expected["target_version"], expected["target_release_sequence"],
                 expected["release_candidate_sha256"], expected["source_commit"]),
                "Retained qualification bytes differ from registered approval")
        current = root.stat(follow_symlinks=False)
        original = os.fstat(fd)
        require((current.st_dev, current.st_ino) == (original.st_dev, original.st_ino),
                "Qualification store identity changed")
        entry = os.stat(expected["target_release_id"] + ".tar", dir_fd=fd, follow_symlinks=False)
        opened = os.fstat(handle.fileno())
        require((entry.st_dev, entry.st_ino) == (opened.st_dev, opened.st_ino),
                "Retained qualification artifact identity changed")
        handle.seek(0)
        result = artifact, handle
        handle = None
        return result
    except (OSError, BundleFormatError) as exc:
        raise ClientFlowReleaseArtifactError("Retained qualification verification failed") from exc
    finally:
        if handle is not None:
            handle.close()
        os.close(fd)


def open_qualification_artifact(snapshot):
    from .clientflow_qualification_authority import qualification_mode, incoming_client_id
    registry = load_registry()
    if qualification_mode() == "incoming":
        incoming_client_id()
        _, row, _ = registered_incoming_qualification(registry)
        require(dict(snapshot) == row["snapshot"], "Qualification artifact differs from retained candidate")
        return _open_retained_qualification(row)
    _, row, _ = registered_qualification(registry)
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
