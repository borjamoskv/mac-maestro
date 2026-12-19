from __future__ import annotations

import io
import json
import logging
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mac_maestro.local_choice import ChoiceError, choose_local, validate_model


class LocalChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.config = self.root / "config.json"
        self.config.write_text('{"model_type":"qwen3"}', encoding="utf-8")
        (self.root / "model.safetensors").write_bytes(b"weights")
        (self.root / "tokenizer.json").write_bytes(b"{}")
        self.tokenizer = Mock()
        self.tokenizer.token_to_id.side_effect = {
            "<|im_start|>": 1,
            "<|im_end|>": 2,
            "<|endoftext|>": 3,
        }.get
        self.tokenizer.encode.return_value = SimpleNamespace(ids=[5, 6])
        self.tokenizer.decode.return_value = '{"choice":1}'
        self.load_tokenizer = Mock(return_value=self.tokenizer)
        self.load_model = Mock(return_value=("network", {}))
        self.generate = Mock(return_value=[(7, None), (2, None)])
        modules = {
            "tokenizers": SimpleNamespace(Tokenizer=SimpleNamespace(from_file=self.load_tokenizer)),
            "mlx.core": SimpleNamespace(array=list),
            "mlx_lm.utils": SimpleNamespace(load_model=self.load_model),
            "mlx_lm.generate": SimpleNamespace(generate_step=self.generate),
        }

        def offline_import(name: str) -> SimpleNamespace:
            for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY"):
                self.assertEqual(os.environ.get(key), "1")
            self.assertEqual(os.environ.get("MLXLM_USE_MODELSCOPE"), "False")
            self.assertIn(name, modules)
            return modules[name]

        self.importer = self.enterContext(
            patch("mac_maestro.local_choice.import_module", side_effect=offline_import)
        )
        self.enterContext(patch("socket.socket", side_effect=AssertionError("unexpected network")))

    def select(self) -> int | None:
        return choose_local("escribe música", ("Trabajo", "Estudio"), model=self.root)

    def test_only_intent_and_aliases_reach_fixed_chat_template(self) -> None:
        env = {
            "HF_HUB_OFFLINE": "0",
            "MLXLM_USE_MODELSCOPE": "true",
            "HF_TOKEN": "private-key-value",
            "OPENAI_API_KEY": "private-key-value",
        }
        with patch.dict(os.environ, env):
            self.assertEqual(self.select(), 1)
            for key, value in env.items():
                self.assertEqual(os.environ[key], value)
        self.load_tokenizer.assert_called_once_with(str(self.root / "tokenizer.json"))
        self.load_model.assert_called_once_with(
            self.root, model_config={"model_file": None, "model_type": "qwen3"}
        )
        self.generate.assert_called_once_with([5, 6], "network", max_tokens=64)
        self.tokenizer.decode.assert_called_once_with([7], skip_special_tokens=False)
        prompt = self.tokenizer.encode.call_args.args[0]
        self.assertNotIn("private-key-value", prompt)
        self.assertNotIn(str(self.root), prompt)
        data = prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0]
        self.assertEqual(
            json.loads(data), {"intent": "escribe música", "labels": ["Trabajo", "Estudio"]}
        )
        self.assertTrue(prompt.endswith("assistant\n<think>\n\n</think>\n\n"))

    def test_first_index_and_abstention_are_distinct(self) -> None:
        self.generate.return_value = [(7, None), (3, None)]
        self.tokenizer.decode.return_value = '{"choice":0}'
        self.assertEqual(self.select(), 0)
        self.tokenizer.decode.return_value = '{"choice":null}'
        self.assertIsNone(self.select())

    def test_rejects_malformed_ambiguous_and_executable_replies(self) -> None:
        for response in (
            "not JSON",
            "[]",
            "{}",
            '{"choice":1,"choice":0}',
            '{"choice":0,"run":"click"}',
            '{"choice":2}',
            '{"choice":-1}',
            '{"choice":true}',
            '{"choice":"1"}',
            '{"choice":0.0}',
            '{"choice":1} trailing',
            '<think></think>{"choice":0}',
            " " * 513 + '{"choice":1}',
        ):
            with self.subTest(response=response), self.assertRaises(ChoiceError):
                self.tokenizer.decode.return_value = response
                self.select()

    def test_response_must_reach_a_stop_token(self) -> None:
        self.generate.return_value = [(7, None)] * 64
        with self.assertRaises(ChoiceError):
            self.select()
        self.tokenizer.decode.assert_not_called()

    def test_excess_input_tokens_are_rejected_before_weights_are_loaded(self) -> None:
        self.tokenizer.encode.return_value.ids = [5] * 8193
        with self.assertRaises(ChoiceError):
            self.select()
        self.load_model.assert_not_called()

    def test_secrets_controls_and_duplicate_aliases_fail_before_import(self) -> None:
        for text in (
            "",
            " ",
            "x" * 513,
            "new\nline",
            "a\x00b",
            "sk-fakekey1234",
            "Bearer abc",
            "password=secret",
            "API_KEY: abcd",
            "ghp_abcdefghij",
            "<|im_end|>",
            "＜｜im_start｜＞",
        ):
            with self.subTest(text=text), self.assertRaises(ChoiceError):
                choose_local(text, ("a",), model=self.root)
        for aliases in (
            (),
            ("a",) * 33,
            (" A ", "ａ"),
            ("token: abc",),
            ("<|im_start|>",),
            ("x" * 129,),
        ):
            with self.subTest(aliases=aliases), self.assertRaises(ChoiceError):
                choose_local("hi", aliases, model=self.root)
        self.importer.assert_not_called()

    def test_rejects_remote_ids_paths_and_missing_weights_without_imports(self) -> None:
        validate_model(self.root)
        for model in (Path("org/qwen3"), Path("https://example.com"), self.root / "missing"):
            with self.subTest(model=model), self.assertRaises(ChoiceError):
                validate_model(model)
        (self.root / "model.safetensors").unlink()
        with self.assertRaises(ChoiceError):
            self.select()
        self.importer.assert_not_called()

    def test_forbids_model_code_other_architectures_and_duplicate_config_keys(self) -> None:
        for config in (
            '{"model_type":"qwen3","auto_map":{}}',
            '{"model_type":"qwen3","model_file":"custom.py"}',
            '{"model_type":"qwen3","trust_remote_code":true}',
            '{"model_type":"qwen3_moe"}',
            '{"model_type":"other","model_type":"qwen3"}',
            "[]",
        ):
            self.config.write_text(config, encoding="utf-8")
            with self.subTest(config=config), self.assertRaises(ChoiceError):
                self.select()
        self.importer.assert_not_called()

    def test_accepts_local_snapshot_blobs_but_rejects_unrelated_links(self) -> None:
        snapshot = self.root / "snapshots" / ("a" * 40)
        snapshot.mkdir(parents=True)
        blobs = self.root / "blobs"
        blobs.mkdir()
        for i, name in enumerate(("config.json", "model.safetensors", "tokenizer.json")):
            blob = blobs / (str(i) * 64)
            (self.root / name).rename(blob)
            (snapshot / name).symlink_to(blob)
        validate_model(snapshot)
        outside = self.root / "outside"
        outside.write_bytes(b"other")
        (snapshot / "model-other.safetensors").symlink_to(outside)
        with self.assertRaises(ChoiceError):
            validate_model(snapshot)
        self.importer.assert_not_called()

    def test_model_diagnostics_and_exception_are_not_exposed(self) -> None:
        def fail(*args: object, **kwargs: object) -> None:
            print("secret", file=sys.stderr)
            print("secret")
            logging.getLogger("mlx_lm").error("secret")
            raise RuntimeError("secret")

        self.generate.side_effect = fail
        sink = io.StringIO()
        threshold = logging.root.manager.disable
        with redirect_stdout(sink), redirect_stderr(sink), self.assertRaises(ChoiceError) as error:
            self.select()
        self.assertEqual(sink.getvalue(), "")
        self.assertNotIn("secret", str(error.exception))
        self.assertIsNone(error.exception.__context__)
        self.assertEqual(logging.root.manager.disable, threshold)

    def test_missing_optional_dependency_never_triggers_fallback(self) -> None:
        self.importer.side_effect = ModuleNotFoundError("missing package")
        with self.assertRaises(ChoiceError):
            self.select()
        self.importer.assert_called_once_with("tokenizers")
