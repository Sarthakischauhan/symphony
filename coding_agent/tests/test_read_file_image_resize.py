from io import BytesIO

from PIL import Image

from coding_agent.tools.read_file import ReadFileTool


def test_large_image_is_resized(tmp_path):
    path = tmp_path / "large.png"
    Image.new("RGB", (3000, 1000), "red").save(path)
    result = ReadFileTool(tmp_path).run(path.name)
    assert isinstance(result, list)
    assert "3000x1000 to 2048x683" in result[0]["text"]
    import base64
    with Image.open(BytesIO(base64.b64decode(result[1]["data"]))) as image:
        assert max(image.size) == 2048


def test_bmp_is_reencoded(tmp_path):
    Image.new("RGB", (10, 10)).save(tmp_path / "test.bmp")
    result = ReadFileTool(tmp_path).run("test.bmp")
    assert isinstance(result, list)
    assert result[1]["media_type"] == "image/png"
