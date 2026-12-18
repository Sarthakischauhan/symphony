from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Literal, Optional, Union

from core_ai.voice.types import AudioFormat

TurnDetection = Literal["server_vad", "manual"]
FrameDirection = Literal["sent", "received"]
FrameObserver = Callable[[FrameDirection, Union[str, bytes]], None]


@dataclass(frozen=True, slots=True)
class VoiceConfig:
    voice: str
    instructions: str = ""
    tools: tuple[dict[str, Any], ...] = ()
    reasoning_effort: Optional[str] = None
    audio: AudioFormat = AudioFormat("pcm16", 24000)
    turn_detection: TurnDetection = "server_vad"
    language: Optional[str] = None


@dataclass(frozen=True, slots=True)
class SpeechStarted:
    type: Literal["speech_started"] = "speech_started"


@dataclass(frozen=True, slots=True)
class SpeechStopped:
    type: Literal["speech_stopped"] = "speech_stopped"


@dataclass(frozen=True, slots=True)
class UserTranscript:
    text: str
    type: Literal["user_transcript"] = "user_transcript"


@dataclass(frozen=True, slots=True)
class AudioDelta:
    audio: bytes
    type: Literal["audio_delta"] = "audio_delta"


@dataclass(frozen=True, slots=True)
class VoiceError:
    message: str
    type: Literal["error"] = "error"


@dataclass(frozen=True, slots=True)
class VoiceClosed:
    type: Literal["closed"] = "closed"


VoiceEvent = Union[SpeechStarted, SpeechStopped, UserTranscript, AudioDelta, VoiceError, VoiceClosed]


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str
    type: Literal["text_delta"] = "text_delta"


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str
    type: Literal["tool_call"] = "tool_call"


@dataclass(frozen=True, slots=True)
class ResponseDone:
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    error: Optional[str] = None
    type: Literal["response_done"] = "response_done"


ResponseEvent = Union[TextDelta, ToolCall, ResponseDone]


class VoiceSession(ABC):
    model_id: str
    config: VoiceConfig

    @abstractmethod
    async def send_audio(self, audio: bytes) -> None: ...

    @abstractmethod
    async def add_message(self, role: Literal["user", "assistant"], text: str) -> None: ...

    @abstractmethod
    async def add_tool_call(self, call_id: str, name: str, arguments: str) -> None: ...

    @abstractmethod
    async def add_tool_result(self, call_id: str, output: str) -> None: ...

    @abstractmethod
    async def respond(self) -> None: ...

    @abstractmethod
    async def cancel(self) -> None: ...

    @abstractmethod
    async def update(self, config: VoiceConfig) -> None: ...

    @abstractmethod
    def events(self) -> AsyncIterator[VoiceEvent]: ...

    @abstractmethod
    def response(self) -> AsyncIterator[ResponseEvent]: ...

    @abstractmethod
    async def aclose(self) -> None: ...
