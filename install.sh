#!/bin/sh
# Symphony installer.
#   curl -fsSL https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/install.sh | sh
#
# Installs the `symphony` command (PyPI package `symphony-code`) as a uv tool,
# pinned to the latest GitHub release. The package carries Symphony Web.
# Re-running upgrades.
#
# Environment:
#   SYMPHONY_VERSION   release to install, e.g. 0.0.1 or v0.0.1 (default: latest release)
#   SYMPHONY_DIAGRAMS  set to 1 to install the diagrams extra (Mermaid in the TUI)
# Options:
#   --diagrams        install symphony-code[diagrams] (same as SYMPHONY_DIAGRAMS=1)
#   --uninstall       remove the Symphony uv tool
#   -h, --help        show this help
#
# All logic lives in main(), invoked on the last line, so a partially
# downloaded script never runs.

set -eu

REPO="Sarthakischauhan/symphony"
PACKAGE="symphony-code"
COMMAND="symphony"

say() { printf '%s\n' "symphony-install: $*"; }
err() {
    printf '%s\n' "symphony-install: error: $1" >&2
    if [ "${2:-}" != "" ]; then
        printf '%s\n' "symphony-install: hint: $2" >&2
    fi
    exit 1
}
has() { command -v "$1" >/dev/null 2>&1; }

usage() {
    cat <<USAGE
Symphony installer

Usage: sh install.sh [--diagrams] [--uninstall] [--help]

Environment:
  SYMPHONY_VERSION   release to install (e.g. 0.0.1); default: latest GitHub release
  SYMPHONY_DIAGRAMS  set to 1 to install the diagrams extra (Mermaid in the TUI)

Re-running keeps an already-installed diagrams extra (detected with
uv tool list --show-extras). Pass --diagrams or SYMPHONY_DIAGRAMS=1
to add it on a first install or a machine that does not have it yet.
USAGE
}

detect_platform() {
    os=$(uname -s 2>/dev/null || echo unknown)
    arch=$(uname -m 2>/dev/null || echo unknown)
    case "$os" in
        Linux) os=linux ;;
        Darwin) os=macos ;;
        MINGW* | MSYS* | CYGWIN* | Windows_NT)
            err "Windows is not supported by this installer ($os)." \
                "Use WSL, or install manually: uv tool install $PACKAGE" ;;
        *) err "unsupported operating system: $os" "Symphony's installer supports macOS and Linux." ;;
    esac
    case "$arch" in
        x86_64 | amd64) arch=x86_64 ;;
        arm64 | aarch64) arch=arm64 ;;
        *) err "unsupported architecture: $arch" "Supported: x86_64, arm64/aarch64." ;;
    esac
    say "platform: $os/$arch"
}

find_uv() {
    if has uv; then
        UV=$(command -v uv)
        return 0
    fi
    for candidate in "${XDG_BIN_HOME:-}/uv" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
        if [ -x "$candidate" ]; then
            UV=$candidate
            return 0
        fi
    done
    return 1
}

ensure_uv() {
    if find_uv; then
        say "using uv: $UV"
        return 0
    fi
    has curl || err "curl is required to install uv." "Install curl with your package manager, then re-run."
    say "uv not found; installing it with astral's official installer"
    curl -LsSf https://astral.sh/uv/install.sh | sh ||
        err "uv installation failed." "See https://docs.astral.sh/uv/getting-started/installation/ and re-run this script."
    find_uv || err "uv was installed but could not be found in ~/.local/bin or ~/.cargo/bin." \
        "Open a new shell (or add uv's directory to PATH) and re-run."
    say "using uv: $UV"
}

