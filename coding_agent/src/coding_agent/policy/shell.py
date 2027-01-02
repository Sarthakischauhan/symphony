"""Parse a bash command line into the argv of every command it would run.

``plain`` is the only property allow decisions may rely on. It is true when the
line is nothing but literal words joined by ``&&``, ``||``, ``;``, ``|`` or a
newline, so the parsed argv is exactly what the shell executes. Anything else
(expansions, subshells, comments, file redirects, syntax errors) is not plain,
and neither is text that tree-sitter and a shell split into words differently:
line continuations, control characters and Unicode spaces.
Deny and ask rules use ``commands`` instead, which also lists commands nested in
those constructs on a best-effort basis.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Language, Node

PLAIN_STRUCTURE = frozenset({"program", "list", "pipeline", "redirected_statement"})
PLAIN_OPERATORS = frozenset({"&&", "||", ";", "|", "\n"})
DISCARD_OPERATORS = frozenset({">", ">>", "&>", "&>>"})
GLOB_CHARACTERS = frozenset("*?[")
UNSAFE_WORD_CHARACTERS = frozenset("{}$`'\"")
MAX_NESTED_SHELLS = 4

_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_DOUBLE_QUOTE_ESCAPE = re.compile(r"\\([$`\"\\\n])")
_GAP = re.compile(r"[ \t\n]*")
_TOKENIZED_DIFFERENTLY = re.compile(r"\\\n|[\x00-\x08\x0b-\x1f\x7f]|[^\S \t\n]")

SHELLS = frozenset({"bash", "dash", "ksh", "sh", "zsh"})


@dataclass(frozen=True)
class WrapperSpec:
    value_flags: frozenset[str] = frozenset()
    positionals: int = 0


WRAPPERS: dict[str, WrapperSpec] = {
    "builtin": WrapperSpec(),
    "command": WrapperSpec(),
    "doas": WrapperSpec(frozenset({"-u", "-C"})),
    "env": WrapperSpec(frozenset({"-u", "-C", "--unset", "--chdir"})),
    "exec": WrapperSpec(frozenset({"-a"})),
    "nice": WrapperSpec(frozenset({"-n", "--adjustment"})),
    "nohup": WrapperSpec(),
    "setsid": WrapperSpec(),
    "stdbuf": WrapperSpec(frozenset({"-i", "-o", "-e"})),
    "sudo": WrapperSpec(frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-r", "-t", "-U"})),
    "time": WrapperSpec(frozenset({"-f", "-o"})),
    "timeout": WrapperSpec(frozenset({"-k", "-s", "--kill-after", "--signal"}), positionals=1),
    "xargs": WrapperSpec(frozenset({"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a"})),
}

_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


@dataclass(frozen=True)
class ShellCommand:
    argv: tuple[str, ...]
    source: str

    @property
    def text(self) -> str:
        return " ".join(self.argv).replace("\n", " ")


@dataclass(frozen=True)
class ShellAnalysis:
    commands: tuple[ShellCommand, ...]
    plain: bool


@lru_cache(maxsize=256)
def analyze_shell(command: str) -> ShellAnalysis:
    from tree_sitter import Parser

    data = command.encode("utf-8", "surrogatepass")
    root = Parser(_language()).parse(data).root_node
    plain = not root.has_error and _TOKENIZED_DIFFERENTLY.search(command) is None
    found: list[tuple[int, list[str], str]] = []
    trailing: list[tuple[int, list[str]]] = []
    covered: list[tuple[int, int]] = []
    stack = [(root, False)]
    while stack:
        node, nested = stack.pop()
        if node.type == "command":
            argv, literal = _command_words(node)
            plain = plain and literal
            if argv:
                found.append((node.start_byte, argv, _text(node)))
            covered.extend((child.start_byte, child.end_byte) for child in node.children)
            stack.extend((child, True) for child in node.children)
        elif node.type == "file_redirect":
            covered.append((node.start_byte, node.end_byte))
            destinations = _redirect_destinations(node)
            plain = plain and _discards_output(node, destinations) and _descriptor_is_clear(data, node)
            if len(destinations) > 1:
                trailing.append((node.start_byte, [_word(item) for item in destinations[1:]]))
            stack.extend((child, True) for child in node.children)
        elif node.child_count:
            plain = plain and (nested or node.type in PLAIN_STRUCTURE)
            stack.extend((child, nested) for child in node.children)
        elif not nested:
            covered.append((node.start_byte, node.end_byte))
            plain = plain and node.type in PLAIN_OPERATORS
    commands = _attach_trailing_words(found, trailing)
    return ShellAnalysis(commands=commands, plain=plain and bool(commands) and _only_whitespace_between(data, covered))


def rule_texts(command: str) -> set[str]:
    """Every spelling of ``command`` and its nested commands that a deny or ask rule should see."""
    texts = {command}
    pending = [(command, 0)]
    while pending:
        line, depth = pending.pop()
        for item in analyze_shell(line).commands:
            texts |= {item.source, item.text}
            for argv in _unwrap(item.argv):
                texts.add(" ".join(argv))
                texts.add(" ".join((argv[0].rsplit("/", 1)[-1], *argv[1:])))
                if depth < MAX_NESTED_SHELLS:
                    pending.extend((script, depth + 1) for script in _nested_scripts(argv))
    return texts


@lru_cache(maxsize=1)
def _language() -> Language:
    import tree_sitter_bash
    from tree_sitter import Language

    return Language(tree_sitter_bash.language())


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "surrogatepass")


def _command_words(node: Node) -> tuple[list[str], bool]:
    argv: list[str] = []
    literal = True
    end = -1
    for child in node.children:
        literal = literal and (child.type == "file_redirect" or child.start_byte > end)
        end = child.end_byte
        if child.type == "command_name":
            child = child.children[0] if child.child_count == 1 else child
        elif child.type == "file_redirect":
            continue
        elif child.type == "variable_assignment":
            literal = False
            continue
        value = _argument(child)
        literal = literal and value is not None
        argv.append(_word(child) if value is None else value)
    return argv, literal


def _argument(node: Node) -> str | None:
    parts = _literal_parts(node)
    if parts is None:
        return None
    value = "".join(text for text, _ in parts)
    has_glob = any(glob for _, glob in parts)
    if has_glob and (value[0] in GLOB_CHARACTERS or value[0] == "-"):
        return None
    return value


def _literal_parts(node: Node) -> list[tuple[str, bool]] | None:
    raw = _text(node)
    if node.type in {"word", "number"} and not node.child_count:
        bare = _ESCAPE.sub("", raw)
        if UNSAFE_WORD_CHARACTERS & set(bare) or "\n" in raw:
            return None
        value = _ESCAPE.sub(lambda match: match[1], raw)
        return [(value, bool(GLOB_CHARACTERS & set(bare)))]
    if node.type == "raw_string":
        return [(raw[1:-1], False)]
    if node.type == "string" and all(child.type in {'"', "string_content"} for child in node.children):
        return [(_DOUBLE_QUOTE_ESCAPE.sub(lambda match: "" if match[1] == "\n" else match[1], raw[1:-1]), False)]
    if node.type == "concatenation":
        parts: list[tuple[str, bool]] = []
        end = node.start_byte
        for child in node.children:
            inner = _literal_parts(child)
            if inner is None or child.start_byte != end:
                return None
            parts.extend(inner)
            end = child.end_byte
        return parts
    return None


def _word(node: Node) -> str:
    parts = _literal_parts(node)
    if parts is not None:
        return "".join(text for text, _ in parts)
    raw = _text(node)
    return raw[1:-1] if node.type == "string" else raw


def _redirect_destinations(node: Node) -> list[Node]:
    return [child for child in node.children if child.is_named and child.type != "file_descriptor"]


def _discards_output(node: Node, destinations: Sequence[Node]) -> bool:
    operators = [child.type for child in node.children if not child.is_named]
    if len(operators) != 1 or len(destinations) != 1:
        return False
    target = _argument(destinations[0])
    if operators[0] in DISCARD_OPERATORS:
        return target == "/dev/null"
    return operators[0] == ">&" and target in {"1", "2"}


def _descriptor_is_clear(data: bytes, node: Node) -> bool:
    before = data[max(node.start_byte - 1, 0):node.start_byte]
    descriptor = node.children[0]
    if descriptor.type != "file_descriptor":
        return not before.isdigit()
    return _text(descriptor).isdigit() and descriptor.end_byte - descriptor.start_byte == 1 and before in {b" ", b"\t"}


def _attach_trailing_words(
    found: list[tuple[int, list[str], str]], trailing: list[tuple[int, list[str]]]
) -> tuple[ShellCommand, ...]:
    ordered = sorted(found, key=lambda item: item[0])
    for start, words in sorted(trailing, key=lambda item: item[0]):
        owners = [item for item in ordered if item[0] < start]
        if owners:
            owners[-1][1].extend(words)
        else:
            ordered.insert(0, (start, words, " ".join(words)))
    return tuple(ShellCommand(argv=tuple(argv), source=source) for _, argv, source in ordered)


def _only_whitespace_between(data: bytes, covered: list[tuple[int, int]]) -> bool:
    position = 0
    for start, end in sorted(covered):
        if start > position and _GAP.fullmatch(data[position:start].decode("utf-8", "surrogatepass")) is None:
            return False
        position = max(position, end)
    return _GAP.fullmatch(data[position:].decode("utf-8", "surrogatepass")) is not None


def _unwrap(argv: Sequence[str]) -> Iterator[tuple[str, ...]]:
    pending = [0]
    seen: set[int] = set()
    while pending:
        start = pending.pop()
        if start in seen or start >= len(argv):
            continue
        seen.add(start)
        current = tuple(argv[start:])
        yield current
        name = current[0].rsplit("/", 1)[-1]
        if name == "find":
            pending.extend(start + index + 1 for index, word in enumerate(current) if word in _FIND_EXEC)
        elif name in WRAPPERS:
            pending.append(start + _wrapped_command_offset(current, WRAPPERS[name]))


def _wrapped_command_offset(argv: Sequence[str], spec: WrapperSpec) -> int:
    index = 1
    positionals = spec.positionals
    while index < len(argv):
        word = argv[index]
        if word in spec.value_flags:
            index += 2
        elif word.startswith("-") or _ASSIGNMENT.match(word):
            index += 1
        elif positionals:
            positionals -= 1
            index += 1
        else:
            break
    return index


def _nested_scripts(argv: Sequence[str]) -> list[str]:
    name = argv[0].rsplit("/", 1)[-1]
    if name == "eval":
        return [" ".join(argv[1:])]
    if name in SHELLS:
        for index, word in enumerate(argv[1:], start=1):
            if word.startswith("-") and not word.startswith("--") and "c" in word:
                return list(argv[index + 1:index + 2])
    return []
