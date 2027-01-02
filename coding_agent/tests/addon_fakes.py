"""An empty user-addon runtime for test doubles that stand in for CodingAgent."""

from coding_agent.extensions.user_addons.runtime import UserAddonRuntime

from core_harness import EMPTY_SNAPSHOT


def no_user_addons() -> UserAddonRuntime:
    return UserAddonRuntime(builtin_tool_names=(), loader=lambda _names: EMPTY_SNAPSHOT)
