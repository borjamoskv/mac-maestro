"""One bounded utterance for the local selector. No network or audio subprocess."""

from __future__ import annotations

import re
import wave
from contextlib import suppress
from importlib import import_module
from pathlib import Path
from struct import error as StructError
from threading import Lock
from types import ModuleType

_RATE = 16_000
_MAX_SECONDS = 30
_MIN_GGML_BYTES = 512 * 1024
_MAX_WAV_BYTES = 2 * _RATE * _MAX_SECONDS + 65_536
_NATIVE_LOCK = Lock()


class VoiceError(ValueError):
    """Stop selection instead of falling back to another speech provider."""


def _wav(path: Path) -> bytes:
    with suppress(OSError, EOFError, wave.Error, StructError, ValueError, RuntimeError):
        if not path.is_file() or path.stat().st_size > _MAX_WAV_BYTES:
            raise OSError
        with wave.open(str(path), "rb") as stream:
            frames = stream.getnframes()
            if (
                stream.getnchannels() != 1
                or stream.getsampwidth() != 2
                or stream.getframerate() != _RATE
                or stream.getcomptype() != "NONE"
                or not 1 <= frames <= _RATE * _MAX_SECONDS
            ):
                raise ValueError
            # A partial final sample is omitted by getnframes().
            pcm = stream.readframes(frames + 1)
            if len(pcm) == frames * 2:
                return pcm
    raise VoiceError("Se necesita un WAV local PCM16 mono de 16 kHz de hasta 30 segundos.")


def _check(model: Path, audio: Path | None, seconds: int, language: str) -> Path:
    if type(seconds) is not int or not (
        (audio is None and 1 <= seconds <= _MAX_SECONDS)
        or (isinstance(audio, Path) and seconds == 0)
    ):
        raise VoiceError("Selecciona un WAV o una toma de micrófono de 1 a 30 segundos.")
    if not isinstance(language, str) or not re.fullmatch("[a-z]{2,3}", language):
        raise VoiceError("Se necesita un código de idioma de Whisper, por ejemplo es.")
    with suppress(OSError, ValueError, RuntimeError):
        if isinstance(model, Path) and model.is_file():
            path = model.resolve(strict=True)
            with path.open("rb") as src:
                if src.read(4) == b"lmgg" and path.stat().st_size >= _MIN_GGML_BYTES:
                    return path
    raise VoiceError("Se necesita un fichero GGML de Whisper local y legible.")


def validate_voice(*, model: Path, audio: Path | None, seconds: int, language: str = "es") -> None:
    """Preflight local inputs without opening the microphone or loading model weights."""
    _check(model, audio, seconds, language)
    if audio is not None:
        _wav(audio)


def _microphone(seconds: int) -> bytes:
    device = import_module("sounddevice")
    frames = _RATE * seconds
    with (
        suppress(device.PortAudioError, OSError, ValueError),
        device.RawInputStream(samplerate=_RATE, channels=1, dtype="int16") as stream,
    ):
        data, overflow = stream.read(frames)
        if not overflow and len(data) == 2 * frames:
            return bytes(data)
    raise VoiceError("Micrófono no disponible, toma incompleta o permiso denegado.")


def _decode(native: ModuleType, ctx: object, pcm: bytes, language: str, numpy: ModuleType) -> str:
    samples = numpy.frombuffer(pcm, dtype="<i2").astype(numpy.float32)
    samples /= 32768.0
    if not numpy.any(samples):
        raise VoiceError("La toma está en silencio. Comprueba el micrófono y sus permisos.")
    params = native.whisper_full_default_params(native.WHISPER_SAMPLING_GREEDY)
    params.language = language
    params.translate = False
    params.no_context = True
    params.print_special = False
    params.print_progress = False
    params.print_realtime = False
    params.print_timestamps = False
    if native.whisper_full(ctx, params, samples, samples.size) != 0:
        raise VoiceError("Whisper no pudo transcribir la toma.")
    parts: list[str] = []
    for index in range(native.whisper_full_n_segments(ctx)):
        text: bytes = native.whisper_full_get_segment_text(ctx, index)
        parts.append(text.decode("utf-8").strip())
    result = " ".join(parts).strip()
    if not result or len(result) > 512 or not result.isprintable():
        raise VoiceError("La transcripción está vacía o no es una orden breve.")
    return result


def _recognize(model: Path, pcm: bytes | None, seconds: int, language: str) -> str:
    # The high-level model resolver can download weights. Only use the native file API.
    native = import_module("_pywhispercpp")
    numpy = import_module("numpy")
    failed = False

    def mute(level: int, _message: str) -> None:
        nonlocal failed
        # The binding can return a Python wrapper even when native loading failed.
        if level == 4:
            failed = True

    with _NATIVE_LOCK:
        native.whisper_log_set(mute)
        try:
            if native.whisper_lang_id(language) < 0:
                raise VoiceError("Idioma no disponible en Whisper.")
            ctx = native.whisper_init_from_file_with_params(
                str(model), native.whisper_context_default_params()
            )
            if ctx is None or failed:
                raise VoiceError("Whisper no pudo cargar los pesos locales.")
            try:
                if language != "en" and not native.whisper_is_multilingual(ctx):
                    raise VoiceError("Ese idioma necesita pesos multilingües.")
                if pcm is None:
                    pcm = _microphone(seconds)
                result = _decode(native, ctx, pcm, language, numpy)
                if failed:
                    raise VoiceError("Falló la transcripción local.")
                return result
            finally:
                native.whisper_free(ctx)
        finally:
            native.whisper_log_set(None)


def transcribe(*, model: Path, audio: Path | None, seconds: int, language: str = "es") -> str:
    path = _check(model, audio, seconds, language)
    pcm = _wav(audio) if audio is not None else None
    try:
        return _recognize(path, pcm, seconds, language)
    except VoiceError:
        raise
    except (ImportError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
        pass
    raise VoiceError("Revisa el extra voice, los pesos locales y el dispositivo de entrada.")
