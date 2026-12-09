"""Pipeline recovery rules (CS4273_S4_Ticket 6).

When a worker restarts in the middle of a download or upload, the work is resumed instead of
failed, but only a limited number of times so a route that keeps crashing a worker can't loop
forever. Missing input files are detected before an upload starts so a segment is never marked
"uploaded" with no images.
"""
from pathlib import Path

# How many times an interrupted route download / segment upload is resumed automatically.
# After that it is marked failed with a clear message and the user can press Retry.
MAX_AUTO_RESUMES = 1

DOWNLOAD_RESUMES_KEY = "download_resumes"
UPLOAD_RESUMES_KEY = "upload_resumes"

# Segment statuses that mean "the download worker had not finished this segment"
UNFINISHED_DOWNLOAD_STATUSES = ("download_queue", "downloading")


def can_auto_resume(meta: dict | None, key: str) -> bool:
    """True while this route/segment has been resumed fewer than MAX_AUTO_RESUMES times."""
    return int((meta or {}).get(key, 0)) < MAX_AUTO_RESUMES


def with_resume_counted(meta: dict | None, key: str) -> dict:
    """Copy of meta with the resume counter for `key` increased by one."""
    updated = dict(meta or {})
    updated[key] = int(updated.get(key, 0)) + 1
    return updated


def find_missing_segment_data(segment_path: Path) -> str | None:
    """Describe what is missing from a downloaded segment folder, or None if it looks complete.

    A complete folder has at least one camera folder with PNG images, and logs.json.
    """
    if not segment_path.is_dir():
        return f"folder {segment_path} does not exist"
    camera_dirs = [p for p in segment_path.iterdir() if p.is_dir()]
    has_images = any(
        image.suffix.lower() == ".png"
        for camera_dir in camera_dirs
        for image in camera_dir.iterdir()
    )
    if not has_images:
        return f"no images in {segment_path}"
    if not (segment_path / "logs.json").is_file():
        return f"logs.json is missing in {segment_path}"
    return None
