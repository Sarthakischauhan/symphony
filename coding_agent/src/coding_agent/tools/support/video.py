"""Bounded video frame sampling for read_file (ffmpeg is optional)."""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

from core_ai.content import image_part_from_bytes

VIDEO_EXTENSIONS = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg", ".ogv", ".ts"})


def sample_video(target: Path, path: str, frames: int, start: float, end: float | None) -> str | list[dict[str, object]]:
    try:
        with target.open("rb") as source:
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "pipe", "-show_entries", "format=duration", "-of", "json", "pipe:0"],
                stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False,
            )
        if probe.returncode:
            return f"error: ffprobe could not read video: {path}"
        duration = float(json.loads(probe.stdout)["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("invalid duration")
        stop = min(end if end is not None else duration, duration)
        if start >= stop:
            return "error: start must be before end and within the video duration"
        parts: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory(prefix="read-video-") as directory:
            for index in range(frames):
                timestamp = start + (stop - start) * (index + 0.5) / frames
                frame = Path(directory) / f"{index}.jpg"
                with target.open("rb") as source:
                    result = subprocess.run(
                        ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0", "-ss", f"{timestamp:.6f}", "-frames:v", "1", "-vf", "scale=768:768:force_original_aspect_ratio=decrease", "-q:v", "4", "-fs", "2000000", "-y", str(frame)],
                        stdin=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False,
                    )
                if result.returncode or not frame.is_file() or not 0 < frame.stat().st_size <= 2_000_000:
                    return f"error: ffmpeg could not extract frame at {timestamp:.3f}s from {path}"
                parts.append({"type": "text", "text": f"Frame requested at {timestamp:.3f}s (decoded frame may be later)"})
                parts.append(image_part_from_bytes(frame.read_bytes(), media_type="image/jpeg", filename=frame.name))
        return parts
    except FileNotFoundError as exc:
        return f"error: {exc.filename} is required to read video; install ffmpeg and ffprobe and ensure they are on PATH"
    except subprocess.TimeoutExpired:
        return "error: video processing timed out"
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return f"error: failed to read video {path}: {exc}"
