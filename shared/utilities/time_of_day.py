"""Day/night tagging for road-camera images (Milestone 3, CS4273_S3_Ticket 2).

How it works
------------
Each image gets a brightness score: the median brightness (0-255) of the top
40% of the picture, which is mostly sky. If the score is below
``TIME_OF_DAY_SKY_THRESHOLD`` (default 35) the image is tagged ``night_time``,
otherwise ``daytime``.

Segments and routes are then labelled by majority vote of their images. Frames
from the first second of a recording (camera warm-up, before the exposure
settles) are left out of the vote and take the segment's label.

Validation (S4 Ticket 3, see docs/TIME_OF_DAY.md): the median replaced the
average because a few bright streetlights in a night sky pulled the average up
and made night images look like daytime. The threshold moved from 40 to 35
because overcast daytime skies scored as low as 41.
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from io import BytesIO
from pathlib import Path

DAYTIME = "daytime"
NIGHT_TIME = "night_time"
MIXED = "mixed"
# Stored when an image could not be read, so it is not retried forever
UNKNOWN = "unknown"

TIME_OF_DAY_LABELS = (DAYTIME, NIGHT_TIME)

# Frames before this frame_id in a route's first segment are camera warm-up
# (about the first second of the recording, while the exposure settles)
WARMUP_FRAMES = 20

# Share of the image height, measured from the top, used as the "sky" region
SKY_REGION_FRACTION = 0.4
# Images are shrunk to this size before measuring; brightness does not need full resolution
_MEASURE_SIZE = (240, 152)
# A segment or route is "mixed" when the smaller group is at least this share of its images
MIXED_MIN_SHARE = 0.2


def sky_threshold() -> float:
    """Sky brightness below this value means night. Override with TIME_OF_DAY_SKY_THRESHOLD."""
    try:
        return float(os.getenv("TIME_OF_DAY_SKY_THRESHOLD", "35"))
    except ValueError:
        return 35.0


def is_camera_warmup(segment_id: int, frame_id: int) -> bool:
    """True for the first second of a recording, when the camera picture is still too dark."""
    return segment_id == 0 and frame_id < WARMUP_FRAMES


def measure_sky_brightness(image: str | Path | bytes) -> float:
    """Return the median brightness (0-255) of the top part of the image.

    The median ignores small bright spots such as streetlights, which the
    average did not (a night sky with a few lights averaged like daytime).
    """
    from PIL import Image, ImageStat  # imported here so the module loads without Pillow

    source = BytesIO(image) if isinstance(image, (bytes, bytearray)) else image
    with Image.open(source) as img:
        gray = img.convert("L")
        gray.thumbnail(_MEASURE_SIZE)
        width, height = gray.size
        sky = gray.crop((0, 0, width, max(1, int(height * SKY_REGION_FRACTION))))
        return round(float(ImageStat.Stat(sky).median[0]), 2)


def label_for_brightness(brightness: float, threshold: float | None = None) -> str:
    limit = sky_threshold() if threshold is None else threshold
    return NIGHT_TIME if brightness < limit else DAYTIME


def classify_image(image: str | Path | bytes, threshold: float | None = None) -> tuple[str, float]:
    """Return ``(label, brightness)`` for one image."""
    brightness = measure_sky_brightness(image)
    return label_for_brightness(brightness, threshold), brightness


def summarize_labels(labels: Iterable[str | None]) -> dict | None:
    """Majority-vote summary for a segment or route.

    Returns ``None`` when nothing has been tagged yet, otherwise for example
    ``{"label": "daytime", "daytime": 80, "night_time": 1}``.
    """
    counts = {DAYTIME: 0, NIGHT_TIME: 0}
    for label in labels:
        if label in counts:
            counts[label] += 1
    return summarize_counts(counts)


def summarize_counts(counts: dict[str, int]) -> dict | None:
    day = int(counts.get(DAYTIME, 0))
    night = int(counts.get(NIGHT_TIME, 0))
    total = day + night
    if total == 0:
        return None
    if min(day, night) / total >= MIXED_MIN_SHARE:
        label = MIXED
    else:
        label = DAYTIME if day >= night else NIGHT_TIME
    return {"label": label, DAYTIME: day, NIGHT_TIME: night}


def combine_summaries(summaries: Iterable[dict | None]) -> dict | None:
    """Add up segment summaries into one route summary."""
    counts = {DAYTIME: 0, NIGHT_TIME: 0}
    for summary in summaries:
        if not summary:
            continue
        counts[DAYTIME] += int(summary.get(DAYTIME, 0))
        counts[NIGHT_TIME] += int(summary.get(NIGHT_TIME, 0))
    return summarize_counts(counts)
