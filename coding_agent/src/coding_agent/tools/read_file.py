"""Read a text or image file."""

from __future__ import annotations

import warnings
from io import BytesIO
from pathlib import Path

from core_ai.content import image_part_from_bytes, sniff_image_media_type
from pydantic import Field, ValidationError

from coding_agent.config.config import ReadFileConfig
from coding_agent.tools.base import BoundedCallMap, ToolArgsModel, WorkspaceTool
from coding_agent.tools.support.video import VIDEO_EXTENSIONS, sample_video
from core_harness import current_tool_call_id

DEFAULT_READ_FILE_CONFIG = ReadFileConfig()
MAX_IMAGE_INPUT_BYTES = 64 * 1024 * 1024


class ReadFileArgs(ToolArgsModel):
    path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to a UTF-8 text file, image, or video (e.g. mp4, mov, webm). "
            "Relative paths start at the working directory; absolute and ~ paths are allowed."
        ),
    )
    offset: int = Field(
        default=1,
        ge=1,
        description=(
            "Text only: 1-based line number of the first line to return. Use the "
            "offset from a truncation note to continue, or jump to a line you found "
            "with search (e.g. offset=501). Ignored for images and video."
        ),
    )
    limit: int = Field(
        default=0,
        ge=0,
        description=(
            "Text only: maximum number of lines to return, starting at offset. 0 "
            "means no line cap; the 32 KB cap still applies. Set it to read one "
            "region of a large file. Ignored for images and video."
        ),
    )
    frames: int = Field(default=4, ge=1, le=8, description=(
        "Video only: number of evenly spaced frames to sample between start and end (1-8). "
        "Use more frames for fast-changing footage, fewer to save context."))
    start: float = Field(default=0, ge=0, le=86400, allow_inf_nan=False, description=(
        "Video only: start of the sampled window, in seconds from the beginning."))
    end: float | None = Field(default=None, ge=0, le=86400, allow_inf_nan=False, description=(
        "Video only: end of the sampled window, in seconds. Null or omitted means the end of the video."))