resolve_version() {
    version=${SYMPHONY_VERSION:-}
    if [ -z "$version" ]; then
        has curl || err "curl is required to look up the latest release." "Set SYMPHONY_VERSION=<version> to skip the lookup."
        say "looking up the latest release of $REPO"
        json=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null) ||
            err "could not find a published GitHub release for $REPO." \
                "Check https://github.com/$REPO/releases, or set SYMPHONY_VERSION=<version>."
        version=$(printf '%s\n' "$json" | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
        [ -n "$version" ] || err "could not parse the latest release tag from the GitHub API." \
            "Set SYMPHONY_VERSION=<version> and re-run."
    fi
    version=${version#v}
    say "version: $version"
}

check_path() {
    bindir=$("$UV" tool dir --bin 2>/dev/null) || bindir="$HOME/.local/bin"
    case ":$PATH:" in
        *":$bindir:"*)
            say "'$COMMAND' is on your PATH ($bindir)"
            return 0 ;;
    esac
    say "'$COMMAND' was installed to $bindir, which is not on your PATH."
    shell_name=$(basename "${SHELL:-sh}")
    case "$shell_name" in
        zsh) rc="$HOME/.zshrc"; line="export PATH=\"$bindir:\$PATH\"" ;;
        bash) rc="$HOME/.bashrc"; line="export PATH=\"$bindir:\$PATH\"" ;;
        fish) rc="$HOME/.config/fish/config.fish"; line="fish_add_path \"$bindir\"" ;;
        *) rc="$HOME/.profile"; line="export PATH=\"$bindir:\$PATH\"" ;;
    esac
    say "add this line to $rc, then open a new shell:"
    printf '\n    %s\n\n' "$line"
}

want_diagrams() {
    case "${SYMPHONY_DIAGRAMS:-}" in
        1 | true | yes | TRUE | YES | True) return 0 ;;
    esac
    [ "${diagrams:-}" = 1 ]
}

# The already-installed tool's extras, from `uv tool list --show-extras`
# (e.g. "symphony-code v0.0.13 [extras: diagrams]").
has_diagrams_extra() {
    list=$("$UV" tool list --show-extras 2>/dev/null) || return 1
    line=$(printf '%s\n' "$list" | grep "^$PACKAGE " | head -n 1)
    [ -n "$line" ] || return 1
    case "$line" in
        *'[extras:'*)
            extras=${line#*'[extras:'}
            extras=${extras%%']'*}
            case ",$(printf '%s' "$extras" | tr -d ' ')," in
                *,diagrams,*) return 0 ;;
            esac
            ;;
    esac
    return 1
}

package_spec() {
    if want_diagrams || has_diagrams_extra; then
        printf '%s\n' "${PACKAGE}[diagrams]==$version"
    else
        printf '%s\n' "$PACKAGE==$version"
    fi
}

do_install() {
    detect_platform
    ensure_uv
    resolve_version
    spec=$(package_spec)
    if want_diagrams; then
        say "installing $spec as a uv tool (re-running upgrades)"
    elif has_diagrams_extra; then
        say "installing $spec as a uv tool (keeping the already-installed diagrams extra)"
    else
        say "installing $spec as a uv tool (re-running upgrades)"
    fi
    "$UV" tool install --force --python ">=3.11" "$spec" ||
        err "uv tool install $spec failed." \
            "Check that version $version exists on PyPI (https://pypi.org/project/$PACKAGE/) and your network is up."
    bindir=$("$UV" tool dir --bin 2>/dev/null) || bindir="$HOME/.local/bin"
    say "running $COMMAND doctor --check --offline"
    "$bindir/$COMMAND" doctor --check --offline ||
        say "doctor found problems or could not run; run '$COMMAND doctor' for details."
    check_path
    say "done. Run '$COMMAND --version' to verify."
}

do_uninstall() {
    find_uv || err "uv not found, so there is nothing to uninstall via uv." "If uv lives elsewhere, add it to PATH and re-run."
    if "$UV" tool list 2>/dev/null | grep -q "^$PACKAGE "; then
        "$UV" tool uninstall "$PACKAGE" || err "uv tool uninstall $PACKAGE failed." "Try running it manually: uv tool uninstall $PACKAGE"
        say "uninstalled $PACKAGE"
    else
        say "$PACKAGE is not installed as a uv tool; nothing to do"
    fi
}

main() {
    action=install
    for arg in "$@"; do
        case "$arg" in
            --diagrams) diagrams=1 ;;
            --uninstall) action=uninstall ;;
            -h | --help) usage; exit 0 ;;
            *) err "unknown option: $arg" "Run with --help for usage." ;;
        esac
    done
    if [ "$(id -u 2>/dev/null || echo 1)" = "0" ]; then
        say "warning: running as root; Symphony installs per user and never needs sudo"
    fi
    case "$action" in
        install) do_install ;;
        uninstall) do_uninstall ;;
    esac
}

main "$@"
