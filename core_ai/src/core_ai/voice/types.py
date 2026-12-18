from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

AudioEncoding = Literal["pcm16", "pcmu", "pcma"]


@dataclass(frozen=True, slots=True)
class AudioFormat:
    encoding: AudioEncoding
    sample_rate: int


@dataclass(frozen=True, slots=True)
class VoiceInfo:
    id: str
    label: str
    traits: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VoiceSources:
    model: str
    voices: str
    reasoning_efforts: str
    audio: str
    languages: str = ""


@dataclass(frozen=True, slots=True)
class VoiceModelSpec:
    id: str
    provider: str
    voices: tuple[VoiceInfo, ...]
    default_voice: str
    audio_input: tuple[AudioFormat, ...]
    audio_output: tuple[AudioFormat, ...]
    reasoning_efforts: tuple[str, ...] = ()
    sources: VoiceSources | None = None
    languages: tuple[str, ...] = ()

    @property
    def full_id(self) -> str:
        return f"{self.provider}:{self.id}"


SpeechKind = Literal["tts", "stt"]


@dataclass(frozen=True, slots=True)
class SpeechSources:
    model: str
    voices: str
    languages: str


@dataclass(frozen=True, slots=True)
class SpeechModelSpec:
    id: str
    provider: str
    kind: SpeechKind
    voices: tuple[VoiceInfo, ...]
    default_voice: str
    languages: tuple[str, ...]
    sources: SpeechSources

    @property
    def full_id(self) -> str:
        return f"{self.provider}:{self.id}"
