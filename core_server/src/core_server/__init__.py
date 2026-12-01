"""core_server: a FastAPI service that runs ``core_harness`` agents and streams their events over SSE.

``config`` holds the wire models, ``ServerConfig`` and the model catalog;
``runs`` the run manager and backends; ``app`` the routes and middleware.
"""

from core_server.app import PACKAGE_VERSION, create_app, create_router, encode_sse, install_middlewares
from core_server.config import (DEFAULT_SYSTEM_PROMPT, AddonFactory, AnswerRequest, ModelRegistryResponse,
                                RegistryModel, RegistryProvider, RunAccepted, RunAuthorizer, RunContext,
                                RunContextResolver, RunInterrupted, RunRequest, RunStatus, RunStatusResponse,
                                RunSubmission, ServerConfig, SubagentFactory, SupportedModel, ThinkingLevel,
                                allow_run_access, anonymous_run_context, build_config)
from core_server.runs import (InProcessRunBackend, RunBackend, RunCapacityError, RunControl, RunExecutor,
                              RunManager, RunState)

__all__ = [
    "AddonFactory", "AnswerRequest", "DEFAULT_SYSTEM_PROMPT", "InProcessRunBackend", "ModelRegistryResponse",
    "PACKAGE_VERSION", "RegistryModel", "RegistryProvider", "RunAccepted", "RunAuthorizer", "RunBackend",
    "RunCapacityError", "RunContext", "RunContextResolver", "RunControl", "RunExecutor", "RunInterrupted",
    "RunManager", "RunRequest", "RunState", "RunStatus", "RunStatusResponse", "RunSubmission", "ServerConfig",
    "SubagentFactory", "SupportedModel", "ThinkingLevel", "allow_run_access", "anonymous_run_context",
    "build_config", "create_app", "create_router", "encode_sse", "install_middlewares",
]
