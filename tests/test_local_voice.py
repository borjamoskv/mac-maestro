from __future__ import annotations

import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from mac_maestro.local_voice import VoiceError, transcribe, validate_voice


class VoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.model = Path(tmp.name) / "local.bin"
        with self.model.open("wb") as file:
            file.write(b"lmgg")
            file.truncate(1_048_576)
        self.audio = Path(tmp.name) / "input.wav"
        self.pcm = b"\x00\x40" * 16_000
        self._write()
        self.binding = MagicMock()
        self.binding.whisper_lang_id.return_value = 3
        self.binding.whisper_full.return_value = 0
        self.binding.whisper_full_n_segments.return_value = 2
        self.binding.whisper_full_get_segment_text.side_effect = [b" Sumar", b" dos "]
        self.device = MagicMock()
        self.device.PortAudioError = OSError
        self.mic = self.device.RawInputStream.return_value.__enter__.return_value
        self.mic.read.return_value = self.pcm, False
        self.numpy = MagicMock()
        self.samples = self.numpy.frombuffer.return_value.astype.return_value
        self.samples.__itruediv__.return_value = self.samples
        self.samples.size = 16_000
        modules = {
            "_pywhispercpp": self.binding,
            "numpy": self.numpy,
            "sounddevice": self.device,
        }
        loader = patch("mac_maestro.local_voice.import_module", side_effect=modules.__getitem__)
        self.load = loader.start()
        self.addCleanup(loader.stop)

    def _write(self, rate: int = 16_000, channels: int = 1, width: int = 2) -> None:
        with wave.open(str(self.audio), "wb") as out:
            out.setparams((channels, width, rate, 0, "NONE", "NONE"))
            out.writeframes(self.pcm)

    def _file(self) -> str:
        return transcribe(model=self.model, audio=self.audio, seconds=0)

    def _listen(self) -> str:
        return transcribe(model=self.model, audio=None, seconds=1, language="eu")

    def test_preflight_never_loads_weights_or_opens_a_microphone(self) -> None:
        validate_voice(model=self.model, audio=None, seconds=1)
        validate_voice(model=self.model, audio=self.audio, seconds=0)
        self.load.assert_not_called()

    def test_local_file_uses_native_path_memory_samples_and_spanish_without_microphone(
        self,
    ) -> None:
        before = set(self.model.parent.iterdir())
        with (
            patch("socket.socket", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
            patch("builtins.print", side_effect=AssertionError),
        ):
            self.assertEqual(self._file(), "Sumar dos")
        self.assertEqual(set(self.model.parent.iterdir()), before)
        self.assertEqual([x.args[0] for x in self.load.call_args_list], ["_pywhispercpp", "numpy"])
        init = self.binding.whisper_init_from_file_with_params
        self.assertEqual(init.call_args.args[0], str(self.model.resolve()))
        self.numpy.frombuffer.assert_called_once_with(self.pcm, dtype="<i2")
        self.samples.__itruediv__.assert_called_once_with(32768.0)
        ctx, params, samples, size = self.binding.whisper_full.call_args.args
        self.assertIs(ctx, init.return_value)
        self.assertIs(samples, self.samples)
        self.assertEqual(size, 16_000)
        self.assertEqual(params.language, "es")
        self.assertFalse(params.translate or params.print_realtime or params.print_progress)
        self.assertTrue(params.no_context)
        self.binding.whisper_free.assert_called_once_with(ctx)
        self.binding.whisper_log_set.assert_called_with(None)
        self.device.RawInputStream.assert_not_called()

    def test_explicit_capture_reads_exactly_one_second_then_closes(self) -> None:
        self.assertEqual(self._listen(), "Sumar dos")
        self.device.RawInputStream.assert_called_once_with(
            samplerate=16_000, channels=1, dtype="int16"
        )
        self.mic.read.assert_called_once_with(16_000)
        self.device.RawInputStream.return_value.__exit__.assert_called_once()
        self.assertEqual(self.binding.whisper_full.call_args.args[1].language, "eu")

    def test_invalid_or_absent_weights_never_request_a_model_by_name(self) -> None:
        for path in (self.model.parent / "tiny", self.audio, self.model.parent):
            with self.subTest(path=path), self.assertRaises(VoiceError):
                transcribe(model=path, audio=None, seconds=1)
        self.load.assert_not_called()

    def test_bad_wav_format_size_and_truncation_fail_before_loading_model(self) -> None:
        for rate, channels, width in [(8000, 1, 2), (16000, 2, 2), (16000, 1, 1)]:
            self._write(rate, channels, width)
            with self.assertRaises(VoiceError):
                self._file()
        for pcm in (b"", self.pcm + b"\x01", self.pcm * 31, self.pcm * 80):
            self.pcm = pcm
            self._write()
            with self.assertRaises(VoiceError):
                self._file()
        self.pcm = b"\x01\x02" * 8000
        self._write()
        self.audio.write_bytes(self.audio.read_bytes()[:-2])
        with self.assertRaises(VoiceError):
            self._file()
        self.load.assert_not_called()

    def test_capture_is_opt_in_bounded_and_exclusive_with_wav(self) -> None:
        for seconds in (0, -1, 31, True):
            with self.subTest(seconds=seconds), self.assertRaises(VoiceError):
                transcribe(model=self.model, audio=None, seconds=seconds)
        with self.assertRaises(VoiceError):
            transcribe(model=self.model, audio=self.audio, seconds=1)
        with self.assertRaises(VoiceError):
            transcribe(model=self.model, audio=None, seconds=2, language="es-ES")
        self.load.assert_not_called()

    def test_missing_extra_fails_without_exposing_a_path_or_loading_audio_driver(self) -> None:
        self.load.side_effect = ImportError("private-sentinel")
        with self.assertRaises(VoiceError) as error:
            self._listen()
        self.assertNotIn("private-sentinel", str(error.exception))
        self.assertIsNone(error.exception.__context__)
        self.device.RawInputStream.assert_not_called()

    def test_native_loader_reports_failure_even_with_nonempty_python_wrapper(self) -> None:
        def fail(*_: object) -> object:
            self.binding.whisper_log_set.call_args.args[0](4, "private-sentinel")
            return object()

        self.binding.whisper_init_from_file_with_params.side_effect = fail
        with self.assertRaises(VoiceError) as error:
            self._listen()
        self.assertNotIn("private-sentinel", str(error.exception))
        self.binding.whisper_log_set.assert_called_with(None)
        self.binding.whisper_is_multilingual.assert_not_called()
        self.device.RawInputStream.assert_not_called()

    def test_unavailable_language_and_english_only_model_never_open_microphone(self) -> None:
        self.binding.whisper_lang_id.return_value = -1
        with self.assertRaises(VoiceError):
            self._listen()
        self.binding.whisper_lang_id.return_value = 3
        self.binding.whisper_is_multilingual.return_value = 0
        with self.assertRaises(VoiceError):
            self._listen()
        self.device.RawInputStream.assert_not_called()

    def test_denied_microphone_is_terminal_without_private_error_details(self) -> None:
        self.device.RawInputStream.side_effect = PermissionError("private-sentinel")
        with self.assertRaises(VoiceError) as error:
            self._listen()
        self.assertNotIn("private-sentinel", str(error.exception))
        self.assertIsNone(error.exception.__context__)
        self.binding.whisper_full.assert_not_called()
        self.binding.whisper_free.assert_called_once()

    def test_short_reads_overflow_and_digital_silence_never_reach_inference(self) -> None:
        for data in ((self.pcm[:500], False), (self.pcm, True)):
            self.mic.read.return_value = data
            with self.assertRaises(VoiceError):
                self._listen()
        self.numpy.any.return_value = False
        with self.assertRaises(VoiceError):
            self._file()
        self.binding.whisper_full.assert_not_called()

    def test_failed_decoding_or_unusable_output_never_yields_an_intent(self) -> None:
        self.binding.whisper_full.return_value = -1
        with self.assertRaises(VoiceError):
            self._file()
        self.binding.whisper_full.return_value = 0
        self.binding.whisper_full_n_segments.return_value = 1
        for data in (b"", b"bad\0text", b"a" * 513, b"\xff"):
            self.binding.whisper_full_get_segment_text.side_effect = [data]
            with self.assertRaises(VoiceError):
                self._file()
        self.assertEqual(self.binding.whisper_free.call_count, 5)
