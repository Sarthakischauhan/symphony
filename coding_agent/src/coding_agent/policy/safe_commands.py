"""Built-in argv allowlists for commands that run without a prompt in ask mode.

A flag that is not listed here makes the command ask. Flags are checked after
``--`` too, because whether ``--`` ends option parsing depends on the flag
before it. For the same reason ``git branch`` and ``git tag`` accept ``--sort``
and ``--format`` only as ``--sort=key``: written apart, they would take a
following ``--list`` as their value and leave git in create mode.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FlagSpec:
    long: frozenset[str] = frozenset()
    short: str = ""
    short_values: str = ""
    count: bool = False

    def allows(self, args: Sequence[str]) -> bool:
        return all(self._allows_one(arg) for arg in args)

    def _allows_one(self, arg: str) -> bool:
        if not arg.startswith("-") or arg in {"-", "--"}:
            return True
        if arg.startswith("--"):
            return arg.partition("=")[0] in self.long
        if self.count and arg[1:].isdecimal():
            return True
        for letter in arg[1:]:
            if letter in self.short_values:
                return True
            if letter not in self.short:
                return False
        return True


def _long(names: str) -> frozenset[str]:
    return frozenset(f"--{name}" for name in names.split())


_DIFF_LONG = _long(
    "abbrev binary cached check color color-words compact-summary cumulative diff-algorithm diff-filter dirstat "
    "exit-code find-copies find-copies-harder find-renames full-index function-context histogram ignore-all-space "
    "ignore-blank-lines ignore-cr-at-eol ignore-space-at-eol ignore-space-change ignore-submodules inter-hunk-context "
    "merge-base minimal name-only name-status no-abbrev no-color no-ext-diff no-patch no-prefix no-relative "
    "no-renames no-textconv numstat patch patch-with-raw patch-with-stat patience pickaxe-all pickaxe-regex quiet "
    "raw relative shortstat staged stat submodule summary text unified word-diff word-diff-regex"
)
_LOG_LONG = _DIFF_LONG | _long(
    "abbrev-commit after all all-match ancestry-path author author-date-order basic-regexp before boundary branches "
    "cc cherry cherry-mark cherry-pick children committer date date-order decorate decorate-refs "
    "decorate-refs-exclude exclude expand-tabs extended-regexp first-parent fixed-strings follow format "
    "full-history glob graph grep invert-grep left-only left-right max-count max-parents merges min-parents "
    "no-abbrev-commit no-decorate no-expand-tabs no-graph no-merges no-notes no-walk not notes oneline parents "
    "perl-regexp pretty regexp-ignore-case relative-date remotes remove-empty reverse right-only "
    "simplify-by-decoration simplify-merges since skip source sparse tags topo-order until walk-reflogs"
)
_DIFF = FlagSpec(_DIFF_LONG, short="abpqRsuwWz", short_values="BCGMSUl")
_LOG = FlagSpec(_LOG_LONG, short="abcEFgimpqRsuwWz", short_values="BCGLMSUln", count=True)

_GIT_READ: dict[str, FlagSpec] = {
    "check-ignore": FlagSpec(_long("no-index non-matching quiet stdin verbose"), short="nqvz"),
    "describe": FlagSpec(_long(
        "abbrev all always broken candidates contains dirty exact-match exclude first-parent long match tags"
    )),
    "diff": _DIFF,
    "log": _LOG,
    "ls-files": FlagSpec(_long(
        "abbrev cached deduplicate deleted directory eol error-unmatch exclude exclude-standard full-name ignored "
        "killed modified no-empty-directory others recurse-submodules stage unmerged"
    ), short="cdikmostuvz", short_values="xX"),
    "rev-parse": FlagSpec(_long(
        "abbrev-ref absolute-git-dir all branches git-common-dir git-dir is-bare-repository is-inside-git-dir "
        "is-inside-work-tree is-shallow-repository quiet remotes short show-cdup show-prefix "
        "show-superproject-working-tree show-toplevel symbolic symbolic-full-name tags verify"
    ), short="q"),
    "show": _LOG,
    "status": FlagSpec(_long(
        "ahead-behind branch column find-renames ignore-submodules ignored long no-ahead-behind no-column no-renames "
        "porcelain renames short show-stash untracked-files verbose"
    ), short="bsvz", short_values="u"),
}

_LIST_FILTERS = _long("contains list merged no-contains no-merged points-at")
_LIST_VALUE_FLAGS = _long("format sort")
_GIT_LIST: dict[str, FlagSpec] = {
    "branch": FlagSpec(_LIST_FILTERS | _long(
        "abbrev all color column format ignore-case no-abbrev no-color no-column remotes show-current sort verbose"
    ), short="airv"),
    "tag": FlagSpec(_LIST_FILTERS | _long(
        "color column format ignore-case no-color no-column sort"
    ), short="il", short_values="n"),
}

_RG = FlagSpec(_long(
    "after-context before-context binary block-buffered byte-offset case-sensitive color colors column context "
    "context-separator count count-matches crlf debug encoding engine field-context-separator field-match-separator "
    "file files files-with-matches files-without-match fixed-strings follow glob glob-case-insensitive heading help "
    "hidden iglob ignore-case ignore-file include-zero invert-match json line-buffered line-number line-regexp "
    "max-columns max-columns-preview max-count max-depth max-filesize multiline multiline-dotall no-config "
    "no-filename no-ignore no-ignore-dot no-ignore-exclude no-ignore-files no-ignore-global "
    "no-ignore-messages no-ignore-parent no-ignore-vcs no-line-number no-messages no-require-git no-unicode null "
    "null-data one-file-system only-matching passthru path-separator pcre2 pretty quiet regexp replace smart-case "
    "sort sortr stats text threads trim type type-add type-clear type-list type-not unrestricted version vimgrep "
    "with-filename word-regexp"
), short=".0FHILNPSUVabchilnopqsuvwx", short_values="ABCEMTdefgjmrt")

_RUFF_CHECK = FlagSpec(_long(
    "diff exclude exit-zero extend-exclude extend-ignore extend-select force-exclude ignore ignore-noqa isolated "
    "no-cache no-fix no-preview no-respect-gitignore output-format per-file-ignores preview quiet "
    "respect-gitignore select show-files show-settings silent statistics target-version verbose"
), short="enqsv")

_READ_ONLY_WITH_ANY_ARGUMENTS = frozenset({
    "grep", "head", "pwd", "tail", "type", "uname", "wc", "which", "whoami",
})

_TEST_RUNNERS: tuple[tuple[str, ...], ...] = (
    ("cargo", "test"),
    ("go", "test"),
    ("mypy",),
    ("npm", "test"),
    ("pnpm", "test"),
    ("pyright",),
    ("pytest",),
    ("uv", "run", "mypy"),
    ("uv", "run", "pyright"),
    ("uv", "run", "pytest"),
    ("uv", "run", "ruff", "check"),
)


def is_read_only(argv: Sequence[str], workspace: Path) -> bool:
    if not argv:
        return False
    if argv[0] in _READ_ONLY_WITH_ANY_ARGUMENTS:
        return True
    check = _CHECKS.get(argv[0])
    return check is not None and check(argv[1:], workspace)


def is_test_runner(argv: Sequence[str]) -> bool:
    return any(tuple(argv[:len(prefix)]) == prefix for prefix in _TEST_RUNNERS)


def controls_git(path: Path) -> bool:
    """Whether git takes configuration, and so commands to run, from ``path``."""
    parts = [part.casefold() for part in path.parts]
    return ".git" in parts or parts[-1:] == [".gitconfig"] or parts[-2:] == ["git", "config"]


def _date(args: Sequence[str], workspace: Path) -> bool:
    del workspace
    return all(arg in {"-u", "--utc"} or arg.startswith("+") for arg in args)


def _git(args: Sequence[str], workspace: Path) -> bool:
    if not args or _finds_bare_repository(workspace):
        return False
    subcommand, rest = args[0], args[1:]
    if subcommand == "remote":
        return _git_remote(rest)
    if subcommand in _GIT_LIST:
        return _GIT_LIST[subcommand].allows(rest) and _only_lists(subcommand, rest)
    spec = _GIT_READ.get(subcommand)
    return spec is not None and spec.allows(rest)


def _git_remote(args: Sequence[str]) -> bool:
    return not args or tuple(args) in {("-v",), ("--verbose",), ("show",)} or (
        args[0] == "get-url" and FlagSpec(_long("all push")).allows(args[1:])
    )


def _only_lists(subcommand: str, args: Sequence[str]) -> bool:
    if _LIST_VALUE_FLAGS & set(args):
        return False
    lists = any(arg.partition("=")[0] in _LIST_FILTERS for arg in args) or (subcommand == "tag" and "-l" in args)
    return lists or all(arg.startswith("-") for arg in args)


def _finds_bare_repository(workspace: Path) -> bool:
    for folder in (workspace, *workspace.parents):
        if (folder / ".git").exists():
            return False
        if all((folder / name).exists() for name in ("HEAD", "objects", "refs")):
            return True
    return False


def _rg(args: Sequence[str], workspace: Path) -> bool:
    del workspace
    return _RG.allows(args)


def _ruff(args: Sequence[str], workspace: Path) -> bool:
    del workspace
    return bool(args) and args[0] == "check" and _RUFF_CHECK.allows(args[1:])


_CHECKS: Mapping[str, Callable[[Sequence[str], Path], bool]] = {
    "date": _date,
    "git": _git,
    "rg": _rg,
    "ruff": _ruff,
}
