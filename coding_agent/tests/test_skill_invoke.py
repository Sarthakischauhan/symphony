from pathlib import Path

from coding_agent.config.catalog import SlashCommand, command_matches
from coding_agent.extensions.skills.invoke import parse_skill_trigger, prepare_turn
from coding_agent.extensions.skills.models import Skill, SkillSource
from coding_agent.extensions.skills.registry import SkillRegistry


def _skill(name: str, path: Path) -> Skill:
    return Skill(name, f"Do {name}.", path, "user")


def test_leading_skill_and_plugin_skill_force_a_read(tmp_path: Path):
    review = _skill("review", tmp_path / "review" / "SKILL.md")
    plugin = _skill("search:lookup", tmp_path / "lookup" / "SKILL.md")
    registry = SkillRegistry((review, plugin))
    reserved = frozenset({"skills", "help"})

    one = parse_skill_trigger("/review the diff", registry, reserved=reserved)
    assert one is not None and one.skills == (review,) and one.remainder == "the diff"

    namespaced = parse_skill_trigger("/search:lookup", registry, reserved=reserved)
    assert namespaced is not None and namespaced.skills == (plugin,) and namespaced.remainder == ""

    chained = parse_skill_trigger("  /review /search:lookup  both", registry, reserved=reserved)
    assert chained is not None and chained.skills == (review, plugin) and chained.remainder == "both"


def test_commands_mid_message_and_unknown_names_are_not_skills(tmp_path: Path):
    review = _skill("review", tmp_path / "SKILL.md")
    registry = SkillRegistry((review,))
    reserved = frozenset({"skills"})

    assert parse_skill_trigger("/skills add x", registry, reserved=reserved) is None
    assert parse_skill_trigger("please /review this", registry, reserved=reserved) is None
    assert parse_skill_trigger("/missing now", registry, reserved=reserved) is None
    assert parse_skill_trigger("/review/extra", registry, reserved=reserved) is None


def test_a_chain_stops_at_six(tmp_path: Path):
    skills = tuple(_skill(f"s{index}", tmp_path / f"s{index}.md") for index in range(8))
    registry = SkillRegistry(skills)
    text = " ".join(f"/{skill.name}" for skill in skills) + " tail"
    trigger = parse_skill_trigger(text, registry)
    assert trigger is not None
    assert [skill.name for skill in trigger.skills] == [f"s{index}" for index in range(6)]
    assert trigger.remainder == "/s6 /s7 tail"


def test_prepare_turn_rewrites_only_a_loaded_skill(tmp_path: Path):
    path = tmp_path / "SKILL.md"
    skill = Skill("orient-first", "Map owners.", path, "bundled")

    class Agent:
        skills = type("Skills", (), {"registry": SkillRegistry((skill,))})()
        config = type("Config", (), {"skills": type("Switch", (), {"enabled": True, "disabled": [], "settings": {}})()})()
        user_addons = type("Addons", (), {"surface": type("Surface", (), {"slash_commands": ()})()})()

    agent = Agent()
    forced = prepare_turn(agent, "/orient-first map auth")
    assert "read_file" in forced and str(path) in forced and forced.endswith("map auth")
    assert prepare_turn(agent, "/help") == "/help"
    assert prepare_turn(agent, "plain text") == "plain text"
    agent.config.skills.enabled = False
    assert prepare_turn(agent, "/orient-first map auth") == "/orient-first map auth"
    agent.config.skills.enabled = True
    agent.config.skills.disabled = ["orient-first"]
    agent.config.skills.settings = {}
    assert prepare_turn(agent, "/orient-first map auth") == "/orient-first map auth"
    assert prepare_turn(type("Bare", (), {})(), "/orient-first") == "/orient-first"


def test_skill_names_complete_without_taking_command_prefixes():
    skills = (
        SlashCommand("review", "Review a diff.", "[request]"),
        SlashCommand("search:lookup", "Look up a symbol.", "[request]"),
    )
    assert [item.name for item in command_matches("/rev", extra=skills)] == ["review"]
    assert [item.name for item in command_matches("/search:", extra=skills)] == ["search:lookup"]
    assert [item.name for item in command_matches("/sk", extra=skills)] == ["skills"]


def test_plugin_namespace_parses_from_front_matter(tmp_path: Path):
    root = tmp_path / "lookup"
    root.mkdir()
    (root / "SKILL.md").write_text("---\nname: lookup\ndescription: Find a symbol.\n---\nLook it up.\n")
    registry, diagnostics = SkillRegistry.discover([SkillSource("plugin", tmp_path, "search")])
    assert diagnostics == ()
    assert registry.get("search:lookup") is not None
    trigger = parse_skill_trigger("/search:lookup the caller", registry)
    assert trigger is not None and trigger.skills[0].name == "search:lookup"
