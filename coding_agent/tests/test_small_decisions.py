"""Shared decisions used by several surfaces: partial tool args, path args."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.tools.patch import PatchArgs
from coding_agent.tools.write_file import WriteFileArgs
from coding_agent.tui.tools.labels import patch_path, read_file_detail
from coding_agent.tui.tools.partial_args import string_field


def test_string_field_decodes_escapes_and_ignores_incomplete_values() -> None:
    raw = '{"path": "dir/a \\"quoted\\" name\\\\x.py", "command": "echo \\u00e9'
    assert string_field(raw, "path") == 'dir/a "quoted" name\\x.py'
    assert string_field(raw, "command") is None
    assert string_field(raw, "query") is None
    assert string_field('{"path": ""}', "path") == ""
    assert string_field('{"a.b": "x", "aXb": "y"}', "a.b") == "x"


def test_label_helpers_read_path_from_partial_arguments() -> None:
    raw = '{"path": "src/m\\u00f6d.py", "old_str": "x'
    assert patch_path({}, raw) == "src/möd.py"
    assert read_file_detail({}, raw) == "src/möd.py"
    assert read_file_detail({}, '{"offset": 3') == '{"offset": 3'


@pytest.mark.parametrize("model", [PatchArgs, WriteFileArgs])
def test_path_arguments_are_stripped_and_must_not_be_blank(model: type) -> None:
    extra = {"old_str": "a", "new_str": "b"} if model is PatchArgs else {"content": "  kept  \n"}
    parsed = model(path="  src/a.py\n", **extra)
    assert parsed.path == "src/a.py"
    if model is WriteFileArgs:
        assert parsed.content == "  kept  \n"
    with pytest.raises(ValidationError, match="path must be a non-empty string"):
        model(path="   ", **extra)
    with pytest.raises(ValidationError, match="at least 1 character"):
        model(path="", **extra)


def test_jsonl_persistence_declares_an_empty_client(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    assert store.client == ""
    with store._writing("s1"):
        assert store._update_manifest("s1")["client"] == ""
    store.client = "zeron"
    with store._writing("s2"):
        assert store._update_manifest("s2")["client"] == "zeron"
