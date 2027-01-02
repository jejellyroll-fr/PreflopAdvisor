"""Store checkpoint container evidence in the existing analysis catalog."""

from .native_checkpoint import CheckpointInspection, _version
from .saved_analysis_catalog import NATIVE_CHECKPOINT_KIND, SavedAnalysis


def saved_from_checkpoint(inspection: CheckpointInspection) -> SavedAnalysis:
    """Index the inspected bytes without claiming the solver can resume them."""
    stat = inspection.path.stat()
    if _version(stat) != inspection.file_version:
        raise ValueError("Checkpoint changed during indexing")
    return SavedAnalysis(
        path=str(inspection.path),
        artifact_sha256=inspection.sha256,
        source_sha256="",
        policy_hash="",
        context_hash=f"0x{inspection.game_hash:016x}",
        dimensions={},
        rows=0,
        rows_with_ev=0,
        context_status="declared game fingerprint",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=inspection.change_time_ns,
        kind=NATIVE_CHECKPOINT_KIND,
        evidence={
            "Checkpoint version": inspection.version,
            "Iterations": inspection.iteration,
            "Infosets": inspection.entries,
            "Declared config hash": f"0x{inspection.config_hash:016x}",
            "Declared game hash": f"0x{inspection.game_hash:016x}",
            "Declared tree hash": f"0x{inspection.tree_hash:016x}",
            "Weighted priors": str(inspection.weighted_priors),
            "Payload checksum": "Verified",
            "Header authenticity": "Unverified",
            "Resume compatibility": "Requires the original solver configuration and game",
            "Economic grading": "Unavailable",
            "Tree navigation": "Unavailable",
            "Practice": "Unavailable",
        },
    )
