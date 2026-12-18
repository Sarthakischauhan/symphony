from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from core_ai.voice.session import VoiceConfig
from core_ai.voice.types import AudioFormat

AI_GATEWAY_BASE_URL = "https://ai-gateway.vercel.sh/v4/ai"
AI_GATEWAY_PROTOCOL_VERSION = "0.0.1"
REALTIME_SUBPROTOCOL = "ai-gateway-realtime.v1"
AUTH_SUBPROTOCOL_PREFIX = "ai-gateway-auth."

_AUDIO_TYPES: dict[str, str] = {
    "pcm16": "audio/pcm",
    "pcmu": "audio/pcmu",
    "pcma": "audio/pcma",
}


def audio_format(audio: AudioFormat) -> dict[str, Any]:
    return {"type": _AUDIO_TYPES[audio.encoding], "rate": audio.sample_rate}


def provider_options(model_id: str, effort: str) -> dict[str, Any]:
    owner = model_id.split("/", 1)[0]
    if owner != "google":
        raise ValueError(f"AI Gateway documents no realtime reasoning effort option for {model_id}")
    return {"google": {"thinkingConfig": {"thinkingLevel": effort.upper()}}}


def session_config(config: VoiceConfig, model_id: str) -> dict[str, Any]:
    session: dict[str, Any] = {
        "instructions": config.instructions,
        "outputModalities": ["audio"],
        "inputAudioFormat": audio_format(config.audio),
        "outputAudioFormat": audio_format(config.audio),
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "turnDetection": {"type": "server-vad"} if config.turn_detection == "server_vad" else None,
        "tools": [_tool(tool) for tool in config.tools],
    }
    if config.voice:
        session["voice"] = config.voice
    if config.reasoning_effort is not None:
        session["providerOptions"] = provider_options(model_id, config.reasoning_effort)
    return session


def realtime_url(base_url: str, model_id: str) -> str:
    return f"{base_url.replace('http', 'ws', 1)}/realtime-model?{urlencode({'ai-model-id': model_id})}"


def client_secret_url(base_url: str) -> str:
    scheme, rest = base_url.split("://", 1)
    return f"{scheme}://{rest.split('/', 1)[0]}/v1/realtime/client-secrets"


def subprotocols(token: str) -> list[str]:
    return [REALTIME_SUBPROTOCOL, f"{AUTH_SUBPROTOCOL_PREFIX}{token}"]


def _tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {"type": "function", **tool}
