import shutil
import subprocess

import pytest

from coding_agent.tools.read_file import ReadFileTool
from coding_agent.tools.toolset import build_tools


def test_video_tool_surface_and_validation(tmp_path):
    assert "read_video" not in {tool.name for tool in build_tools(tmp_path)}
    tool = ReadFileTool(tmp_path)
    assert tool.parallel
    (tmp_path / "clip.mp4").write_bytes(b"video")
    assert "invalid video arguments" in tool.run("clip.mp4", frames=9)
    assert "invalid video arguments" in tool.run("clip.mp4", start=float("nan"))


def test_missing_ffprobe(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(b"video")
    monkeypatch.setenv("PATH", "")
    assert "ffprobe is required" in ReadFileTool(tmp_path).run("clip.mp4")


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg unavailable")
def test_video_sampling(tmp_path):
    video = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=32x32:d=2:r=10", "-c:v", "mpeg4", str(video)], check=True)
    tool = ReadFileTool(tmp_path)
    result = tool.run("clip.mp4", frames=2)
    assert isinstance(result, list)
    assert [part["type"] for part in result] == ["text", "image", "text", "image"]
    assert "0.500s" in result[0]["text"]
    assert "1.500s" in result[2]["text"]
    assert "error:" in tool.run("clip.mp4", start=2)
