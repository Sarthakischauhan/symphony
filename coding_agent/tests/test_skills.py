"""Skill front matter loads name, description, and args, and rejects hostile YAML."""

import time
from pathlib import Path

import pytest
from coding_agent.addons.skills.args import ExtensionArg, render_args
from coding_agent.addons.skills.frontmatter import read_front_matter
from coding_agent.addons.skills.models import SkillSource
from coding_agent.addons.skills.registry import SkillRegistry
from coding_agent.extensions.roots import BUNDLED_SKILLS


def _write_skill(root: Path, name: str, front: str, body: str = "Do the thing.\n") -> None:
    skill = root / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"---\n{front}\n---\n{body}", encoding="utf-8")


def test_discovery_finds_a_nested_collection(tmp_path: Path):
    _write_skill(tmp_path / "team", "review", "name: review\ndescription: Review a diff.")
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", tmp_path)])
    assert diagnostics == ()
    assert registry.get("review").description == "Review a diff."


def test_discovery_does_not_walk_past_the_depth_cap(tmp_path: Path):
    _write_skill(
        tmp_path / "a" / "b" / "c" / "d",
        "too-deep",
        "name: too-deep\ndescription: Past the cap.",
    )
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", tmp_path)])
    assert diagnostics == ()
    assert registry.skills == ()


def test_earlier_root_wins_a_shared_skill_name(tmp_path: Path):
    symphony = tmp_path / "symphony"
    shared = tmp_path / "agents"
    _write_skill(symphony, "review", "name: review\ndescription: From symphony.")
    _write_skill(shared, "review", "name: review\ndescription: From agents.")
    _write_skill(shared, "deploy", "name: deploy\ndescription: From agents only.")
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", symphony), SkillSource("agents", shared)])
    assert [(item.level, item.message) for item in diagnostics] == [
        ("notice", f"skill 'review' is shadowed by the user skill at {symphony.resolve() / 'review' / 'SKILL.md'}")
    ]
    assert registry.get("review").description == "From symphony."
    assert registry.get("deploy").description == "From agents only."
    assert registry.get("review").origin == "user"


def test_bundled_skills_all_load_with_a_valid_arg_contract():
    registry, diagnostics = SkillRegistry.discover([SkillSource("bundled", BUNDLED_SKILLS)])
    assert "addon-authoring" in {skill.name for skill in registry.skills}
    assert "pick-model" not in {skill.name for skill in registry.skills}
    assert diagnostics == ()
    assert len(registry.skills) == 11
    assert "create-artifact" in {skill.name for skill in registry.skills}
    assert "create-profile" in {skill.name for skill in registry.skills}
    for skill in registry.skills:
        for arg in skill.args:
            assert arg.description
            assert arg.type != "enum" or arg.default is None or arg.default in arg.options


def test_folded_description_and_enum_arg(tmp_path: Path):
    _write_skill(
        tmp_path,
        "orient",
        """
name: orient
description: >
  Folded line
  still one description.
args:
  - name: depth
    type: enum
    enum: [sketch, thorough]
    description: How far to map.
    default: sketch
""".strip(),
    )
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", tmp_path)])
    assert diagnostics == ()
    skill = registry.get("orient")
    assert skill.description == "Folded line still one description."
    assert skill.args[0].options == ("sketch", "thorough")
    assert skill.args[0].default == "sketch"


def test_render_args_shows_type_options_default_and_required():
    args = (
        ExtensionArg(name="repro", type="string", description="Failing command.", required=True),
        ExtensionArg(name="depth", type="enum", enum=["sketch", "thorough"], description="D.", default="sketch"),
        ExtensionArg(name="max_files", type="number", description="N.", default=4),
        ExtensionArg(name="focus", type="string", description="F.", default=""),
        ExtensionArg(name="dry_run", type="boolean", description="B.", default=False),
    )
    assert render_args(args) == (
        "repro: string required, depth: enum[sketch|thorough]=sketch, max_files: number=4, focus: string, "
        "dry_run: boolean=false"
    )


def test_malformed_skills_are_skipped_and_valid_skills_remain(tmp_path: Path):
    bad_enum = "name: bad-enum\ndescription: No options.\nargs:\n  - {name: m, type: enum, description: M.}"
    _write_skill(tmp_path, "bad-enum", bad_enum)
    _write_skill(tmp_path, "bad-yaml", "name: bad-yaml\ndescription: [unclosed")
    _write_skill(tmp_path, "ok-skill", "name: ok-skill\ndescription: This one still loads.\nargs: []")
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", tmp_path)])
    assert [skill.name for skill in registry.skills] == ["ok-skill"]
    assert sorted(Path(d.source).parent.name for d in diagnostics) == ["bad-enum", "bad-yaml"]
    assert any("invalid YAML front matter" in d.message for d in diagnostics)


def test_standard_keys_such_as_allowed_tools_are_ignored():
    meta = read_front_matter("---\nname: langfuse\ndescription: Trace runs.\nallowed-tools: Bash(curl:*)\n---\n")
    assert meta.name == "langfuse"


def test_closing_fence_at_eof_without_newline_is_accepted():
    assert read_front_matter("---\nname: demo\ndescription: Ends at EOF.\n---").name == "demo"


def test_mid_line_dashes_do_not_close_front_matter():
    meta = read_front_matter("---\nname: demo\ndescription: see foo---\n---\nbody ---\n")
    assert meta.description == "see foo---"


_BOMB = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
    f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}]\n" for i in range(8)
)


@pytest.mark.parametrize(
    ("front", "error"),
    [
        (_BOMB + "name: bomb\ndescription: Alias bomb.", "aliases are not allowed"),
        ("name: big\ndescription: " + "x" * 4100, "byte limit"),
        ("name: demo\ndescription: [unclosed", "invalid YAML front matter"),
        ("name: demo\ndescription: D.\nx: " + "[" * 1000 + "]" * 1000, "invalid YAML front matter"),
        ("name: demo\ndescription: D.\nargs: query", "tuple"),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: r, type: string, description: One.}\n"
            "  - {name: r, type: string, description: Two.}",
            "duplicate argument name",
        ),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: d, type: enum, enum: [a, b], description: D., default: c}",
            "default is not in its enum",
        ),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: r, type: string, description: R., required: true, default: x}",
            "required and cannot have a default",
        ),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: n, type: number, description: N., default: true}",
            "does not match type number",
        ),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: s, type: string, enum: [a], description: S.}",
            "other types take none",
        ),
        (
            "name: demo\ndescription: D.\nargs:\n  - {name: d, type: enum, enum: [a, a], description: D.}",
            "duplicate enum options",
        ),
    ],
)
def test_invalid_front_matter_is_rejected(front: str, error: str):
    with pytest.raises(ValueError, match=error):
        read_front_matter(f"---\n{front}\n---\n")


def test_alias_bomb_is_rejected_quickly(tmp_path: Path):
    _write_skill(tmp_path, "bomb", _BOMB + "name: bomb\ndescription: Alias bomb.")
    started = time.monotonic()
    registry, diagnostics = SkillRegistry.discover([SkillSource("user", tmp_path)])
    assert time.monotonic() - started < 1
    assert registry.skills == () and len(diagnostics) == 1