class ReadFileTool(WorkspaceTool):
    name = "read_file"
    description = (
        "Read one file from disk. Use it before you edit, quote, or reason about a "
        "file's contents, and to look at images and video frames. "
        "Text files come back with a line number on every line, formatted as N|line. "
        "The number and the pipe are not part of the file: when you pass text to "
        "patch, copy only what follows the pipe. Text output stops at about 32 KB and "
        "ends with a note giving the offset to read next; use offset and limit to read "
        "a large file in parts. "
        "png, jpeg, gif, webp, bmp, and tiff files come back as images; large images "
        "are downscaled. Video files (for example mp4, mov, webm) come back as up to 8 "
        "timestamped frames; this needs ffmpeg and ffprobe on PATH. "
        "This tool does not list directories, find files, or search contents; use "
        "search for that. Non-UTF-8 binary files return an error. "
        "Relative paths start at the working directory; absolute and ~ paths are allowed."
    )
    args_model = ReadFileArgs

    def __init__(
        self,
        workspace: str | Path,
        *,
        config: ReadFileConfig = DEFAULT_READ_FILE_CONFIG,
    ) -> None:
        self.config = config
        self.start_lines: dict[str, int] = BoundedCallMap()
        super().__init__(workspace, parallel=True, replay_safe=True)

    def call_metadata(self, call_id: str) -> dict[str, object]:
        start = self.start_lines.get(call_id)
        return {"start_line": start} if start is not None else {}

    def run(
        self, path: str, offset: int = 1, limit: int = 0,
        frames: int = 4, start: float = 0, end: float | None = None,
    ) -> str | list[dict[str, object]]:
        try:
            target = self.resolve_path(path)
        except (TypeError, ValueError) as exc:
            return f"error: {exc}"

        if not isinstance(offset, int) or offset < 1:
            return "error: offset must be an integer >= 1"
        if not isinstance(limit, int) or limit < 0:
            return "error: limit must be an integer >= 0"

        if not target.exists():
            return f"error: file not found: {path}"
        if not target.is_file():
            return f"error: not a file: {path}"

        try:
            size = target.stat().st_size
            with target.open("rb") as handle:
                header = handle.read(32)
        except OSError as exc:
            return f"error: failed to read {path}: {exc}"

        media_type = sniff_image_media_type(header, filename=target.name)
        if media_type:
            return self.read_image(target, path, media_type, size)
        if target.suffix.lower() in VIDEO_EXTENSIONS:
            try:
                args = ReadFileArgs(path=path, frames=frames, start=start, end=end)
            except ValidationError as exc:
                return f"error: invalid video arguments: {exc}"
            return sample_video(target, path, args.frames, args.start, args.end)
        return self.read_text(target, path, offset, limit)

    def read_image(
        self,
        target: Path,
        path: str,
        media_type: str,
        size: int,
    ) -> str | list[dict[str, object]]:
        from PIL import Image, ImageOps, UnidentifiedImageError

        if size > MAX_IMAGE_INPUT_BYTES:
            return f"error: image input exceeds {MAX_IMAGE_INPUT_BYTES:,} bytes: {path}"
        try:
            with target.open("rb") as handle:
                payload = handle.read(MAX_IMAGE_INPUT_BYTES + 1)
            if len(payload) > MAX_IMAGE_INPUT_BYTES:
                return f"error: image input exceeds {MAX_IMAGE_INPUT_BYTES:,} bytes: {path}"
            size = len(payload)
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(payload)) as image:
                    original_size = image.size
                    needs_resize = max(image.size) > 2048
                    needs_encoding = size > self.config.max_image_bytes or media_type in ("image/bmp", "image/tiff")
                    if needs_resize or needs_encoding:
                        try:
                            animated = image.n_frames > 1
                        except AttributeError:
                            animated = False
                        image.seek(0)
                        frame = ImageOps.exif_transpose(image)
                        frame.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                        if frame.mode not in ("RGB", "RGBA"):
                            frame = frame.convert("RGBA" if "transparency" in image.info else "RGB")
                        output = BytesIO()
                        frame.save(output, format="PNG", optimize=True)
                        payload = output.getvalue()
                        output_format = "PNG"
                        if len(payload) > self.config.max_image_bytes and frame.mode == "RGB":
                            output = BytesIO()
                            frame.save(output, format="JPEG", quality=85, optimize=True)
                            payload = output.getvalue()
                            output_format = "JPEG"
                        while len(payload) > self.config.max_image_bytes and max(frame.size) > 1:
                            frame.thumbnail((max(1, frame.width // 2), max(1, frame.height // 2)), Image.Resampling.LANCZOS)
                            output = BytesIO()
                            frame.save(output, format=output_format, optimize=True)
                            payload = output.getvalue()
                        media_type = "image/png" if output_format == "PNG" else "image/jpeg"
                        if len(payload) > self.config.max_image_bytes:
                            return f"error: image exceeds {self.config.max_image_bytes:,} bytes after resizing: {path}"
                        note = f"; resized/re-encoded from {original_size[0]}x{original_size[1]} to {frame.width}x{frame.height} {output_format}"
                        if animated:
                            note += "; first frame only (animation omitted)"
                    else:
                        note = ""
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            return f"error: image is too large to safely decode: {path}"
        except (OSError, ValueError, UnidentifiedImageError) as exc:
            return f"error: failed to read image {path}: {exc}"
        return [
            {
                "type": "text",
                "text": f"Read image {path} ({media_type}, {len(payload):,} bytes{note})",
            },
            image_part_from_bytes(
                payload,
                media_type=media_type,
                filename=target.name,
            ),
        ]

    def read_text(self, target: Path, path: str, offset: int, limit: int) -> str:
        try:
            with target.open("r", encoding="utf-8") as fh:
                lines: list[str] = []
                bytes_read = 0
                collected = 0
                truncated = clipped = False
                for line_no, line in enumerate(fh, start=1):
                    if line_no < offset:
                        continue
                    if limit and collected >= limit:
                        break
                    encoded = line.encode("utf-8")
                    if bytes_read + len(encoded) > self.config.max_text_bytes:
                        truncated = True
                        if not lines:
                            clipped = True
                            lines.append(encoded[: self.config.max_text_bytes].decode("utf-8", errors="ignore"))
                            bytes_read, collected = len(encoded), 1
                        break
                    lines.append(line)
                    bytes_read += len(encoded)
                    collected += 1
        except UnicodeDecodeError:
            return f"error: file is not valid UTF-8 text: {path}"
        except OSError as exc:
            return f"error: failed to read {path}: {exc}"

        text = numbered_text(lines, offset)
        call_id = current_tool_call_id.get()
        if call_id and lines:
            self.start_lines[call_id] = offset
        if clipped:
            text += (
                f"\n<line {offset} is {bytes_read:,} bytes; only its start is shown. "
                f"Use bash to print another part of it, or offset={offset + 1} for the next line>"
            )
        elif truncated:
            text += (
                f"\n<output truncated at {bytes_read} bytes; "
                f"read again with offset={offset + collected} to continue>"
            )
        return text


def numbered_text(lines: list[str], start: int) -> str:
    if not lines:
        return ""
    last = start + len(lines) - 1
    width = max(4, len(str(last)))
    rendered: list[str] = []
    for index, line in enumerate(lines):
        body = line[:-1] if line.endswith("\n") else line
        rendered.append(f"{start + index:>{width}}|{body}")
    text = "\n".join(rendered)
    if lines[-1].endswith("\n"):
        text += "\n"
    return text
