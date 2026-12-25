# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import base64
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from studio import mv_audio
from studio.components import ComponentNotInstalled, get_spec
from studio.config import Settings

_path = Path(__file__).resolve().parent.parent / "scripts" / "setup.py"
_spec = importlib.util.spec_from_file_location("studio_setup_script", _path)
S = importlib.util.module_from_spec(_spec)
sys.modules["studio_setup_script"] = S
_spec.loader.exec_module(S)


def touch(p: Path, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class DecideSourceTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.cfg = Settings({"components_dir": "components", "components": {
            "h3": {"repo": "minimax-h3"}, "aivis": {"repo": "AivisSpeech-Engine"}}}, self.root)

    def tearDown(self):
        self._t.cleanup()

    def test_configured_dir_existing_is_used_and_skipped(self):
        ext = self.root / "elsewhere"
        ext.mkdir()
        cfg = Settings({"components": {"h3": {"dir": str(ext)}}}, self.root)
        s = S.decide_source("h3", cfg, self.home)
        self.assertEqual(s.action, "existing")
        self.assertIn("既存を使います", s.message)
        self.assertIn(str(ext), s.message)
        self.assertFalse(s.run_setup)

    def test_configured_dir_missing_is_not_cloned(self):
        cfg = Settings({"components": {"h3": {"dir": str(self.root / "nope")}}}, self.root)
        s = S.decide_source("h3", cfg, self.home, clone_anyway=True)
        self.assertEqual(s.action, "missing-dir")
        self.assertFalse(s.run_setup)

    def test_already_cloned_in_components_dir(self):
        (self.root / "components" / "minimax-h3" / ".git").mkdir(parents=True)
        s = S.decide_source("h3", self.cfg, self.home)
        self.assertEqual(s.action, "present")
        self.assertTrue(s.run_setup)

    def test_clone_when_nothing_exists(self):
        s = S.decide_source("h3", self.cfg, self.home)
        self.assertEqual(s.action, "clone")
        self.assertEqual(s.path, self.root / "components" / "minimax-h3")
        self.assertIn("Diffusers_minimax-h3.git", s.message)
        self.assertTrue(s.run_setup)

    def installed(self, *parts):
        """既に入れてあるエンジンらしいフォルダ(git の取り込み + Python 環境)を作る。"""
        d = self.home.joinpath(*parts)
        (d / ".git").mkdir(parents=True)
        (d / "venv").mkdir()
        return d

    def test_home_dir_is_reported_not_cloned(self):
        self.installed("minimax-h3")
        s = S.decide_source("h3", self.cfg, self.home)
        self.assertEqual(s.action, "home")
        self.assertIn(f"{self.home / 'minimax-h3'} が見つかりました", s.message)
        self.assertIn("studio.local.toml に dir を書いてください", s.message)
        self.assertIn("[components.h3]", s.message)
        self.assertIn(f"dir = '{self.home / 'minimax-h3'}'", s.message)
        self.assertFalse(s.run_setup)

    def test_clone_anyway_overrides_home_detection(self):
        (self.home / "minimax-h3").mkdir()
        s = S.decide_source("h3", self.cfg, self.home, clone_anyway=True)
        self.assertEqual(s.action, "clone")

    def test_home_dir_uses_configured_repo_name(self):
        self.installed("my-h3")
        cfg = Settings({"components": {"h3": {"repo": "my-h3"}}}, self.root)
        self.assertEqual(S.decide_source("h3", cfg, self.home).action, "home")

    def test_finds_installs_under_ai_folders_and_by_alias_and_ignores_empty_folders(self):
        (self.home / "minimax-h3").mkdir()                                   # 空のフォルダ(環境が無い)は既存と見なさない
        found = self.installed("AI", "Diffusers_minimax-h3")                 # ホームの AI の下、リポジトリの別名
        s = S.decide_source("h3", self.cfg, self.home)
        self.assertEqual((s.action, s.path), ("home", found))

    def test_windows_candidates_include_drive_roots(self):
        c = [str(x) for x in S.existing_candidates("ace", "ACE-Step-1.5-fast", Path("C:/Users/u"), "win32")]
        self.assertTrue(any(x.replace("\\", "/").startswith("C:/AI") and x.endswith("ACE-Step-1.5-fast") for x in c), c)
        self.assertTrue(any(x.startswith("D:") for x in c))

    def test_write_local_dir_adds_or_replaces_only_dir(self):
        t = self.root / "studio.local.toml"
        S.write_local_dir(t, "h3", Path("/x/minimax-h3"))
        t.write_text(t.read_text() + "[components.ace]\nenabled = false\n", encoding="utf-8")
        S.write_local_dir(t, "h3", Path("/y/minimax-h3"))
        S.write_local_dir(t, "ace", Path("/z/ACE"))
        import tomllib
        cfg = tomllib.loads(t.read_text(encoding="utf-8"))
        self.assertEqual(cfg["components"]["h3"], {"dir": "/y/minimax-h3"})
        self.assertEqual(cfg["components"]["ace"], {"dir": "/z/ACE", "enabled": False})

    def test_ask_yes_is_false_without_a_terminal(self):
        with mock.patch.object(sys, "stdin", None):
            self.assertFalse(S.ask_yes("?"))

    def test_aivis_download_present_and_blocked(self):
        with mock.patch.object(sys, "platform", "linux"):
            s = S.decide_source("aivis", self.cfg, self.home)
            self.assertEqual(s.action, "download")
            self.assertIn("Linux-x64-1.2.0.7z.001", s.message)
            d = self.root / "components" / "AivisSpeech-Engine"
            touch(d / "stuff.txt")
            self.assertEqual(S.decide_source("aivis", self.cfg, self.home).action, "blocked")
            touch(d / "run")
            s = S.decide_source("aivis", self.cfg, self.home)
            self.assertEqual(s.action, "present")

    def test_toml_example_uses_literal_string_for_windows_paths(self):
        ex = S.toml_dir_example("ace", Path("C:/x/ACE"))
        self.assertTrue(ex.startswith("[components.ace]\ndir = '"))


class CommandsTest(unittest.TestCase):
    def test_h3_linux_and_windows(self):
        with mock.patch.object(sys, "platform", "linux"):
            st = S.component_steps("h3")
            self.assertEqual([s.argv for s in st], [["bash", "scripts/install.sh"], ["venv/bin/python", "scripts/prepare_lowvram.py", "--ref"]])
        with mock.patch.object(sys, "platform", "win32"):
            st = S.component_steps("h3")
            self.assertEqual(st[0].argv, ["cmd", "/c", "scripts\\install.bat"])
            self.assertEqual(st[1].argv, ["venv\\Scripts\\python.exe", "scripts\\prepare_lowvram.py", "--ref"])
            self.assertEqual(S.component_steps("h3", plat="win32", h3_ref=False)[1].argv[-1], "scripts\\prepare_lowvram.py")
            self.assertEqual(st[1].env.get("HF_HUB_DISABLE_SYMLINKS"), "1")

    def test_no_models_drops_model_steps(self):
        for plat in ("linux", "win32"):
            with mock.patch.object(sys, "platform", plat):
                self.assertEqual(len(S.component_steps("h3", models=False)), 1)
                self.assertEqual(len(S.component_steps("h3image", models=False)), 2)
                self.assertIn("--no-models", S.component_steps("ace", models=False)[0].argv)

    def test_h3image_linux(self):
        with mock.patch.object(sys, "platform", "linux"):
            st = S.component_steps("h3image")
            self.assertEqual(st[0].argv, ["uv", "venv", "--python", "3.12", ".venv"])
            self.assertEqual(st[1].argv, ["uv", "pip", "install", "--python", ".venv/bin/python", "-r", "requirements.txt",
                                          "--index-strategy", "unsafe-best-match"])
            self.assertEqual(st[2].argv, [".venv/bin/python", "scripts/prepare_models.py", "--build-cache", "6"])
            self.assertEqual(len(S.component_steps("h3image", have_venv=True)), 2)

    def test_h3image_windows_uses_windows_requirements(self):
        with mock.patch.object(sys, "platform", "win32"):
            st = S.component_steps("h3image")
            self.assertEqual(st[1].argv[-5:], [".venv\\Scripts\\python.exe", "-r", "requirements-windows.txt", "--index-strategy", "unsafe-best-match"])
            self.assertEqual(st[2].argv, [".venv\\Scripts\\python.exe", "scripts\\prepare_models.py", "--build-cache", "6"])

    def test_ace(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(S.component_steps("ace")[0].argv, ["bash", "setup.sh", "--12gb", "--no-client"])
            self.assertEqual(S.component_steps("ace", ace_xl=True)[0].argv, ["bash", "setup.sh", "--no-client"])
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(S.component_steps("ace")[0].argv, ["cmd", "/c", "setup.bat", "--12gb"])

    def test_aivis_has_no_steps(self):
        self.assertEqual(S.component_steps("aivis"), [])

    def test_format_command_and_resolve(self):
        self.assertEqual(S.format_command(["bash", "my dir/x.sh"], "linux"), "bash 'my dir/x.sh'")
        self.assertEqual(S.format_command(["cmd", "/c", "a b.bat"], "win32"), 'cmd /c "a b.bat"')
        self.assertEqual(S.resolve_argv(["venv/bin/python", "x.py"], Path("/r")), [str(Path("/r") / "venv/bin/python"), "x.py"])
        self.assertEqual(S.resolve_argv(["uv", "venv"], Path("/r")), ["uv", "venv"])

    def test_python312_env(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout="/u/py312\n"))
        self.assertEqual(S.python312_env("linux", which=lambda n: "/x" if n == "python3.12" else None, run=run), {})
        self.assertEqual(S.python312_env("linux", which=lambda n: "/x" if n == "uv" else None, run=run), {"PYTHON": "/u/py312"})
        self.assertEqual(S.python312_env("win32", which=lambda n: None, run=run), {})


class PrerequisiteTest(unittest.TestCase):
    def test_missing_tools_hints(self):
        got = dict(S.missing_tools(lambda t: None, "win32"))
        self.assertEqual(got["git"], "winget install --id Git.Git -e --source winget")
        self.assertEqual(got["ffmpeg"], "winget install --id Gyan.FFmpeg -e --source winget")
        self.assertEqual(S.missing_tools(lambda t: "/bin/" + t, "linux"), [])
        self.assertIn("apt", dict(S.missing_tools(lambda t: None, "linux"))["git"])

    def test_parse_gpu_query(self):
        self.assertEqual(S.parse_gpu_query("NVIDIA GeForce RTX 3060, 12288\n"), ("NVIDIA GeForce RTX 3060", 12288))
        self.assertEqual(S.parse_gpu_query("NVIDIA RTX A, B, 6144"), ("NVIDIA RTX A, B", 6144))
        self.assertIsNone(S.parse_gpu_query(""))

    def test_resource_warnings(self):
        self.assertEqual(S.resource_warnings(31.5, 12288), [])
        self.assertEqual(S.resource_warnings(31.0, 6144), [])        # 6GB のカードは警告しない
        w = S.resource_warnings(16.0, 4096)
        self.assertEqual(len(w), 2)
        self.assertIn("CPU メモリ 32GB 未満では動画の準備(量子化)と音楽の同梱 LLM が厳しくなります", w[0])
        self.assertIn("VRAM", w[1])
        self.assertIsNone(S.disk_warning(500, True))
        self.assertIn("165GB", S.disk_warning(50, True))
        self.assertIn("130GB", S.disk_warning(50, True, ref=False))
        self.assertIsNone(S.disk_warning(150, True, ref=False))
        self.assertIsNone(S.disk_warning(50, False))


class AivisLayoutTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)

    def tearDown(self):
        self._t.cleanup()

    def test_url(self):
        self.assertTrue(S.aivis_url("win32").endswith("/1.2.0/AivisSpeech-Engine-Windows-x64-1.2.0.7z.001"))
        self.assertTrue(S.aivis_url("linux").endswith("/1.2.0/AivisSpeech-Engine-Linux-x64-1.2.0.7z.001"))

    def test_flat_layout_kept(self):
        touch(self.root / "run")
        touch(self.root / "engine_internal" / "x")
        self.assertEqual(S.normalize_aivis_layout(self.root, "linux"), self.root / "run")

    def test_platform_subdir_kept(self):
        touch(self.root / "Linux-x64" / "run")
        self.assertEqual(S.normalize_aivis_layout(self.root, "linux"), self.root / "Linux-x64" / "run")

    def test_single_wrapper_dir_is_flattened(self):
        touch(self.root / "AivisSpeech-Engine-1.2.0" / "run")
        touch(self.root / "AivisSpeech-Engine-1.2.0" / "engine_internal" / "lib.so")
        exe = S.normalize_aivis_layout(self.root, "linux")
        self.assertEqual(exe, self.root / "run")
        self.assertTrue((self.root / "engine_internal" / "lib.so").is_file())
        self.assertFalse((self.root / "AivisSpeech-Engine-1.2.0").exists())

    def test_wrapper_around_platform_dir(self):
        touch(self.root / "top" / "Windows-x64" / "run.exe")
        exe = S.normalize_aivis_layout(self.root, "win32")
        self.assertEqual(exe, self.root / "Windows-x64" / "run.exe")

    def test_same_name_wrapper_does_not_collide(self):
        touch(self.root / "Linux-x64" / "Linux-x64" / "run")
        self.assertEqual(S.normalize_aivis_layout(self.root, "linux"), self.root / "Linux-x64" / "run")

    def test_deep_with_siblings_found_by_search(self):
        touch(self.root / "readme.txt")
        touch(self.root / "a" / "b" / "run")
        touch(self.root / "a" / "b" / "data" / "d")
        exe = S.normalize_aivis_layout(self.root, "linux")
        self.assertEqual(exe, self.root / "run")
        self.assertTrue((self.root / "data" / "d").is_file())

    def test_missing_exe_returns_none(self):
        touch(self.root / "x" / "y.txt")
        self.assertIsNone(S.normalize_aivis_layout(self.root, "linux"))

    def test_linux_exe_gets_exec_bit(self):
        touch(self.root / "w" / "run")
        exe = S.normalize_aivis_layout(self.root, "linux")
        self.assertTrue(exe.stat().st_mode & 0o100)

    def test_components_spec_finds_the_result(self):
        """展開後の置き場所を、管理役のエンジンカタログが実際に見つけられること。"""
        d = self.root / "AivisSpeech-Engine"
        touch(d / "AivisSpeech-Engine-Linux-x64-1.2.0" / "run")
        cfg = Settings({"components": {"aivis": {"dir": str(d)}}}, self.root)
        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaises(ComponentNotInstalled):
                get_spec("aivis", cfg).build_command(d)
            S.normalize_aivis_layout(d)
            self.assertEqual(get_spec("aivis", cfg).build_command(d)[0], str(d / "run"))

    def test_install_aivis_with_fake_fetch_and_extract(self):
        target = self.root / "components" / "AivisSpeech-Engine"
        fetched = []

        def fetch(url, dest):
            fetched.append(url)
            touch(dest, "archive")

        def extract(archive, dest):
            touch(dest / "AivisSpeech-Engine" / "run")
            touch(dest / "AivisSpeech-Engine" / "engine_internal" / "x")

        with mock.patch("platform.machine", return_value="x86_64"):
            exe = S.install_aivis(target, "linux", fetch=fetch, extract=extract)
        self.assertEqual(exe, target / "run")
        self.assertTrue(fetched[0].endswith("Linux-x64-1.2.0.7z.001"))
        self.assertFalse((self.root / "components" / "_download").exists())
        self.assertFalse((self.root / "components" / "AivisSpeech-Engine.tmp").exists())

    def test_extract_7z_single_volume_named_001(self):
        import py7zr
        src = self.root / "src"
        touch(src / "top" / "run", "bin")
        arc = self.root / "a.7z.001"
        with py7zr.SevenZipFile(arc, "w") as z:
            z.writeall(src / "top", "top")
        out = self.root / "out"
        S.extract_7z(arc, out)
        self.assertTrue((out / "top" / "run").is_file())


class StatusTest(unittest.TestCase):
    def test_component_status(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(sys, "platform", "linux"):
            d = Path(t)
            self.assertEqual(S.component_status("h3", d), (False, False))
            touch(d / "venv" / "bin" / "python")
            touch(d / "models" / "prequant" / "transformer_int8" / "a")
            self.assertEqual(S.component_status("h3", d), (True, True))
            touch(d / ".venv" / "bin" / "python")
            self.assertEqual(S.component_status("h3image", d), (True, False))
            touch(d / "models" / "te" / "model.safetensors")
            self.assertEqual(S.component_status("h3image", d), (True, False))        # config.json が無い = 作りかけ(エンジンも読まない)
            touch(d / "models" / "te" / "config.json")
            self.assertEqual(S.component_status("h3image", d), (True, True))
            shared = d / "shared_te"
            touch(shared / "config.json")
            self.assertEqual(S.component_status("h3image", d / "other", env={"H3IMG_TE_DIR": str(shared)}), (False, True))   # 設定の場所を見る
            self.assertEqual(S.component_status("ace", d), (False, False))
            touch(d / "run_api_server_fast.sh")
            touch(d / "checkpoints" / "acestep-v15-turbo" / "c")
            self.assertEqual(S.component_status("ace", d), (True, True))
            self.assertEqual(S.component_status("aivis", d), (False, None))
            touch(d / "run")
            self.assertEqual(S.component_status("aivis", d), (True, None))


class ArgsTest(unittest.TestCase):
    def test_defaults_and_flags(self):
        a = S.parse_args([])
        self.assertFalse(a.no_models or a.llm or a.ace_xl or a.clone_anyway or a.mv or a.no_mv)
        a = S.parse_args(["--no-models", "--only", "h3,ace", "--components-dir", "D:/c", "--llm"])
        self.assertTrue(a.no_models and a.llm)
        self.assertFalse(a.no_mv)
        self.assertEqual((a.only, a.components_dir), ("h3,ace", "D:/c"))

    def test_mv_flags(self):
        self.assertTrue(S.parse_args(["--no-mv"]).no_mv)
        a = S.parse_args(["--mv", "--only", "mvtools"])          # --mv は以前の名残(受け付けるが、何も変えない)
        self.assertTrue(a.mv)
        self.assertEqual(a.only, "mvtools")


class ParseOnlyTest(unittest.TestCase):
    ENABLED = ["h3", "h3image", "ace", "aivis"]

    def test_empty_means_every_enabled_component_and_the_mv_tools(self):
        self.assertEqual(S.parse_only("", self.ENABLED), (self.ENABLED, True, []))
        self.assertEqual(S.parse_only("  ", self.ENABLED, no_mv=True), (self.ENABLED, False, []))

    def test_components_keep_the_setup_order(self):
        self.assertEqual(S.parse_only("ace, h3", self.ENABLED), (["h3", "ace"], False, []))

    def test_mvtools_is_not_a_component(self):
        self.assertEqual(S.parse_only("mvtools", self.ENABLED), ([], True, []))
        self.assertEqual(S.parse_only("h3,mvtools", self.ENABLED), (["h3"], True, []))
        self.assertEqual(S.parse_only("h3", self.ENABLED), (["h3"], False, []))        # --only では書いた分だけ
        self.assertEqual(S.parse_only("h3,ace", self.ENABLED, no_mv=True), (["h3", "ace"], False, []))

    def test_unknown_and_disabled_names_are_reported(self):
        self.assertEqual(S.parse_only("zzz,mvtools", self.ENABLED), ([], True, ["zzz"]))
        self.assertEqual(S.parse_only("ace", ["h3"]), ([], False, ["ace"]))


class MvToolsTest(unittest.TestCase):
    """setup(既定)/ --only mvtools: components/mvtools/.venv に CPU 版 torch と Demucs / librosa を入れる。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.cfg = Settings({}, self.root)
        self.venv = self.root / "components" / "mvtools" / ".venv"
        self.py = mv_audio.venv_python(self.venv)
        self.lines, self.labels = [], []
        for target, new in (("say", mock.Mock(side_effect=self.lines.append)),
                            ("ensure_uv_on_path", mock.Mock(return_value=True)),
                            ("run_step", mock.Mock(side_effect=self.run_step))):
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)
        self.fail_label = None

    def tearDown(self):
        self._t.cleanup()

    def run_step(self, step, comp_dir):
        self.labels.append(step.label)
        return step.label != self.fail_label

    def text(self) -> str:
        return "\n".join(self.lines)

    def test_steps(self):
        steps = S.mv_steps(self.venv, self.py)
        self.assertEqual([st.argv for st in steps], [
            ["uv", "venv", "--python", "3.12", str(self.venv)],
            ["uv", "pip", "install", "--python", str(self.py), "--index-url", "https://download.pytorch.org/whl/cpu",
             "torch==2.11.0", "torchaudio==2.11.0"],
            ["uv", "pip", "install", "--python", str(self.py), "demucs==4.0.1", "soundfile", "librosa==0.11.0"]])
        self.assertEqual([st.argv for st in S.mv_steps(self.venv, self.py, have_venv=True)], [st.argv for st in steps[1:]])
        self.assertEqual(S.mv_warmup_step(self.py).argv,
                         [str(self.py), "-c", "from demucs.pretrained import get_model; get_model('htdemucs')"])

    def test_notice_gives_the_download_size_per_platform(self):
        linux, win = S.mv_notice("linux"), S.mv_notice("win32")
        self.assertIn("約 410MB のダウンロード(torch の CPU 版 約 190MB", linux)
        self.assertIn("約 315MB のダウンロード(torch の CPU 版 約 115MB", win)
        for text in (linux, win):
            self.assertIn("Demucs の重み 約 80MB", text)
            self.assertIn("約 1.3GB", text)

    def test_torch_comes_from_the_cpu_index_only(self):
        steps = S.mv_steps(self.venv, self.py)
        self.assertIn(S.MV_TORCH_INDEX, steps[1].argv)
        self.assertNotIn("--index-url", steps[2].argv)           # あとの導入は PyPI。torch は入っているものを使う
        self.assertFalse(any(a.startswith("torch") for a in steps[2].argv))

    def test_mv_ready(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        self.assertFalse(S.mv_ready(self.py, run))                # python が無い
        run.assert_not_called()
        touch(self.py)
        self.assertTrue(S.mv_ready(self.py, run))
        self.assertEqual(run.call_args.args[0], [str(self.py), "-c", S.MV_IMPORTS])
        self.assertIn("librosa", S.MV_IMPORTS)
        self.assertIn("demucs", S.MV_IMPORTS)
        self.assertFalse(S.mv_ready(self.py, mock.Mock(return_value=mock.Mock(returncode=1))))
        self.assertFalse(S.mv_ready(self.py, mock.Mock(side_effect=OSError("x"))))
        self.assertFalse(S.mv_ready(self.py, mock.Mock(side_effect=subprocess.TimeoutExpired("x", 1))))

    def test_fresh_install_runs_every_step_then_fetches_the_weights(self):
        with mock.patch.object(S, "mv_ready", side_effect=[False, True]):
            self.assertTrue(S.setup_mv(self.cfg))
        self.assertEqual(self.labels, ["mvtools: 仮想環境の作成(uv venv)", "mvtools: torch / torchaudio(CPU 版)の導入",
                                       "mvtools: Demucs / soundfile / librosa の導入", "mvtools: Demucs の重み(htdemucs)の取得"])
        self.assertIn("ダウンロード", self.text())                 # ダウンロードの目安を出す
        self.assertIn(S.mv_notice(), self.text())
        self.assertTrue((self.root / "components" / "mvtools").is_dir())
        self.assertEqual(S.run_step.call_args_list[0].args[1], self.root / "components" / "mvtools")

    def test_nothing_is_installed_when_demucs_and_librosa_are_already_there(self):
        with mock.patch.object(S, "mv_ready", return_value=True):
            self.assertTrue(S.setup_mv(self.cfg))
        self.assertEqual(self.labels, ["mvtools: Demucs の重み(htdemucs)の取得"])      # 重みの取得だけ(取得済みなら数秒)
        self.assertIn("準備済みです", self.text())
        S.ensure_uv_on_path.assert_not_called()

    def test_no_models_skips_the_weights(self):
        with mock.patch.object(S, "mv_ready", return_value=True):
            self.assertTrue(S.setup_mv(self.cfg, models=False))
        self.assertEqual(self.labels, [])
        self.assertIn("--no-models", self.text())

    def test_existing_venv_is_reused(self):
        touch(self.py)
        with mock.patch.object(S, "mv_ready", side_effect=[False, True]):
            self.assertTrue(S.setup_mv(self.cfg, models=False))
        self.assertNotIn("mvtools: 仮想環境の作成(uv venv)", self.labels)
        self.assertEqual(len(self.labels), 2)

    def test_a_failing_step_stops_the_setup(self):
        self.fail_label = "mvtools: torch / torchaudio(CPU 版)の導入"
        with mock.patch.object(S, "mv_ready", return_value=False):
            self.assertFalse(S.setup_mv(self.cfg))
        self.assertEqual(self.labels, ["mvtools: 仮想環境の作成(uv venv)", self.fail_label])

    def test_installed_but_not_importable_is_an_error(self):
        with mock.patch.object(S, "mv_ready", return_value=False), mock.patch.object(S, "show_mv_import_error") as show:
            self.assertFalse(S.setup_mv(self.cfg))
        self.assertIn("読み込めません", self.text())
        show.assert_called_once_with(self.py)                     # 原因のトレースバックを見せる
        self.assertNotIn("mvtools: Demucs の重み(htdemucs)の取得", self.labels)

    def test_import_error_is_shown_by_running_the_same_import(self):
        with mock.patch.object(S.subprocess, "call", return_value=1) as call:
            S.show_mv_import_error(self.py)
        call.assert_called_once_with([str(self.py), "-c", S.MV_IMPORTS])
        S.show_mv_import_error(self.root / "no" / "python")        # 実行できなくても例外にしない
        self.assertIn("実行できませんでした", self.text())

    def test_uv_missing(self):
        S.ensure_uv_on_path.return_value = False
        with mock.patch.object(S, "mv_ready", return_value=False):
            self.assertFalse(S.setup_mv(self.cfg))
        self.assertEqual(self.labels, [])
        self.assertIn("uv が見つかりません", self.text())

    def test_configured_python_is_used_and_nothing_is_installed(self):
        mine = touch(self.root / "my" / "python")
        self.cfg.mv = {"tools_python": str(mine)}
        with mock.patch.object(S, "mv_ready", return_value=True):
            self.assertTrue(S.setup_mv(self.cfg))
        self.assertEqual(self.labels, [])
        self.assertIn("既存を使います", self.text())
        self.assertIn(str(mine), self.text())
        with mock.patch.object(S, "mv_ready", return_value=False), mock.patch.object(S, "show_mv_import_error"):
            self.assertFalse(S.setup_mv(self.cfg))                # 自分の Python に何かを入れることはしない
        self.assertEqual(self.labels, [])
        self.assertIn("Demucs / librosa などが入っていません", self.text())

    def test_configured_python_that_does_not_exist(self):
        self.cfg.mv = {"tools_python": str(self.root / "nope" / "python")}
        self.assertFalse(S.setup_mv(self.cfg))
        self.assertIn("[mv] tools_python", self.text())
        self.assertEqual(self.labels, [])

    def test_components_dir_is_followed(self):
        cfg = Settings({"components_dir": "elsewhere"}, self.root)
        with mock.patch.object(S, "mv_ready", side_effect=[False, True]):
            S.setup_mv(cfg, models=False)
        self.assertEqual(S.run_step.call_args_list[0].args[1], self.root / "elsewhere" / "mvtools")


class UpscaleToolsTest(unittest.TestCase):
    """編集タブの AI 拡大の道具(--only upscale-realesrgan / upscale-rtxvsr)。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.cfg = Settings({"upscale": {"tools_dir": str(self.root / "up")}}, self.root)
        self.lines = []
        p = mock.patch.object(S, "say", self.lines.append)
        p.start()
        self.addCleanup(p.stop)

    def test_split_upscale(self):
        self.assertEqual(S.split_upscale("upscale-rtxvsr, h3 ,upscale-realesrgan"), (["rtxvsr", "realesrgan"], "h3"))
        self.assertEqual(S.split_upscale("upscale-realesrgan"), (["realesrgan"], ""))
        self.assertEqual(S.split_upscale(""), ([], ""))
        self.assertEqual(S.split_upscale("facecheck,h3"), (["facecheck"], "h3"))      # 顔照合の道具も同じ経路
        self.assertEqual(S.split_upscale("agent"), (["agent"], ""))                 # 制作エージェントも同じ経路(setup_agent)

    def test_recommend_llm_model_by_ram_and_vram(self):
        self.assertEqual(S.recommend_llm_model(64, 97887)[0], "26b-a4b")        # RAM が大きければ 26B(VRAM は載せ方の級を変えるだけ)
        self.assertEqual(S.recommend_llm_model(32, 6144)[0], "26b-a4b")
        self.assertEqual(S.recommend_llm_model(24, 8188)[0], "12b")            # VRAM 8GB 級 + RAM 24GB → 12B
        self.assertEqual(S.recommend_llm_model(16, 8188)[0], "e4b")            # RAM 16GB は E4B のまま
        self.assertEqual(S.recommend_llm_model(24, 6144)[0], "e4b")            # VRAM 6GB 級は E4B
        self.assertEqual(S.recommend_llm_model(None, None)[0], "e4b")          # 分からなければ小さいとみなす
        self.assertIn("RAM", S.recommend_llm_model(24, 8188)[1])

    def test_local_llm_model_written(self):
        import tempfile
        root = Path(tempfile.mkdtemp())
        self.assertFalse(S.local_llm_model_written(root))
        (root / "studio.local.toml").write_text('[llm]\ngpu = "off"\n', encoding="utf-8")
        self.assertFalse(S.local_llm_model_written(root))
        (root / "studio.local.toml").write_text('[llm]\nmodel = "e4b"\n', encoding="utf-8")
        self.assertTrue(S.local_llm_model_written(root))

    def test_setup_agent_enables_and_migrates_the_old_install(self):
        import tempfile, tomllib
        from studio.config import load_settings
        root = Path(tempfile.mkdtemp())
        (root / "studio.toml").write_text('port = 8700\n[components.agent]\nport = 8710\nenabled = false\n', encoding="utf-8")
        (root / "creator_agent" / "yuzu_agent").mkdir(parents=True); (root / "creator_agent" / "yuzu_agent" / "__main__.py").write_text("")
        old = root / "components" / "agent"; old.mkdir(parents=True)
        (old / "config.toml").write_text('[llm]\nprovider = "openai"\ntools = "core"\nbase_url = "http://x/v1"\n[app]\nauto_approve = true\n', encoding="utf-8")
        (root / "studio.local.toml").write_text('[agent]\nbase_url = "http://mine/v1"\n', encoding="utf-8")      # 利用者が書いた値は触らない
        self.assertTrue(S.setup_agent(load_settings(root), "linux"))
        local = tomllib.loads((root / "studio.local.toml").read_text(encoding="utf-8"))
        self.assertTrue(local["components"]["agent"]["enabled"])
        self.assertEqual(local["agent"], {"base_url": "http://mine/v1", "provider": "openai", "tools": "core", "auto_approve": True})
        self.assertTrue((root / "outputs" / "agent").is_dir())
        self.assertEqual(S.migrate_old_agent(load_settings(root)), [])                 # 2 回目は写さない
        text = (root / "studio.local.toml").read_text(encoding="utf-8")
        self.assertEqual(text.count("# [agent.llms.cloud]"), 1)                         # 外部の LLM のひな形(コメント)を書き足す
        self.assertTrue(S.setup_agent(load_settings(root), "linux"))
        self.assertEqual((root / "studio.local.toml").read_text(encoding="utf-8").count("agent.llms."), 1)   # 2 回目は足さない

    def test_agent_llm_template_is_comment_only_and_skips_a_real_registration(self):
        import tempfile, tomllib
        root = Path(tempfile.mkdtemp())
        local = root / "studio.local.toml"
        self.assertTrue(S.add_agent_llm_template(local))                               # ファイルが無くても作る
        self.assertEqual(tomllib.loads(local.read_text(encoding="utf-8")), {})        # 全部コメント: 外すまで効かない
        uncommented = "\n".join(ln[2:] if ln.startswith("# ") and not ln.startswith("# 制作") and not ln.startswith("# 登録")
                                 and not ln.startswith("# 鍵") else ln for ln in S.AGENT_LLM_TEMPLATE.splitlines())
        reg = tomllib.loads("[agent]\nllm = \"studio\"\n" + uncommented)["agent"]["llms"]["cloud"]      # 外せば正しい登録になる
        self.assertEqual((reg["base_url"], reg["api_key_env"]), ("https://api.example.com/v1", "CLOUD_LLM_API_KEY"))
        local.write_text('[llm]\nmodel = "e4b"\n\n[agent.llms.mine]\nbase_url = "http://127.0.0.1:8080/v1"\nmodel = "m"\n', encoding="utf-8")
        self.assertFalse(S.add_agent_llm_template(local))                              # 自分の登録があれば足さない
        local.write_text('[llm]\nmodel = "e4b"\n', encoding="utf-8")
        self.assertTrue(S.add_agent_llm_template(local))
        self.assertTrue(local.read_text(encoding="utf-8").startswith('[llm]\nmodel = "e4b"\n\n# 制作エージェント'))   # 空行を 1 つ挟む
        self.assertEqual(tomllib.loads(local.read_text(encoding="utf-8")), {"llm": {"model": "e4b"}})

    def test_tiny_png_is_a_valid_image(self):
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(S._tiny_png()))
        self.assertEqual((im.size, im.mode), ((16, 16), "RGB"))

    def fake_zip(self, url, dest, names=None):
        import zipfile
        dest.parent.mkdir(parents=True, exist_ok=True)
        exe = "realesrgan-ncnn-vulkan.exe" if url.endswith("windows.zip") else "realesrgan-ncnn-vulkan"
        with zipfile.ZipFile(dest, "w") as z:
            for n in names or [exe, "models/realesr-animevideov3-x2.param", "models/realesr-animevideov3-x2.bin", "onepiece_demo.mp4"]:
                z.writestr(n, b"x")

    def fake_run(self, argv, **kw):
        Path(argv[argv.index("-o") + 1]).write_bytes(b"png")       # GPU(Vulkan)で 1 枚拡大できた
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def test_realesrgan_downloads_extracts_and_checks_the_gpu(self):
        got = []
        ok = S.setup_realesrgan(self.cfg, "linux", fetch=lambda u, d: (got.append(u), self.fake_zip(u, d)), run=self.fake_run)
        self.assertTrue(ok)
        d = self.root / "up" / "realesrgan"
        self.assertTrue(got[0].endswith("ubuntu.zip"))
        self.assertTrue(os.access(d / "realesrgan-ncnn-vulkan", os.X_OK))
        self.assertFalse((d / "onepiece_demo.mp4").exists() or (d / "_download").exists() or (d / "_check").exists())
        self.assertIn("GPU(Vulkan)で動くことを確かめました", "\n".join(self.lines))
        got.clear()
        self.assertTrue(S.setup_realesrgan(self.cfg, "linux", fetch=lambda u, d: got.append(u), run=self.fake_run))
        self.assertEqual(got, [])                                       # 入っていれば取り直さない(動くかだけ確かめる)

    def test_realesrgan_reports_vulkan_failure_and_bad_zip(self):
        def no_vulkan(argv, **kw):
            return types.SimpleNamespace(returncode=255, stdout="", stderr="vkCreateInstance failed -9")
        self.assertFalse(S.setup_realesrgan(self.cfg, "linux", fetch=self.fake_zip, run=no_vulkan))
        text = "\n".join(self.lines)
        self.assertIn("libvulkan1", text)
        self.assertIn("vkCreateInstance failed", text)
        self.lines.clear()
        cfg2 = Settings({"upscale": {"tools_dir": str(self.root / "up2")}}, self.root)
        evil = lambda u, d: self.fake_zip(u, d, ["../escape.txt"])
        self.assertFalse(S.setup_realesrgan(cfg2, "linux", fetch=evil, run=self.fake_run))
        self.assertFalse((self.root / "escape.txt").exists())
        self.assertIn("不正な名前", "\n".join(self.lines))

    def test_realesrgan_windows_zip_and_unsupported_os(self):
        got = []
        self.assertTrue(S.setup_realesrgan(self.cfg, "win32", fetch=lambda u, d: (got.append(u), self.fake_zip(u, d)), run=self.fake_run))
        self.assertTrue(got[0].endswith("windows.zip"))
        self.assertFalse(S.setup_realesrgan(Settings({"upscale": {"tools_dir": str(self.root / "m")}}, self.root), "darwin",
                                            fetch=self.fake_zip, run=self.fake_run))
        self.assertIn("Windows と Linux だけ", "\n".join(self.lines))

    def test_rtxvsr_needs_the_license_and_a_supported_gpu(self):
        smi = mock.Mock(return_value=["NVIDIA RTX A4000", "580.82.07", "8.6"])
        self.assertFalse(S.setup_rtxvsr(self.cfg, False, "linux", smi=smi))
        smi.assert_not_called()                                         # 同意が無ければ、GPU も調べずに断る
        self.assertIn("--accept-nvidia-license", "\n".join(self.lines))
        self.lines.clear()
        with mock.patch.object(S, "run_step") as step:
            self.assertFalse(S.setup_rtxvsr(self.cfg, True, "linux", smi=lambda: ["NVIDIA GeForce GTX 1080", "580.82.07", "6.1"]))
            self.assertFalse(S.setup_rtxvsr(self.cfg, True, "win32", smi=lambda: ["NVIDIA GeForce RTX 3060", "566.36", "8.6"]))
            step.assert_not_called()                                    # 使えない GPU なら、数 GB を取得する前に断る
        text = "\n".join(self.lines)
        self.assertIn("RTX 20 以降", text)
        self.assertIn("570.65 以降", text)

    def test_rtxvsr_steps_and_install(self):
        venv = self.root / "up" / "rtxvsr" / ".venv"
        py = venv / "bin" / "python"
        steps = S.rtxvsr_steps(venv, py)
        self.assertEqual([s.argv[:2] for s in steps], [["uv", "venv"], ["uv", "pip"], ["uv", "pip"]])
        self.assertIn(S.RTXVSR_TORCH_INDEX, steps[1].argv)
        self.assertIn("torch==2.11.0", steps[1].argv)
        self.assertEqual(steps[2].argv[steps[2].argv.index("--extra-index-url") + 1], "https://pypi.nvidia.com")
        self.assertIn("nvidia-vfx==0.2.0.0", steps[2].argv)
        self.assertEqual(len(S.rtxvsr_steps(venv, py, have_venv=True)), 2)
        ready = iter([False, True])
        with mock.patch.object(S, "run_step", return_value=True) as step, mock.patch.object(S, "ensure_uv_on_path", return_value=True), \
                mock.patch.object(S, "rtxvsr_ready", side_effect=lambda py, run=None: next(ready)):
            self.assertTrue(S.setup_rtxvsr(self.cfg, True, "linux", smi=lambda: ["NVIDIA RTX PRO 4000", "580.178.04", "12.0"]))
        self.assertEqual(step.call_count, 3)

    GOOD_GPU = ["NVIDIA RTX PRO 4000 Blackwell", "580.178.04", "12.0", "24467"]

    def sv_paths(self):
        from studio import upscale
        return (upscale.seedvr2_repo(self.cfg), upscale.seedvr2_venv(self.cfg), upscale.seedvr2_python(self.cfg, "linux"), upscale.seedvr2_models(self.cfg))

    def test_seedvr2_refuses_unsupported_gpus_before_downloading(self):
        with mock.patch.object(S, "run_step") as step, mock.patch.object(S, "ensure_uv_on_path") as uv:
            for fields, needle in ((None, "SeedVR2 は NVIDIA の GPU だけで使えます"), (["GTX 1080", "580.1", "6.1", "8192"], "SeedVR2 に対応していません"),
                                   (["RTX 3050 Laptop", "580.1", "8.6", "4096"], "6GB 以上が要ります"), (["RTX 4070", "580.1", "8.9"], "nvidia-smi")):
                self.lines.clear()
                self.assertFalse(S.setup_seedvr2(self.cfg, "linux", smi=lambda: fields), fields)
                self.assertTrue(any(line.startswith("失敗しました: ") and needle in line for line in self.lines), (fields, self.lines))
            step.assert_not_called()
            uv.assert_not_called()
        self.assertFalse((self.root / "up" / "seedvr2").exists())

    def test_seedvr2_steps_clone_pin_venv_torch_requirements_and_models(self):
        from studio import upscale
        repo, venv, py, models = self.sv_paths()
        steps = S.seedvr2_steps(repo, venv, py, models, head=None)
        argvs = [s.argv for s in steps]
        self.assertEqual(argvs[0], ["git", "clone", upscale.SEEDVR2_REPO_URL, str(repo)])
        self.assertEqual(argvs[1], ["git", "-C", str(repo), "checkout", "--quiet", "f7362118d67db1045f4374428a0f5c814c7d0b7a"])
        self.assertEqual(argvs[2], ["uv", "venv", "--python", "3.12", str(venv)])
        self.assertEqual(argvs[3], ["uv", "pip", "install", "--python", str(py), "--index-url", "https://download.pytorch.org/whl/cu128",
                                    "torch==2.11.0", "torchvision==0.26.0"])
        self.assertEqual(argvs[4], ["uv", "pip", "install", "--python", str(py), "-r", str(repo / "requirements.txt")])
        self.assertEqual(argvs[5][:2], [str(py), "-c"])
        self.assertIn("download_weight('seedvr2_ema_3b_fp8_e4m3fn.safetensors', 'ema_vae_fp16.safetensors', " + repr(str(models)) + ")", argvs[5][2])
        self.assertEqual(steps[5].cwd, str(repo))                                     # 本体の src を読むので cwd は repo
        compile(argvs[5][2], "<download>", "exec")
        # 別の版の取得物は、取り直さずに固定の版に合わせる。venv があれば作らない
        again = [s.argv for s in S.seedvr2_steps(repo, venv, py, models, head="0" * 40, have_venv=True)]
        self.assertEqual(again[:2], [["git", "-C", str(repo), "fetch", "--quiet", "origin"],
                                     ["git", "-C", str(repo), "checkout", "--quiet", upscale.SEEDVR2_COMMIT]])
        self.assertEqual([a[:3] for a in again[2:]], [["uv", "pip", "install"], ["uv", "pip", "install"], [str(py), "-c", again[4][2]]])
        pinned = [s.argv for s in S.seedvr2_steps(repo, venv, py, models, head=upscale.SEEDVR2_COMMIT, have_venv=True)]
        self.assertFalse(any(a[0] == "git" for a in pinned))

    def fake_tools(self, models=True):
        from studio import upscale
        repo, venv, py, mdir = self.sv_paths()
        touch(py)
        touch(repo / "inference_cli.py")
        (repo / ".git").mkdir(exist_ok=True)
        if models:
            for f in (upscale.SEEDVR2_DIT, upscale.SEEDVR2_VAE):
                mdir.mkdir(parents=True, exist_ok=True)
                with open(mdir / f, "wb") as fh:
                    fh.truncate(upscale.SEEDVR2_MODEL_MIN_BYTES + 1)

    def sv_run(self, head=None, import_rc=0):
        from studio import upscale
        calls = []

        def run(argv, **kw):
            calls.append((list(argv), kw.get("cwd")))
            if argv[:2] == ["git", "-C"]:
                return types.SimpleNamespace(returncode=0, stdout=(head or upscale.SEEDVR2_COMMIT) + "\n", stderr="")
            return types.SimpleNamespace(returncode=import_rc, stdout="", stderr="")
        return run, calls

    def test_seedvr2_ready_checks_imports_in_the_repo_and_model_sizes(self):
        from studio import upscale
        repo, venv, py, models = self.sv_paths()
        run, calls = self.sv_run()
        self.assertFalse(S.seedvr2_ready(py, repo, models, run))                    # 何も無い
        self.fake_tools(models=False)
        self.assertFalse(S.seedvr2_ready(py, repo, models, run))                    # モデルが無い
        self.assertEqual(calls, [])
        self.fake_tools()
        self.assertTrue(S.seedvr2_ready(py, repo, models, run))
        (argv, cwd), = calls
        self.assertEqual((argv[:2], cwd), ([str(py), "-c"], str(repo)))
        self.assertIn("from src.utils.downloads import download_weight", argv[2])
        self.assertIn("torch.cuda.is_available()", argv[2])
        self.assertIn("cv2", argv[2])
        self.assertFalse(S.seedvr2_ready(py, repo, models, self.sv_run(import_rc=1)[0]))
        (models / upscale.SEEDVR2_VAE).write_bytes(b"x")                             # 取得の途中で止まった大きさ
        self.assertFalse(S.seedvr2_ready(py, repo, models, run))

    def test_seedvr2_install_runs_the_steps_and_skips_when_ready(self):
        repo, venv, py, models = self.sv_paths()
        with mock.patch.object(S, "run_step", return_value=True) as step, mock.patch.object(S, "ensure_uv_on_path", return_value=True), \
                mock.patch.object(S.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(S, "seedvr2_ready", return_value=True) as ready:
            self.assertTrue(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=self.sv_run()[0]))
        ready.assert_called_once()                                                    # 取得物が無ければ、確かめるのは入れた後だけ
        self.assertEqual([c.args[0].argv[:2] for c in step.call_args_list][:3], [["git", "clone"], ["git", "-C"], ["uv", "venv"]])
        self.assertEqual(step.call_count, 6)
        self.assertEqual(step.call_args_list[0].args[1], self.root / "up" / "seedvr2")
        self.assertIn(S.SEEDVR2_NOTICE, "\n".join(self.lines))
        self.assertIn("約 7GB のダウンロード(CUDA 版の torch と CUDA の部品 約 3GB、モデル 約 3.7GB)で、ディスクには約 11GB 使います", S.SEEDVR2_NOTICE)
        # 入っていて固定の版なら、何も取らない
        self.fake_tools()
        run, calls = self.sv_run()
        with mock.patch.object(S, "run_step") as step, mock.patch.object(S, "ensure_uv_on_path") as uv:
            self.assertTrue(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=run))
        step.assert_not_called()
        uv.assert_not_called()
        self.assertTrue(any("準備済みです" in line for line in self.lines))

    def test_seedvr2_failures(self):
        repo, venv, py, models = self.sv_paths()
        # 取得に失敗したら、中途半端な repo を残さない
        def failing(step, d):
            if step.argv[:2] == ["git", "clone"]:
                repo.mkdir(parents=True)
                (repo / "half").write_text("x")
                return False
            return True
        with mock.patch.object(S, "run_step", side_effect=failing), mock.patch.object(S, "ensure_uv_on_path", return_value=True), \
                mock.patch.object(S.shutil, "which", return_value="/usr/bin/git"):
            self.assertFalse(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=self.sv_run()[0]))
        self.assertFalse(repo.exists())
        # git の取得物でない repo は消さずに断る
        touch(repo / "inference_cli.py")
        self.lines.clear()
        with mock.patch.object(S, "run_step") as step:
            self.assertFalse(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=self.sv_run()[0]))
        step.assert_not_called()
        self.assertTrue(any("git の取得物ではありません" in line for line in self.lines))
        self.assertTrue((repo / "inference_cli.py").exists())
        shutil.rmtree(repo)
        # git が無い
        self.lines.clear()
        with mock.patch.object(S.shutil, "which", return_value=None), mock.patch.object(S, "run_step") as step:
            self.assertFalse(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=self.sv_run()[0]))
        step.assert_not_called()
        self.assertTrue(any("git が見つかりません" in line for line in self.lines))
        # 入れ終わっても読み込めない: 原因を出す(Linux は libGL の案内も)
        self.lines.clear()
        with mock.patch.object(S, "run_step", return_value=True), mock.patch.object(S, "ensure_uv_on_path", return_value=True), \
                mock.patch.object(S.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(S, "seedvr2_ready", return_value=False), \
                mock.patch.object(S.subprocess, "call", return_value=1) as call:
            self.assertFalse(S.setup_seedvr2(self.cfg, "linux", smi=lambda: self.GOOD_GPU, run=self.sv_run()[0]))
        self.assertEqual(call.call_args.kwargs["cwd"], str(repo))
        self.assertTrue(any("libgl1" in line for line in self.lines))

    def test_only_upscale_seedvr2_touches_no_engine(self):
        with mock.patch.object(S, "check_prerequisites") as pre, mock.patch.object(S, "setup_seedvr2", return_value=True) as sv, \
                mock.patch.object(S, "offer_shortcut") as icon, mock.patch.object(S, "setup_mv") as mv, mock.patch.object(S, "component_steps") as comp, \
                mock.patch.object(S, "git_clone") as clone, mock.patch.object(S, "load_settings", return_value=self.cfg):
            self.assertEqual(S.main(["--only", "upscale-seedvr2"]), 0)
            self.assertEqual(S.main(["--only", "upscale-seedvr2", "--no-models"]), 0)      # 画面の「入れる」(モデルは道具の一部なので取る)
        for m in (pre, mv, icon, comp, clone):
            m.assert_not_called()
        self.assertEqual([c.args for c in sv.call_args_list], [(self.cfg,), (self.cfg,)])
        text = "\n".join(self.lines)
        self.assertIn("upscale-seedvr2 SeedVR2(高画質・時間がかかります)(編集タブの AI 拡大)", text)
        self.assertIn(str(self.root / "up" / "seedvr2"), text)
        self.assertEqual(S.split_upscale("upscale-seedvr2,h3"), (["seedvr2"], "h3"))

    def test_only_upscale_touches_no_engine_and_skips_the_shortcut(self):
        with mock.patch.object(S, "check_prerequisites") as pre, mock.patch.object(S, "setup_upscale", return_value=True) as up, \
                mock.patch.object(S, "offer_shortcut") as icon, mock.patch.object(S, "setup_mv") as mv, \
                mock.patch.object(S, "load_settings", return_value=self.cfg):
            self.assertEqual(S.main(["--only", "upscale-rtxvsr", "--accept-nvidia-license"]), 0)
        pre.assert_not_called()
        mv.assert_not_called()
        icon.assert_not_called()
        up.assert_called_once_with(self.cfg, "rtxvsr", accept_license=True)
        with mock.patch.object(S, "setup_upscale", return_value=False), mock.patch.object(S, "load_settings", return_value=self.cfg):
            self.assertEqual(S.main(["--only", "upscale-realesrgan"]), 1)
        with mock.patch.object(S, "load_settings", return_value=self.cfg):
            self.assertEqual(S.main(["--only", "upscale-nope"]), 2)
        self.assertIn("upscale-realesrgan", "\n".join(self.lines))      # 使える名前の案内に出る


class PrefetchLlmTest(unittest.TestCase):
    """setup --llm: llama-server と GGUF に加えて、画像・音声を読む投影ファイル(約 0.56GB)も、管理役と同じ関数で取得する。"""

    def setUp(self):
        from studio import llm as llm_mod
        self.llm = llm_mod
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.cfg = Settings({"llm": {"tools_dir": str(self.root / "tools")}}, self.root)
        self.said = []
        p = mock.patch.object(S, "say", self.said.append)
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("use_gpu", False), ("find_binary", self.root / "llama-server"), ("find_gguf", self.root / "m.gguf")):
            p = mock.patch.object(llm_mod, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_projector_is_fetched_when_missing(self):
        proj = self.root / "tools" / self.llm.MMPROJ_FILE
        with mock.patch.object(self.llm, "find_mmproj", return_value=None), mock.patch.object(self.llm, "download_mmproj", return_value=proj) as download:
            self.assertTrue(S.prefetch_llm(self.cfg))
        download.assert_called_once_with(self.cfg)
        self.assertIn(f"  画像・音声を読む投影ファイル: {proj}", self.said)
        self.assertIn("約 0.56GB", self.said[0])

    def test_an_existing_projector_is_not_downloaded_again(self):
        proj = self.root / "have" / self.llm.MMPROJ_FILE
        with mock.patch.object(self.llm, "find_mmproj", return_value=proj), mock.patch.object(self.llm, "download_mmproj") as download:
            self.assertTrue(S.prefetch_llm(self.cfg))
        download.assert_not_called()

    def test_a_failed_download_is_reported_and_setup_goes_on(self):
        with mock.patch.object(self.llm, "find_mmproj", return_value=None), mock.patch.object(self.llm, "download_mmproj", side_effect=OSError("network down")):
            self.assertFalse(S.prefetch_llm(self.cfg))
        self.assertTrue(any("同梱 LLM の取得" in line and "network down" in line for line in self.said))
        self.assertTrue(any("最初に使うときにも取得します" in line for line in self.said))


class ExistingH3CacheTest(unittest.TestCase):
    """既に入れてあるエンジン(h3)の量子化キャッシュ: 有無を確かめて知らせ、足りなければ作るか聞く(h3_cache_status / plan_existing_h3 / main)。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.d = self.root / "minimax-h3"
        touch(self.d / "scripts" / "prepare_lowvram.py")
        self.pq = self.d / "models" / "prequant"
        self.lines = []
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.startswith("H3_")]:
            del os.environ[k]
        self.real_ask_yes = S.ask_yes
        for target, new in (("say", self.lines.append), ("ask_yes", mock.Mock(return_value=True)), ("gpu_info", lambda: None)):    # GPU 不明 = 構成の問いを出さない(今までどおり)
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)
        self.streaming = mock.patch.object(S.h3cache, "file_streaming", return_value=True)      # Windows か RAM 48GB 未満の PC
        self.streaming.start()
        self.addCleanup(self.streaming.stop)

    def cache(self, name: str, base: Path = None) -> None:
        for f in ("config.json", "meta.json"):
            touch((base or self.pq) / name / f)

    def venv(self, plat: str = "linux") -> Path:
        return touch(self.d / "venv" / ("Scripts/python.exe" if plat == "win32" else "bin/python"))

    def text(self) -> str:
        return "\n".join(self.lines)

    def test_status_counts_only_finished_caches(self):
        st = S.h3_cache_status(self.d, want_ref=True, plat="linux")
        self.assertEqual((st["base"], st["ref"], st["venv"], st["missing"], st["dir"]), (False, False, None, ["base", "ref"], self.pq))
        touch(self.pq / "transformer_int8" / "config.json")                 # meta.json の無いもの・作りかけ(.tmp)は数えない
        self.cache("transformer_ref_int8.tmp")
        self.assertEqual(S.h3_cache_status(self.d, plat="linux")["missing"], ["base", "ref"])
        self.cache("transformer_int8")
        self.assertEqual(S.h3_cache_status(self.d, plat="linux")["missing"], ["ref"])
        self.assertEqual(S.h3_cache_status(self.d, want_ref=False, plat="linux")["missing"], [])        # --no-ref では参照用を数えない
        self.cache("transformer_ref_int8")
        st = S.h3_cache_status(self.d, plat="linux")
        self.assertEqual((st["base"], st["ref"], st["missing"]), (True, True, []))

    def test_status_follows_the_engine_env_and_finds_the_venv(self):
        other = self.root / "pq"
        self.cache("transformer_int8", other)
        self.assertEqual(S.h3_cache_status(self.d, env={"H3_TE_PREQUANT_DIR": str(other)})["missing"], ["ref"])
        both = {"H3_TE_PREQUANT_DIR": str(other), "H3_TRANSFORMER_PREQUANT_DIR": str(self.pq)}
        self.assertEqual(S.h3_cache_status(self.d, env=both)["dir"], self.pq)              # transformer の場所が勝つ(エンジンと同じ)
        os.environ["H3_TE_PREQUANT_DIR"] = str(other)                                    # env を渡さなければ、このプロセスの環境
        self.assertEqual(S.h3_cache_status(self.d)["dir"], other)
        self.assertIsNone(S.h3_cache_status(self.d, plat="linux")["venv"])
        dot = touch(self.d / ".venv" / "bin" / "python")
        self.assertEqual(S.h3_cache_status(self.d, plat="linux")["venv"], dot)
        self.assertEqual(S.h3_venv_python(self.d, "linux"), dot)
        plain = self.venv("linux")
        self.assertEqual(S.h3_venv_python(self.d, "linux"), plain)                       # venv が先(studio.components と同じ)
        self.assertIsNone(S.h3_venv_python(self.d, "win32"))

    def test_nothing_to_do_prints_one_line(self):
        self.venv()
        self.cache("transformer_int8")
        self.cache("transformer_ref_int8")
        self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "linux"))
        self.assertIn("  キャッシュ: 本体 ✓ 参照用 ✓", self.lines)
        S.ask_yes.assert_not_called()
        self.lines.clear()
        shutil.rmtree(self.pq / "transformer_ref_int8")
        self.assertIsNone(S.plan_existing_h3(self.d, False, {}, "linux"))       # --no-ref: 参照用が無くても作らない
        self.assertIn("  キャッシュ: 本体 ✓ 参照用 未(--no-ref なので作りません)", self.lines)
        S.ask_yes.assert_not_called()

    def test_missing_asks_and_returns_the_prepare_step(self):
        py = self.venv()
        self.cache("transformer_int8")
        step = S.plan_existing_h3(self.d, True, {}, "linux")
        S.ask_yes.assert_called_once_with("  いま作りますか?")
        self.assertEqual((step.argv, step.env, step.cwd), ([str(py), "scripts/prepare_lowvram.py", "--ref"], {}, "."))
        self.assertIn("参照モード用(transformer_ref_int8、約 32GB。MV・参照画像のショート動画・動画タブの参照モード)", self.text())
        self.assertNotIn("本体(transformer_int8", self.text())
        self.assertIn("約 37GB", self.text())
        self.assertIn("数時間", self.text())

    def test_windows_no_ref_and_a_moved_cache_dir(self):
        py = self.venv("win32")
        step = S.plan_existing_h3(self.d, False, {}, "win32")
        self.assertEqual((step.argv, step.env), ([str(py), "scripts\\prepare_lowvram.py"], {"HF_HUB_DISABLE_SYMLINKS": "1"}))   # --no-ref
        self.assertIn("本体(transformer_int8、約 32GB", self.text())
        self.assertNotIn("参照モード用(", self.text())
        moved = self.root / "pq"
        step = S.plan_existing_h3(self.d, True, {"H3_TRANSFORMER_PREQUANT_DIR": str(moved)}, "win32")
        self.assertEqual(step.env, {"HF_HUB_DISABLE_SYMLINKS": "1", "H3_TE_PREQUANT_DIR": str(moved)})      # prepare にも同じ場所を渡す
        self.assertEqual(step.argv[-1], "--ref")

    def test_without_a_terminal_it_prints_the_command_and_skips(self):
        self.venv()
        with mock.patch.object(S, "ask_yes", self.real_ask_yes), mock.patch.object(sys, "stdin", None):     # 自動実行(端末でない)
            self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "linux"))
        self.assertIn(f"    cd {self.d} && venv/bin/python scripts/prepare_lowvram.py --ref", self.lines)
        self.assertIn("作らずに進みます", self.text())

    def test_without_the_venv_it_asks_for_the_engine_install_first(self):
        self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "linux"))
        S.ask_yes.assert_not_called()
        self.assertIn("先にエンジンの install を実行してください", self.text())
        self.assertIn(f"    cd {self.d}", self.lines)
        self.assertIn("    bash scripts/install.sh", self.lines)
        self.lines.clear()
        self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "win32"))
        self.assertIn("    cmd /c scripts\\install.bat", self.lines)

    def test_an_old_engine_is_asked_to_update_first(self):
        self.venv()
        (self.d / "scripts" / "prepare_lowvram.py").unlink()              # 2026-11-18 より古いエンジン
        self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "linux"))
        S.ask_yes.assert_not_called()
        self.assertIn("update(update.bat / update.sh。README の「更新(スタジオとエンジン)」)で更新してから", self.text())

    def test_a_big_ram_host_is_only_told_how(self):
        """Linux で RAM 48GB 以上なら、エンジンが起動時に bf16 から作れる。prepare は bf16 の重みを消すので勧めず、残すコマンドだけを出す。"""
        self.venv()
        self.streaming.stop()
        with mock.patch.object(S.h3cache, "file_streaming", return_value=False):
            self.assertIsNone(S.plan_existing_h3(self.d, True, {}, "linux"))
            S.ask_yes.assert_not_called()
            self.assertIn(f"    cd {self.d} && venv/bin/python scripts/prepare_lowvram.py --ref --keep-source", self.lines)
            self.lines.clear()
            self.assertIsNone(S.plan_existing_h3(self.d, True, {"H3_LOWVRAM": "1"}, "linux"))      # group で読まない構成も同じ
        self.streaming.start()
        self.assertIn("無くても動きます", self.text())
        self.assertIsNone(S.plan_existing_h3(self.d, True, {"H3_LOWVRAM": "1"}, "win32"))
        S.ask_yes.assert_not_called()

    # ---- main の流れ(dir を書いた既存のエンジン = existing) ----

    def run_main(self, *argv):
        cfg = Settings({"components": {"h3": {"dir": str(self.d)}}}, self.root)
        run_step = mock.Mock(return_value=True)
        with mock.patch.object(S, "load_settings", return_value=cfg), mock.patch.object(S, "check_prerequisites", return_value=True), \
                mock.patch.object(S, "run_step", run_step), mock.patch.object(S, "print_summary"):
            rc = S.main(["--only", "h3", *argv])
        return rc, run_step

    def test_main_builds_the_missing_cache_after_asking(self):
        py = self.venv()
        rc, run_step = self.run_main()
        self.assertEqual(rc, 0)
        S.ask_yes.assert_called_once_with("  いま作りますか?")
        ((step, comp_dir), _), = run_step.call_args_list
        self.assertEqual((step.argv, comp_dir), ([str(py), "scripts/prepare_lowvram.py", "--ref"], self.d))
        self.assertIn("== 環境とモデルの準備 ==", "\n".join(self.lines))

    def test_main_no_ref_drops_the_flag(self):
        self.venv()
        rc, run_step = self.run_main("--no-ref")
        self.assertEqual(run_step.call_args[0][0].argv[-1], "scripts/prepare_lowvram.py")

    def test_main_does_not_run_anything_when_declined_complete_or_no_models(self):
        self.venv()
        S.ask_yes.return_value = False                     # 端末でない・「いいえ」
        rc, run_step = self.run_main()
        self.assertEqual(rc, 0)
        run_step.assert_not_called()
        self.assertIn(f"    cd {self.d} && venv/bin/python scripts/prepare_lowvram.py --ref", self.lines)
        S.ask_yes.reset_mock()
        rc, run_step = self.run_main("--no-models")          # モデルを扱わないときは確かめもしない
        run_step.assert_not_called()
        S.ask_yes.assert_not_called()
        self.cache("transformer_int8")
        self.cache("transformer_ref_int8")
        rc, run_step = self.run_main()
        run_step.assert_not_called()
        S.ask_yes.assert_not_called()
        self.assertIn("  キャッシュ: 本体 ✓ 参照用 ✓", self.lines)

    def test_main_stops_when_the_build_fails(self):
        self.venv()
        cfg = Settings({"components": {"h3": {"dir": str(self.d)}}}, self.root)
        with mock.patch.object(S, "load_settings", return_value=cfg), mock.patch.object(S, "check_prerequisites", return_value=True), \
                mock.patch.object(S, "run_step", return_value=False), mock.patch.object(S, "print_summary") as summary:
            self.assertEqual(S.main(["--only", "h3"]), 1)
        summary.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class SetupBatTest(unittest.TestCase):
    """setup.bat の書き方(Windows の cmd は .bat を画面のコードページで 1 行ずつ読む)。"""

    def lines(self):
        raw = (_path.parent.parent / "setup.bat").read_bytes()
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))          # CRLF だけ
        return raw.split(b"\r\n")

    def test_ascii_only_and_no_code_page_switch(self):
        # chcp は 932 との切り替えで画面を消す(microsoft/terminal#9446)。Windows Terminal で setup.py の最後の
        # 「失敗しました」「もう一度実行」が消え、プロンプトだけが上に残った(2026-11-28、Windows 11)。
        # 切り替えない以上、cmd は .bat を画面のコードページ(932 など)で読むので、ASCII だけで書く
        lines = self.lines()
        self.assertTrue(all(line.isascii() for line in lines))
        self.assertFalse(any(b"chcp" in line.lower() for line in lines if not line.lower().startswith(b"rem ")))
        self.assertIn(b".venv\\Scripts\\python.exe scripts\\setup.py %*", lines)

    def test_notices_come_from_the_ps1(self):
        import re
        bat = b"\n".join(self.lines()).decode("ascii")
        keys = set(re.findall(r"call :notice (\w+) ", bat))
        self.assertEqual(keys, {"uv_reopen", "venv_failed", "uv_new"})
        raw = (_path.parent / "setup_notice.ps1").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))                 # BOM: Windows PowerShell 5.1 が UTF-8 と読む
        ps1 = raw.decode("utf-8-sig")
        for k in keys:
            self.assertIn(f'"{k}" = @(', ps1)
        self.assertNotIn("OutputEncoding", ps1)                            # コードページを変えない(画面が消える)
        self.assertIn("もう一度実行してください", ps1)


class SetupLogTest(unittest.TestCase):
    """logs/setup.log(画面が消えても、どこで止まったか後から分かるように)。"""

    def tearDown(self):
        if S._log_file is not None:
            S._log_file.close()
        S._log_file, S._log_path = None, None

    def test_records_steps_and_exit_code(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)

            def fake_main(argv):
                S.say("== 事前確認 ==")
                with mock.patch.object(S.subprocess, "call", return_value=3), mock.patch("builtins.print"):
                    S.run_step(S.Step("h3: 環境の作成", ["x"]), root)
                return 1
            with mock.patch.object(S, "main", fake_main), mock.patch("builtins.print"):
                self.assertEqual(S.run_logged(["--only", "h3"], root), 1)
            text = (root / "logs" / "setup.log").read_text(encoding="utf-8")
        self.assertIn("args: --only h3", text)
        self.assertIn("== 事前確認 ==", text)
        self.assertIn(">>> h3: 環境の作成", text)
        self.assertIn("(終了コード 3、", text)
        self.assertIn("失敗しました: h3: 環境の作成(終了コード 3)", text)
        self.assertIn("setup の経過の記録:", text)
        self.assertIn("終了コード 1 =====", text)

    def test_records_a_crash(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            with mock.patch.object(S, "main", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
                S.run_logged([], root)
            S._log_file.close()
            text = (root / "logs" / "setup.log").read_text(encoding="utf-8")
        self.assertIn("RuntimeError: boom", text)


class ShortcutTest(unittest.TestCase):
    """Windows のデスクトップの起動アイコン(offer_shortcut)。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.desk = Path(self._t.name) / "デスクトップ"
        self.desk.mkdir()
        self.calls, self.lines = [], []
        p = mock.patch.object(S, "say", self.lines.append)
        p.start()
        self.addCleanup(p.stop)

    def fake_run(self, argv, **kw):
        self.calls.append((argv, kw.get("env") or {}))
        self.assertIs(kw.get("stdin"), subprocess.DEVNULL)                 # この画面の入力を PowerShell に触らせない
        if "GetFolderPath" in argv[-1]:
            b64 = base64.b64encode(str(self.desk).encode("utf-8")).decode("ascii")
            return types.SimpleNamespace(returncode=0, stdout=(b64 + "\r\n").encode("ascii"), stderr=b"")
        if "CreateShortcut" in argv[-1]:
            Path(kw["env"]["YCS_LNK"]).write_bytes(b"lnk")
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    def test_other_os_does_nothing(self):
        self.assertIsNone(S.offer_shortcut(Path("/r"), "linux", self.fake_run))
        self.assertEqual(self.calls, [])

    def test_creates_with_paths_in_env(self):
        root = Path("C:/AI/h3-creator-studio")
        with mock.patch.object(S, "ask_yes", return_value=True):
            lnk = S.offer_shortcut(root, "win32", self.fake_run)
        self.assertEqual(lnk, self.desk / "YUZU Creator Studio.lnk")       # 日本語のデスクトップ名も UTF-8 で読む
        argv, env = self.calls[1]
        self.assertIn("CreateShortcut($env:YCS_LNK)", argv[-1])
        self.assertIn("$s.Arguments = '--open'", argv[-1])
        self.assertEqual((env["YCS_TARGET"], env["YCS_DIR"], env["YCS_LNK"]),
                         (str(root / "run.bat"), str(root), str(self.desk / "YUZU Creator Studio.lnk")))
        self.assertTrue(env["YCS_ICON"].endswith("favicon.ico"))
        self.assertIn("ダブルクリックでスタジオが起動し", "\n".join(self.lines))
        self.assertNotIn("OutputEncoding", self.calls[0][0][-1])            # 画面のコードページを変えない(Windows 10 で日本語が消える)

    def test_desktop_unknown_is_reported(self):
        # 2026-11-28: デスクトップの場所が取れないと、何も言わずに終わっていた
        def broken(argv, **kw):
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr="#< CLIXML\r\n何かのエラー\r\n".encode("utf-8"))
        with mock.patch.object(S, "ask_yes") as ask:
            self.assertIsNone(S.offer_shortcut(Path("/r"), "win32", broken))
            ask.assert_not_called()
        text = "\n".join(self.lines)
        self.assertIn("デスクトップの場所が分かりません(PowerShell のエラー: 何かのエラー)", text)
        self.assertIn(".\\setup.bat --shortcut", text)

        def missing(argv, **kw):
            raise FileNotFoundError("powershell")
        self.lines.clear()
        self.assertIsNone(S.offer_shortcut(Path("/r"), "win32", missing))
        self.assertIn("PowerShell を起動できません", "\n".join(self.lines))

    def test_create_failure_is_reported(self):
        def no_file(argv, **kw):
            if "GetFolderPath" in argv[-1]:
                return self.fake_run(argv, **kw)
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")    # 終わったがファイルができていない
        with mock.patch.object(S, "ask_yes", return_value=True):
            self.assertIsNone(S.offer_shortcut(Path("/r"), "win32", no_file))
        self.assertIn("アイコンのファイルができていません", "\n".join(self.lines))

    def test_shortcut_flag_does_only_that(self):
        with mock.patch.object(S, "offer_shortcut", return_value=Path("x.lnk")) as offer, \
                mock.patch.object(S, "check_prerequisites") as pre, mock.patch.object(S.sys, "platform", "win32"):
            self.assertEqual(S.main(["--shortcut"]), 0)
        offer.assert_called_once()
        pre.assert_not_called()
        with mock.patch.object(S.sys, "platform", "linux"):
            self.assertEqual(S.main(["--shortcut"]), 0)
        self.assertIn("./run.sh --open", "\n".join(self.lines))

    def test_existing_or_declined(self):
        (self.desk / "YUZU Creator Studio.lnk").write_bytes(b"x")
        with mock.patch.object(S, "ask_yes") as ask:
            self.assertEqual(S.offer_shortcut(Path("/r"), "win32", self.fake_run), self.desk / "YUZU Creator Studio.lnk")
            ask.assert_not_called()
        (self.desk / "YUZU Creator Studio.lnk").unlink()
        with mock.patch.object(S, "ask_yes", return_value=False):
            self.assertIsNone(S.offer_shortcut(Path("/r"), "win32", self.fake_run))
        self.assertEqual(len(self.calls), 2)                               # 場所を聞いただけで、作っていない

    def test_icon_exists(self):
        self.assertTrue((Path(S.__file__).resolve().parent.parent / "web" / "favicon.ico").is_file())


class SweepLeftoversTest(unittest.TestCase):
    def test_reports_and_deletes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            hub = root / "hub"
            snap = hub / S.h3cache.HF_MODEL_DIR / "snapshots" / "r" / "transformer_ref"
            p = touch(snap / "diffusion_pytorch_model-00013-of-00014.safetensors")
            p.write_bytes(b"z" * 500)
            for f in ("config.json", "meta.json"):
                touch(root / "h3" / "models" / "prequant" / "transformer_ref_int8" / f)
                touch(root / "h3" / "models" / "prequant" / "transformer_int8" / f)
            cfg = Settings({"components": {"h3": {"env": {"HF_HUB_CACHE": str(hub), "H3_GROUP_STREAM_HOST": "file"}}}}, root)
            touch(hub / S.h3cache.HF_MODEL_DIR / "refs" / "main").write_text("r\n")
            old = touch(hub / S.h3cache.HF_MODEL_DIR / "snapshots" / "old" / "transformer" / "x.safetensors")
            old.write_bytes(b"o" * 300)
            lines = []
            with mock.patch.object(S, "say", lines.append):
                freed = S.sweep_h3_leftovers(root / "h3", cfg, "win32", 12288)
                self.assertEqual(S.sweep_h3_leftovers(root / "h3", cfg, "win32", 12288), 0.0)       # もう無い: 何も言わない
            self.assertEqual(round(freed * 1e9), 800)
            self.assertFalse(p.exists() or old.exists())
            self.assertIn("使っていない版のフォルダが 1 つあります", lines[0])
            self.assertIn("使わなくなった bf16 の原本が 1 本あります", lines[1])
            self.assertEqual(len(lines), 3)

    def _te_case(self, root: Path, components: dict):
        """動画のエンジンが量子化済みのテキストエンコーダを持ち、最初の起動で取った原本が HF キャッシュに残っている PC(RAM が多い Linux)。"""
        hub = root / "hub"
        te = touch(hub / S.h3cache.HF_MODEL_DIR / "snapshots" / "r" / "text_encoder" / "model-00001-of-00014.safetensors")
        te.write_bytes(b"t" * 700)
        touch(hub / S.h3cache.HF_MODEL_DIR / "refs" / "main").write_text("r\n")
        touch(root / "h3" / "models" / "prequant" / "te_bnb-4bit_prune1" / "config.json")
        comps = {"h3": {"env": {"HF_HUB_CACHE": str(hub), "H3_GROUP_STREAM_HOST": "pinned"}}, **components}
        return te, Settings({"components": comps}, root)

    def test_text_encoder_source_goes_without_the_image_engine(self):
        # 画像のエンジンを入れていない(無効 / フォルダが無い)なら、原本を要る人はいない(2026-12-12)
        for comps in ({}, {"h3image": {"enabled": False}}, {"h3image": {"dir": "no-such-dir"}}):
            with tempfile.TemporaryDirectory() as t:
                root = Path(t)
                te, cfg = self._te_case(root, comps)
                with mock.patch.object(S, "say", lambda *_: None):
                    freed = S.sweep_h3_leftovers(root / "h3", cfg, "linux", 32607)
                self.assertEqual((round(freed * 1e9), te.exists()), (700, False), comps)

    def test_text_encoder_source_stays_for_an_image_engine_without_its_own(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "img").mkdir()
            te, cfg = self._te_case(root, {"h3image": {"dir": "img"}})                    # 入れてあるが、テキストエンコーダがまだ無い
            with mock.patch.object(S, "say", lambda *_: None):
                self.assertEqual(S.sweep_h3_leftovers(root / "h3", cfg, "linux", 32607), 0.0)
            self.assertTrue(te.exists())
            touch(root / "img" / "models" / "te" / "config.json")                          # 作り終えたら消せる
            with mock.patch.object(S, "say", lambda *_: None):
                S.sweep_h3_leftovers(root / "h3", cfg, "linux", 32607)
            self.assertFalse(te.exists())

    def test_text_encoder_source_stays_while_an_external_image_engine_is_unplugged(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            te, cfg = self._te_case(root, {"h3image": {"dir": "no-such-dir"}})
            with mock.patch.object(S.storage, "is_external", lambda c, cfg=None: c == "h3image"), mock.patch.object(S, "say", lambda *_: None):
                self.assertEqual(S.sweep_h3_leftovers(root / "h3", cfg, "linux", 32607), 0.0)
            self.assertTrue(te.exists())


class SharedTextEncoderTest(unittest.TestCase):
    """画像のエンジンのテキストエンコーダ: 動画のエンジンが作った量子化済みを使う(share_h3_te)、既存の画像のエンジンの確認(plan_existing_h3image)。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.toml = self.root / "studio.local.toml"
        self.h3 = self.root / "minimax-h3"
        self.img = self.root / "minimax-h3-image-server"
        self.img.mkdir()
        self.shared = self.h3 / "models" / "prequant" / "te_bnb-4bit_prune1"
        self.cfg = Settings({}, self.root)
        self.lines = []
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.startswith(("H3_", "H3IMG_"))]:
            del os.environ[k]
        for target, new in (("say", self.lines.append), ("ask_yes", mock.Mock(return_value=True))):
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)

    def test_write_local_env(self):
        self.toml.write_text("[components.h3image]\ndir = 'C:\\e'\n[gpu]\nmode = 'auto'\n", encoding="utf-8")
        self.assertTrue(S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", "C:\\a\\te"))
        self.assertTrue(S.write_local_env(self.toml, "h3image", "H3IMG_STEPS", "6"))
        self.assertTrue(S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", "C:\\b\\te"))      # 同じキーは置き換える
        import tomllib
        cfg = tomllib.loads(self.toml.read_text(encoding="utf-8"))
        self.assertEqual(cfg["components"]["h3image"], {"dir": "C:\\e", "env": {"H3IMG_TE_DIR": "C:\\b\\te", "H3IMG_STEPS": "6"}})
        self.assertEqual(cfg["gpu"], {"mode": "auto"})
        inline = self.root / "inline.toml"
        inline.write_text("[components.h3image]\nenv = { H3IMG_STEPS = '6' }\n", encoding="utf-8")
        self.assertFalse(S.write_local_env(inline, "h3image", "H3IMG_TE_DIR", "x"))              # 書くと TOML の重複になる
        self.assertEqual(inline.read_text(encoding="utf-8"), "[components.h3image]\nenv = { H3IMG_STEPS = '6' }\n")

    def test_quotes_in_paths(self):
        self.assertEqual(S.toml_string("C:\\AI\\x"), "'C:\\AI\\x'")
        self.assertEqual(S.toml_string("C:\\Users\\O'Brien\\x"), '"C:\\\\Users\\\\O\'Brien\\\\x"')
        import tomllib
        S.write_local_dir(self.toml, "h3", Path("/home/o'brien/minimax-h3"))
        self.toml.write_text(self.toml.read_text(encoding="utf-8").replace("[components.h3]", "[components.h3]  # メモ"), encoding="utf-8")
        S.write_local_dir(self.toml, "h3", Path("/home/o'brien/h3"))                 # 見出しの後ろにコメントがあっても同じ節
        self.assertTrue(S.write_local_env(self.toml, "h3", "H3_X", "it's"))
        cfg = tomllib.loads(self.toml.read_text(encoding="utf-8"))
        self.assertEqual(cfg["components"]["h3"], {"dir": "/home/o'brien/h3", "env": {"H3_X": "it's"}})

    def test_second_run_keeps_passing_the_shared_encoder(self):
        # 2 回目の setup: 設定に H3IMG_TE_DIR がある → share_h3_te は {} だが、準備には設定の env を重ねて渡す(main と同じ合成)
        touch(self.shared / "config.json")
        S.share_h3_te(self.cfg, self.h3, self.img, self.toml)
        cfg2 = S.load_settings(self.root)
        self.assertEqual(cfg2.component_env("h3image"), {"H3IMG_TE_DIR": str(self.shared.resolve())})
        self.assertEqual(S.share_h3_te(cfg2, self.h3, self.img, self.toml), {})
        merged = {**cfg2.component_env("h3image"), **{}}
        self.ready_cache()
        touch(self.img / ".venv" / "bin" / "python")
        self.assertIsNone(S.plan_existing_h3image(self.img, env=S.h3imgcache.engine_env(cfg2), extra_env=merged))   # 揃っている
        self.assertEqual(S.component_status("h3image", self.img, env=S.h3imgcache.engine_env(cfg2))[1], True)        # まとめも「あり」
        self.assertIn("H3IMG_TE_DIR=", S.h3imgcache.prepare_command(self.img, 3, "linux", merged))
        self.assertIn("$env:H3IMG_TE_DIR='", S.h3imgcache.prepare_command(self.img, 3, "win32", merged))

    def test_configured_but_missing_encoder_is_explained(self):
        S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", "/gone/te")
        cfg2 = S.load_settings(self.root)
        self.assertEqual(S.share_h3_te(cfg2, self.h3, self.img, self.toml), {})
        self.assertIn("H3IMG_TE_DIR(/gone/te)にテキストエンコーダがありません", "\n".join(self.lines))

    def test_share_when_the_video_engine_made_it(self):
        self.assertEqual(S.share_h3_te(self.cfg, self.h3, self.img, self.toml), {})        # 動画のエンジンが作っていない(8〜16GB の級)
        self.assertFalse(self.toml.exists())
        touch(self.shared / "config.json")
        env = S.share_h3_te(self.cfg, self.h3, self.img, self.toml)
        self.assertEqual(env, {"H3IMG_TE_DIR": str(self.shared.resolve())})
        import tomllib
        self.assertEqual(tomllib.loads(self.toml.read_text(encoding="utf-8"))["components"]["h3image"]["env"], env)
        self.assertIn("約 57GB の取得と量子化を省きます", "\n".join(self.lines))
        self.assertEqual(S.share_h3_te(self.cfg, None, self.img, self.toml), {})             # 動画のエンジンが無い

    # ---- テキストエンコーダを 1 つにする(unify_te) ----

    def _cfg(self, toml=None):
        """両方のエンジンがある設定(studio.local.toml に書いた [components.h3image.env] も読む)。"""
        import tomllib
        toml = toml or self.toml
        data = tomllib.loads(toml.read_text(encoding="utf-8")) if toml.is_file() else {}
        comps = {"h3": {"dir": str(self.h3)}, "h3image": {"dir": str(self.img)}}
        env = data.get("components", {}).get("h3image", {}).get("env")
        if env:
            comps["h3image"]["env"] = env
        return Settings({"components": comps}, self.root)

    def _unify(self, cfg=None, total_mib=None):
        self.h3.mkdir(parents=True, exist_ok=True)
        return S.unify_te(cfg or self._cfg(), self.h3, self.img, self.toml, total_mib)

    def _toml_env(self):
        import tomllib
        return tomllib.loads(self.toml.read_text(encoding="utf-8")).get("components", {}).get("h3image", {}).get("env", {})

    def test_unify_1_neither_has_it_builds_in_the_video_engines_place(self):
        target = (self.h3 / "models" / "prequant" / "te_bnb-4bit_prune1").resolve()
        env = self._unify()
        self.assertEqual(env, {"H3IMG_TE_DIR": str(target)})
        self.assertEqual(self._toml_env(), env)
        self.assertIn("1 つにします", "\n".join(self.lines))
        self.assertFalse(target.exists())                                   # 作るのは画像のエンジンの準備
        # 2 回目(作りかけの再実行): 設定の env が準備に渡るので、何も書かず何も言わない
        self.lines.clear()
        self.assertEqual(self._unify(self._cfg()), {})
        self.assertEqual(self.lines, [])

    def test_unify_1_respects_a_place_the_user_chose_and_inline_env(self):
        S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", "/mine/te")
        self.assertEqual(self._unify(self._cfg()), {})
        self.assertEqual(self._toml_env(), {"H3IMG_TE_DIR": "/mine/te"})
        self.assertIn("/mine/te", "\n".join(self.lines))
        inline = self.root / "inline" / "studio.local.toml"
        inline.parent.mkdir()
        inline.write_text("[components.h3image]\nenv = { H3IMG_STEPS = '6' }\n", encoding="utf-8")
        self.assertEqual(S.unify_te(self._cfg(inline), self.h3, self.img, inline), {})
        self.assertIn("書けませんでした", self.lines[-1])

    def test_unify_2_moves_the_image_engines_own_encoder(self):
        touch(self.img / "models" / "te" / "config.json")
        touch(self.img / "models" / "te" / "model-00001.safetensors", "w")
        target = (self.h3 / "models" / "prequant" / "te_bnb-4bit_prune1").resolve()
        env = self._unify()
        self.assertEqual(env, {"H3IMG_TE_DIR": str(target)})
        self.assertEqual(self._toml_env(), env)
        self.assertTrue((target / "config.json").is_file() and (target / "model-00001.safetensors").is_file())
        self.assertFalse((self.img / "models" / "te").exists())
        text = "\n".join(self.lines)
        self.assertIn("移して、1 つにします", text)
        self.assertIn("移しました", text)
        # 動画のエンジンが「できあがり」と見る(shared_te)
        self.assertEqual(S.h3cache.shared_te(self.h3, {}), self.h3 / "models" / "prequant" / "te_bnb-4bit_prune1")

    def test_unify_2_does_not_move_across_filesystems_or_when_busy_or_when_configured(self):
        own = self.img / "models" / "te"
        touch(own / "config.json")
        cfg = self._cfg()
        real_stat = os.stat

        def other_drive(path, *a, **k):               # 画像のエンジンの側だけ別のファイルシステムに見せる
            st = real_stat(path, *a, **k)
            if "minimax-h3-image-server" in str(path):
                return mock.Mock(st_dev=st.st_dev + 1, st_mode=st.st_mode)
            return st
        with mock.patch.object(S.os, "stat", side_effect=other_drive):
            self.assertEqual(self._unify(cfg), {})
        self.assertTrue(own.is_dir())
        self.assertIn("別のドライブ", "\n".join(self.lines))
        self.assertFalse(self.toml.exists())
        self.lines.clear()
        with mock.patch.object(S.os, "replace", side_effect=PermissionError("in use")):             # Windows で使用中
            self.assertEqual(self._unify(), {})
        self.assertTrue((own / "config.json").is_file())
        self.assertIn("移せませんでした", "\n".join(self.lines))
        self.assertFalse(self.toml.exists())
        # 書けない(inline の env)ときは移したあと元に戻す
        inline = self.root / "inline.toml"
        inline.write_text("[components.h3image]\nenv = { H3IMG_STEPS = '6' }\n", encoding="utf-8")
        self.assertEqual(S.unify_te(self._cfg(inline), self.h3, self.img, inline), {})
        self.assertTrue((own / "config.json").is_file())
        self.assertFalse((self.h3 / "models" / "prequant" / "te_bnb-4bit_prune1").exists())
        # H3IMG_TE_DIR を書いている人(場所を決めている)は触らない
        S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", str(own))
        self.assertEqual(self._unify(self._cfg()), {})
        self.assertTrue((own / "config.json").is_file())

    def test_unify_3_only_the_video_engine_has_it(self):
        touch(self.shared / "config.json")
        self.assertEqual(self._unify(), {"H3IMG_TE_DIR": str(self.shared.resolve())})

    def test_unify_4_both_have_their_own_and_nothing_is_deleted(self):
        touch(self.shared / "config.json")
        touch(self.img / "models" / "te" / "config.json")
        self.assertEqual(self._unify(), {})
        self.assertTrue((self.shared / "config.json").is_file() and (self.img / "models" / "te" / "config.json").is_file())
        self.assertFalse(self.toml.exists())
        self.assertIn("1 つずつあります", "\n".join(self.lines))
        # 画像のエンジンが動画のエンジンのものを指しているなら、何も言わない
        self.lines.clear()
        S.write_local_env(self.toml, "h3image", "H3IMG_TE_DIR", str(self.shared.resolve()))
        self.assertEqual(self._unify(self._cfg()), {})
        self.assertEqual(self.lines, [])

    def test_unify_5_outside_the_condition_is_as_before(self):
        # 20GB 未満の PC(32B を使わない): 何も書かない / 画像のエンジンの分を動かさない
        self.assertEqual(self._unify(total_mib=16 * 1024), {})
        self.assertFalse(self.toml.exists())
        touch(self.img / "models" / "te" / "config.json")
        self.assertEqual(self._unify(total_mib=8 * 1024), {})
        self.assertTrue((self.img / "models" / "te" / "config.json").is_file())
        # 20GB 以上なら(GPU が分からない None も)条件に入る
        self.assertEqual(list(self._unify(total_mib=24 * 1024)), ["H3IMG_TE_DIR"])
        # 動画のエンジンのフォルダが無い(取り込まない)
        other = self.root / "noh3"
        self.assertEqual(S.unify_te(self._cfg(), other, self.img, self.toml, None), {})
        # 置き場所が違う / 倉庫
        ext = self.root / "ext"
        ext.mkdir()
        cfg = Settings({"components": {"h3": {"dir": str(self.h3)}, "h3image": {"dir": str(self.img)}},
                        "storage": {"external_dir": str(ext), "placement": {"h3": "external"}}}, self.root)
        self.assertEqual(self._unify(cfg), {})

    def test_keep_the_image_engines_own(self):
        touch(self.shared / "config.json")
        touch(self.img / "models" / "te" / "config.json")
        self.assertEqual(S.share_h3_te(self.cfg, self.h3, self.img, self.toml), {})
        self.assertFalse(self.toml.exists())

    def ready_cache(self):
        touch(self.img / "models" / "cache" / "ckw4a8_adaln_table" / "transformer_adaln_table.safetensors")

    def test_existing_engine_without_text_encoder_is_prepared(self):
        # 「既存を使う」と答えたが、モデルの準備がされていなかった(2026-11-26、Windows の実機)
        self.ready_cache()
        py = touch(self.img / ".venv" / "bin" / "python")
        step = S.plan_existing_h3image(self.img, env={}, plat="linux")
        self.assertEqual(step.argv, [str(py), "scripts/prepare_models.py", "--build-cache", "6"])
        self.assertIn("テキストエンコーダ(約 17GB。作るときに約 57GB を取得)がありません", "\n".join(self.lines))
        S.ask_yes.assert_called_once()

    def test_existing_engine_with_the_shared_text_encoder_needs_nothing(self):
        self.ready_cache()
        touch(self.shared / "config.json")
        self.assertIsNone(S.plan_existing_h3image(self.img, env={}, plat="linux", extra_env={"H3IMG_TE_DIR": str(self.shared)}))
        self.assertIn("  本体のキャッシュ(ステップ数 6): ✓  テキストエンコーダ: ✓", self.lines)
        S.ask_yes.assert_not_called()

    def test_the_build_step_gets_the_shared_text_encoder(self):
        touch(self.shared / "config.json")
        touch(self.img / ".venv" / "Scripts" / "python.exe")
        step = S.plan_existing_h3image(self.img, env={}, plat="win32", extra_env={"H3IMG_TE_DIR": str(self.shared)})
        self.assertEqual(step.env, {"HF_HUB_DISABLE_SYMLINKS": "1", "H3IMG_TE_DIR": str(self.shared)})
        self.assertNotIn("テキストエンコーダ(約 17GB", "\n".join(self.lines))            # 本体のキャッシュだけが足りない


BIG_GPU = ("NVIDIA GeForce RTX 5090", 32607)
SMALL_GPU = ("NVIDIA GeForce RTX 4090", 24564)
NOTHING, ONLY_INT8, ONLY_4BIT = {"int8": False, "w4a8": False}, {"int8": True, "w4a8": False}, {"int8": False, "w4a8": True}
BOTH = {"int8": True, "w4a8": True}


class H3TierDecisionTest(unittest.TestCase):
    """動画のエンジン(h3)に何を入れるか(decide_h3_tier): 新しく入れる人は 4bit だけ(最高画質は聞く、既定は入れない)、int8 のある人には 4bit を足せる。"""

    def decide(self, have, answer=False, **kw):
        ask = mock.Mock(return_value=answer)
        return S.decide_h3_tier(have, ask=ask, **kw), ask

    def test_new_install_asks_once_and_defaults_to_4bit_only(self):
        tier, ask = self.decide(NOTHING, False)
        self.assertEqual(tier, {"int8": False, "w4a8": True, "write_best": False})
        ask.assert_called_once_with(S.H3_BEST_QUESTION, default=False)             # 既定は「入れない」
        tier, ask = self.decide(NOTHING, True)
        self.assertEqual(tier, {"int8": True, "w4a8": True, "write_best": True})    # 最高画質を選んだ: 両方入れ、best を書く

    def test_flags_skip_the_question(self):
        for kw, want in (({"four_bit": True}, {"int8": False, "w4a8": True, "write_best": False}),
                         ({"best": True}, {"int8": True, "w4a8": True, "write_best": True})):
            tier, ask = self.decide(NOTHING, **kw)
            self.assertEqual(tier, want)
            ask.assert_not_called()

    def test_existing_int8_can_get_the_4bit_pair_added(self):
        tier, ask = self.decide(ONLY_INT8, False)
        self.assertEqual(tier, {"int8": True, "w4a8": False, "write_best": False})  # 今までの流れ(int8 を続ける)のまま
        ask.assert_called_once_with(S.H3_ADD_4BIT_QUESTION, default=False)
        self.assertIn("設定の既定が標準の構成", S.H3_ADD_4BIT_QUESTION)              # 既定が変わることを、問いで知らせる
        tier, _ = self.decide(ONLY_INT8, True)
        self.assertEqual(tier, {"int8": True, "w4a8": True, "write_best": False})   # 足すのは既定を標準の構成にしたい人: best は書かない
        tier, ask = self.decide(ONLY_INT8, four_bit=True)
        self.assertEqual((tier["int8"], tier["w4a8"]), (True, True))
        ask.assert_not_called()
        tier, ask = self.decide(ONLY_INT8, best=True)                              # 最高画質を明示: 4bit も入るので、既定が変わらないよう best を書く
        self.assertEqual(tier, {"int8": True, "w4a8": True, "write_best": True})
        ask.assert_not_called()

    def test_nothing_is_asked_when_it_is_already_decided(self):
        for have, want in ((ONLY_4BIT, {"int8": False, "w4a8": True, "write_best": False}),
                           (BOTH, {"int8": True, "w4a8": True, "write_best": False})):
            tier, ask = self.decide(have)
            self.assertEqual(tier, want)
            ask.assert_not_called()

    def test_a_move_reinstalls_what_was_in_the_old_place(self):
        tier, ask = self.decide(NOTHING, prior=ONLY_4BIT)                           # 外付けから内蔵へ: 前に 4bit だけなら 4bit だけ
        self.assertEqual((tier["int8"], tier["w4a8"]), (False, True))
        ask.assert_not_called()
        tier, ask = self.decide(NOTHING, prior=BOTH)
        self.assertEqual((tier["int8"], tier["w4a8"]), (True, True))
        ask.assert_not_called()
        tier, ask = self.decide(NOTHING, False, prior=ONLY_INT8)                    # --yes では「足さない」(取り直す量を増やさない)
        self.assertEqual((tier["int8"], tier["w4a8"]), (True, False))

    def test_eligibility_is_full_edition_with_28gib_and_models(self):
        cfg = Settings({"components": {}}, Path("/nonexistent-root"))
        self.assertTrue(S.h3_tier_eligible(True, False, 32607, cfg))
        self.assertTrue(S.h3_tier_eligible(True, False, 28 * 1024, cfg))
        for args in ((False, False, 32607), (True, True, 32607), (True, False, 28 * 1024 - 1), (True, False, None), (True, False, 0)):
            self.assertFalse(S.h3_tier_eligible(*args, cfg), args)
        lite = Settings({"components": {}, "edition": {"lite": True}}, Path("/nonexistent-root"))
        self.assertFalse(S.h3_tier_eligible(True, False, 32607, lite))

    def test_skip_reason_for_flags_that_do_not_apply(self):
        A = lambda **k: types.SimpleNamespace(**{"h3_4bit": False, "h3_best": False, **k})
        ok = (True, False, 32607, ["h3"])
        self.assertIsNone(S.h3_tier_skip_reason(A(), False, False, None, []))          # フラグなしは言わない
        self.assertIsNone(S.h3_tier_skip_reason(A(h3_best=True), *ok))                 # 効くなら言わない
        self.assertIsNone(S.h3_tier_skip_reason(A(h3_4bit=True), True, False, 28 * 1024 - 1, ["h3"]))      # 28GiB 未満でも効く(軽くて速い(4bit)。tests/test_h3_light.py)
        self.assertIn("VRAM が分かりません", S.h3_tier_skip_reason(A(h3_4bit=True), True, False, None, ["h3"]))
        self.assertIn("ライト版", S.h3_tier_skip_reason(A(h3_4bit=True), True, True, 32607, ["h3"]))
        self.assertIn("--no-models", S.h3_tier_skip_reason(A(h3_best=True), False, False, 32607, ["h3"]))
        self.assertIn("--only に h3", S.h3_tier_skip_reason(A(h3_best=True), True, False, 32607, ["ace"]))
        self.assertIn("--h3-4bit / --h3-best", S.h3_tier_skip_reason(A(h3_4bit=True, h3_best=True), True, False, None, ["h3"]))

    def test_an_unfinished_int8_counts_as_a_best_quality_user(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "models" / "prequant" / "transformer_int8.tmp").mkdir(parents=True)
            self.assertEqual(S.h3_presence(d, {}), ONLY_INT8)
            self.assertFalse(S.h3_presence(d, {"H3_PROFILE": "lite"})["int8"])

    def test_presence_and_the_disk_estimate(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.assertEqual(S.h3_presence(d, {}), NOTHING)
            for f in ("config.json", "meta.json"):
                touch(d / "models" / "prequant" / "transformer_ref_int8" / f)            # 参照用だけでも「int8 を使う人」
            self.assertEqual(S.h3_presence(d, {}), ONLY_INT8)
            for name in S.h3cache.W4A8_CACHES:
                touch(d / "models" / "prequant" / name / "pruned_ck_w4a8_state.safetensors")
            self.assertEqual(S.h3_presence(d, {}), BOTH)
        self.assertIsNone(S.disk_warning(110, True, True, True))
        self.assertIn("110GB", S.disk_warning(100, True, True, True))
        self.assertIn("165GB", S.disk_warning(100, True, True))                            # int8 の見積もり(2026-12-12 に実物で測った)
        self.assertEqual((S.NEED_DISK_GIB, S.NEED_DISK_NO_REF_GIB, S.NEED_DISK_4BIT_GIB), (165, 130, 110))
        self.assertLess(S.NEED_DISK_4BIT_GIB, S.NEED_DISK_NO_REF_GIB)
        # 4bit に最高画質も足す(新規 + --h3-best / 問いに y)は、int8 だけの従来の流れより 4bit と fp16 の VAE の分だけ多い(約 191 → 195、--no-ref 約 159 → 160)
        self.assertEqual((S.NEED_DISK_BEST_GIB, S.NEED_DISK_BEST_NO_REF_GIB), (195, 160))
        self.assertIn("195GB", S.disk_warning(170, True, True, h3_best=True))
        self.assertIn("160GB", S.disk_warning(150, True, False, h3_best=True))
        self.assertIsNone(S.disk_warning(200, True, True, h3_best=True))
        self.assertIn("110GB", S.disk_warning(100, True, True, h3_4bit_only=True, h3_best=True))     # 4bit だけが勝つ(同時には来ない)

    def test_component_steps_skip_the_bf16_transformer_for_the_standard_setup(self):
        steps = S.component_steps("h3", models=True, plat="linux", h3_int8=False)
        self.assertEqual(steps[0].argv, ["bash", "scripts/install.sh"])
        # prepare_lowvram.py は使わない(公式の fp32 の映像 VAE と fp16 の写しを作るため)。小物だけを取る
        self.assertEqual(steps[1].argv[:2], ["venv/bin/python", "-c"])
        self.assertEqual(len(steps[1].argv), 3)
        self.assertNotIn("prepare_lowvram", " ".join(steps[1].argv))
        code = steps[1].argv[2]
        self.assertIn("snapshot_download('MiniMaxAI/MiniMax-H3'", code)
        self.assertIn("'vae/config.json'", code)
        self.assertNotIn("'vae/*'", code)                                       # 公式の fp32 の映像 VAE は取らない
        for need in ("'*.json'", "'audio_vae/*'", "'scheduler/*'", "'tokenizer/*'", "'processor/*'"):
            self.assertIn(need, code)
        self.assertEqual(S.component_steps("h3", models=True, plat="linux")[1].argv, ["venv/bin/python", "scripts/prepare_lowvram.py", "--ref"])   # 今までどおり
        self.assertEqual(len(S.component_steps("h3", models=False, plat="linux", h3_int8=False)), 1)
        win = S.component_steps("h3", models=True, plat="win32", h3_int8=False)
        self.assertEqual((win[1].argv[:2], win[1].env), (["venv\\Scripts\\python.exe", "-c"], {"HF_HUB_DISABLE_SYMLINKS": "1"}))

    def test_status_counts_the_4bit_pair_as_models(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            touch(d / "venv" / "bin" / "python")
            self.assertEqual(S.component_status("h3", d, plat="linux", env={}), (True, False))
            for name in S.h3cache.W4A8_CACHES:
                touch(d / "models" / "prequant" / name / "pruned_ck_w4a8_state.safetensors")
            with mock.patch.dict(os.environ, clear=False):
                for k in [k for k in os.environ if k.startswith("H3_")]:
                    del os.environ[k]
                self.assertEqual(S.component_status("h3", d, plat="linux", env={}), (True, True))

    def test_help_lists_the_new_options(self):
        a = S.parse_args(["--h3-4bit", "--h3-best"])
        self.assertTrue(a.h3_4bit and a.h3_best)
        self.assertFalse(S.parse_args([]).h3_4bit)


class H3TierMainTest(unittest.TestCase):
    """main の流れ(32GB の GPU): 取得も変換もせず、手順の組み立てと問いだけを確かめる(run_step・install_h3_4bit は偽物)。"""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.d = self.root / "minimax-h3"
        touch(self.d / "scripts" / "prepare_lowvram.py")
        self.py = touch(self.d / "venv" / "bin" / "python")
        self.pq = self.d / "models" / "prequant"
        self.lines, self.steps = [], []
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.startswith("H3_")]:
            del os.environ[k]
        self.ask = mock.Mock(return_value=False)
        self.install_4bit = mock.Mock(return_value=True)
        for target, new in (("say", self.lines.append), ("ask_yes", self.ask), ("gpu_info", lambda: BIG_GPU),
                            ("check_prerequisites", mock.Mock(return_value=True)), ("print_summary", mock.Mock()),
                            ("run_step", lambda step, d: self.steps.append((step, d)) or True), ("sweep_h3_leftovers", mock.Mock()),
                            ("python312_env", lambda: {}), ("ensure_uv_on_path", lambda: True), ("offer_shortcut", mock.Mock())):
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(S.lite_setup, "install_h3_4bit", self.install_4bit)
        p.start()
        self.addCleanup(p.stop)
        self.install_high48 = mock.Mock(return_value=True)
        p = mock.patch.object(S.lite_setup, "install_h3_high48", self.install_high48)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(S.h3cache, "file_streaming", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.local = self.root / "studio.local.toml"

    def cache(self, *names, state=False):
        for name in names:
            if state:
                touch(self.pq / name / "pruned_ck_w4a8_state.safetensors")
            else:
                for f in ("config.json", "meta.json"):
                    touch(self.pq / name / f)

    def run_main(self, *argv, present=False):
        """既定は dir を書いた既存のエンジン(existing)。present = components/ に取り込み済み(setup が環境とモデルの準備をする)。"""
        if present:
            engine = self.root / "components" / "minimax-h3"
            engine.parent.mkdir(parents=True, exist_ok=True)
            self.d.rename(engine)
            (engine / ".git").mkdir()
            self.d = engine
            self.pq = engine / "models" / "prequant"
        cfg = Settings({"components": {"h3": ({"repo": "minimax-h3"} if present else {"dir": str(self.d)})}}, self.root)
        self.cfg = cfg
        with mock.patch.object(S, "load_settings", return_value=cfg):
            return S.main(["--only", "h3", *argv])

    def text(self):
        return "\n".join(self.lines)

    def labels(self):
        return [st.label for st, _ in self.steps]

    def test_existing_engine_without_any_cache_gets_4bit_only_by_default(self):
        self.assertEqual(self.run_main(), 0)
        self.ask.assert_called_once_with(S.H3_BEST_QUESTION, default=False)
        self.assertEqual(self.steps, [])                                  # int8 の prepare は流さない(元の 133GB の取得と量子化をしない)
        self.install_4bit.assert_called_once()
        args = self.install_4bit.call_args
        self.assertEqual((args.args[2], args.args[3], args.args[5]), (self.d, self.pq, str(self.py)))
        self.assertIn("動画(h3)に入れるもの: 標準の構成の 4bit", self.text())
        self.assertIn("最高画質の int8 のキャッシュは作りません", self.text())
        self.assertFalse(self.local.exists() and "best" in self.local.read_text())

    def test_choosing_best_quality_builds_int8_adds_4bit_and_writes_best(self):
        self.ask.return_value = True
        self.assertEqual(self.run_main(), 0)
        self.assertEqual([c.args[0] for c in self.ask.call_args_list], [S.H3_BEST_QUESTION, "  いま作りますか?"])
        step = self.steps[0][0]
        self.assertEqual(step.argv, [str(self.py), "scripts/prepare_lowvram.py", "--ref"])
        self.install_4bit.assert_called_once()
        self.assertIn("config = 'best'", self.local.read_text())
        self.assertEqual(S.h3config.saved(self.cfg)["config"], None)       # 書いたのはファイル(メモリの設定はこの実行のあと読み直される)

    def test_best_flag_does_not_overwrite_a_saved_choice(self):
        self.local.write_text("[h3]\nconfig = 'standard'\n", encoding="utf-8")
        cfg = Settings({"components": {"h3": {"dir": str(self.d)}}, "h3": {"config": "standard"}}, self.root)
        with mock.patch.object(S, "load_settings", return_value=cfg):
            self.assertEqual(S.main(["--only", "h3", "--h3-best"]), 0)
        self.assertIn("config = 'standard'", self.local.read_text())
        self.assertNotIn("best", self.local.read_text())

    def test_existing_int8_is_kept_and_the_4bit_pair_can_be_added(self):
        self.cache("transformer_int8", "transformer_ref_int8")
        self.assertEqual(self.run_main(), 0)                              # 既定は「足さない」: 今までの流れのまま、問いが 1 つ増えただけ
        self.ask.assert_called_once_with(S.H3_ADD_4BIT_QUESTION, default=False)
        self.install_4bit.assert_not_called()
        self.assertEqual(self.steps, [])
        self.assertIn("  キャッシュ: 本体 ✓ 参照用 ✓", self.lines)
        self.ask.reset_mock()
        self.ask.return_value = True
        self.assertEqual(self.run_main(), 0)
        self.install_4bit.assert_called_once()
        self.assertFalse(self.local.exists() and "best" in self.local.read_text())      # 既定が標準の構成になるのを選んだ: best は書かない
        self.assertTrue((self.pq / "transformer_int8" / "config.json").is_file())        # int8 は消さない

    def test_h3_4bit_flag_adds_without_asking(self):
        self.cache("transformer_int8", "transformer_ref_int8")
        self.assertEqual(self.run_main("--h3-4bit"), 0)
        self.ask.assert_not_called()
        self.install_4bit.assert_called_once()
        self.assertTrue(self.install_4bit.call_args.kwargs["want_vae"])           # 4bit を入れるときは fp16 の VAE も(標準の構成はそれを読む)

    def test_a_4bit_only_engine_is_not_asked_to_build_int8(self):
        self.cache(*S.h3cache.W4A8_CACHES, state=True)
        self.assertEqual(self.run_main(), 0)
        self.ask.assert_not_called()
        self.assertEqual(self.steps, [])
        self.install_4bit.assert_called_once()                            # できているものは install_h3_4bit が飛ばす
        self.assertNotIn("量子化キャッシュがありません", self.text())

    def test_small_gpu_unknown_gpu_and_no_models_are_unchanged(self):
        self.ask.side_effect = lambda q, default=True: q != S.H3_LIGHT_QUESTION      # 「いま作りますか?」には はい、動画のモデルの問いには Enter(= 今までどおり)
        for gpu, argv in ((lambda: SMALL_GPU, ()), (lambda: None, ()), (lambda: BIG_GPU, ("--no-models",))):
            self.ask.reset_mock()
            self.install_4bit.reset_mock()
            self.steps.clear()
            with mock.patch.object(S, "gpu_info", gpu):
                self.assertEqual(self.run_main(*argv), 0)
            self.install_4bit.assert_not_called()
            self.assertNotIn(S.H3_BEST_QUESTION, [c.args[0] for c in self.ask.call_args_list])
            self.assertNotIn(S.H3_ADD_4BIT_QUESTION, [c.args[0] for c in self.ask.call_args_list])
            if not argv:                                                  # 今までどおり: int8 が無ければ作るか聞いて、prepare --ref
                self.assertEqual(self.steps[0][0].argv[-1], "--ref")

    def test_present_engine_new_install_runs_install_then_prepare_without_the_bf16_transformer(self):
        self.assertEqual(self.run_main(present=True), 0)
        self.assertEqual(self.labels()[0], "h3: 環境の作成(scripts/install)")
        small = self.steps[1][0]
        self.assertEqual(small.argv[1], "-c")                                      # prepare_lowvram.py ではなく、小物だけ
        self.assertNotIn("prepare_lowvram", " ".join(small.argv))
        self.assertEqual(len(self.steps), 2)
        self.install_4bit.assert_called_once()
        self.assertEqual(self.install_4bit.call_args.args[2], self.d)
        self.assertTrue(self.install_4bit.call_args.kwargs["want_vae"])           # int8 の無い人は fp16 の映像 VAE を取る

    def test_present_engine_with_best_runs_the_old_prepare(self):
        self.assertEqual(self.run_main("--h3-best", present=True), 0)
        self.assertEqual(self.steps[1][0].argv[-2:], ["scripts/prepare_lowvram.py", "--ref"])
        self.install_4bit.assert_called_once()
        self.assertTrue(self.install_4bit.call_args.kwargs["want_vae"])           # 最高画質も入れる人にも fp16 の VAE を(非対話で int8 の準備が走らなくても fp32 を取りに行かない)
        self.assertIn("config = 'best'", self.local.read_text())

    def test_no_ref_does_not_apply_to_the_4bit_pair(self):
        self.assertEqual(self.run_main("--no-ref", present=True), 0)
        self.install_4bit.assert_called_once()                            # install_h3_4bit は常に base と ref の両方(w4a8_ready が両方を要る)
        self.assertEqual(self.install_4bit.call_args.args[0], self.cfg)

    def test_a_failed_4bit_install_stops_setup(self):
        self.install_4bit.return_value = False
        self.assertEqual(self.run_main(), 1)

    def test_best_choice_is_written_before_the_4bit_install_so_a_failure_keeps_it(self):
        self.ask.return_value = True
        self.install_4bit.return_value = False
        self.assertEqual(self.run_main(), 1)
        self.assertIn("config = 'best'", self.local.read_text())

    def test_best_flag_is_written_before_the_4bit_install(self):
        self.install_4bit.return_value = False
        self.assertEqual(self.run_main("--h3-best"), 1)
        self.assertIn("config = 'best'", self.local.read_text())

    def test_flags_that_do_not_apply_say_why(self):
        for gpu, argv, word in ((lambda: None, ("--h3-best",), "VRAM が分かりません"),
                                (lambda: BIG_GPU, ("--h3-4bit", "--no-models"), "--no-models")):
            self.lines.clear()
            with mock.patch.object(S, "gpu_info", gpu):
                self.run_main(*argv)
            self.assertIn(word, self.text(), argv)
            self.assertIn("今までの手順(int8)", self.text())
        self.lines.clear()
        self.run_main("--h3-4bit")                                        # 効くときは言わない
        self.assertNotIn("は使いません", self.text())

    def test_without_the_venv_the_4bit_pair_waits_for_the_engine_install(self):
        self.py.unlink()
        self.assertEqual(self.run_main(), 1)                              # 4bit が入っていないので成功扱いにしない
        self.install_4bit.assert_not_called()
        self.assertIn("先にエンジンの install が要ります", self.text())

    def test_the_4bit_step_env_adds_the_symlink_switch_only_on_windows(self):
        cfg = Settings({"components": {}}, Path("/nonexistent-root"))
        self.assertNotIn("HF_HUB_DISABLE_SYMLINKS", S.h3_4bit_step_env(cfg, "linux"))
        self.assertEqual(S.h3_4bit_step_env(cfg, "win32")["HF_HUB_DISABLE_SYMLINKS"], "1")
        with mock.patch.object(S, "storage_step_env", return_value={"HF_HUB_CACHE": "/hub"}):
            self.assertEqual(S.h3_4bit_step_env(cfg, "win32"), {"HF_HUB_DISABLE_SYMLINKS": "1", "HF_HUB_CACHE": "/hub"})

    def test_the_disk_estimate_follows_the_choice(self):
        self.run_main()
        self.assertTrue(S.check_prerequisites.call_args.kwargs["h3_4bit_only"])
        self.cache("transformer_int8")
        self.run_main()
        self.assertFalse(S.check_prerequisites.call_args.kwargs["h3_4bit_only"])
    # ---- --h3-high48(高画質(48GB)の重みを手で足す。既定では入れない・問わない) ----

    def with_gpu(self, mib):
        p = mock.patch.object(S, "gpu_info", lambda: ("NVIDIA RTX PRO 6000", mib))
        p.start()
        self.addCleanup(p.stop)

    def test_high48_is_not_run_or_asked_without_the_flag(self):
        self.with_gpu(96 * 1024)
        self.cache(*S.h3cache.W4A8_CACHES, state=True)
        self.assertEqual(self.run_main(), 0)
        self.install_high48.assert_not_called()
        self.ask.assert_not_called()
        self.assertNotIn("--h3-high48", self.text())

    def test_high48_flag_with_4bit_installed_runs_after_the_4bit_step_without_asking(self):
        self.with_gpu(96 * 1024)
        self.cache(*S.h3cache.W4A8_CACHES, state=True)
        order = []
        self.install_4bit.side_effect = lambda *a, **k: order.append("4bit") or True
        self.install_high48.side_effect = lambda *a, **k: order.append("high48") or True
        self.assertEqual(self.run_main("--h3-high48"), 0)
        self.assertEqual(order, ["4bit", "high48"])
        self.ask.assert_not_called()
        a = self.install_high48.call_args.args
        self.assertEqual((a[2], a[3], a[5]), (self.d, self.pq, str(self.py)))

    def test_high48_flag_without_4bit_stops_and_says_to_add_it_first(self):
        self.with_gpu(96 * 1024)
        self.assertEqual(self.run_main("--h3-high48"), 1)
        self.assertIn("先に", self.text())
        self.assertIn("--h3-4bit", self.text())
        self.install_high48.assert_not_called()
        self.install_4bit.assert_not_called()

    def test_high48_flag_with_h3_4bit_installs_both_in_the_same_run(self):
        self.with_gpu(96 * 1024)
        self.assertEqual(self.run_main("--h3-4bit", "--h3-high48"), 0)
        self.install_4bit.assert_called_once()
        self.install_high48.assert_called_once()

    def test_high48_failure_fails_the_run(self):
        self.with_gpu(96 * 1024)
        self.cache(*S.h3cache.W4A8_CACHES, state=True)
        self.install_high48.return_value = False
        self.assertEqual(self.run_main("--h3-high48"), 1)

    def test_high48_flag_on_a_small_gpu_says_why_and_skips(self):
        self.cache(*S.h3cache.W4A8_CACHES, state=True)          # 既定の BIG_GPU は 32GiB(44GiB 未満)
        self.assertEqual(self.run_main("--h3-high48"), 0)
        self.assertIn("--h3-high48 は使いません", self.text())
        self.assertIn("44GiB", self.text())
        self.install_high48.assert_not_called()



class DecideLiteTest(unittest.TestCase):
    """更新の setup(setup.bat / --no-models)で、入っているフル版がライト版に変わらない。ライト版 → フル版に戻す条件。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lines = []
        self.ask = mock.Mock(return_value=True)
        for target, new in (("say", self.lines.append), ("ask_yes", self.ask), ("gpu_info", lambda: (None, 8192))):
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)

    def install(self, *names):
        for n in names:
            d = self.root / "engines" / n
            (d / ".git").mkdir(parents=True)
            (d / ".venv").mkdir()

    def cfg(self, edition=None):
        comps = {n: {"dir": str(self.root / "engines" / n)} for n in ("h3image", "ace")}
        return Settings({"components": comps, **({"edition": edition} if edition else {})}, self.root)

    def args(self, *argv):
        return S.parse_args(list(argv))

    def decide(self, *argv, edition=None):
        with mock.patch.object(S.lite_setup, "recommend", return_value=("lite", "VRAM 8.0GB")):
            return S.decide_lite(self.args(*argv), self.cfg(edition))

    def test_installed_full_engines_are_not_turned_into_lite_by_a_question(self):
        self.install("h3image", "ace")
        self.assertFalse(self.decide())
        self.ask.assert_not_called()
        self.assertIn("フル版のまま続けます", "\n".join(self.lines))

    def test_only_one_or_none_installed_still_asks(self):
        for have in ((), ("h3image",), ("ace",)):
            self.ask.reset_mock()
            for n in ("h3image", "ace"):
                shutil.rmtree(self.root / "engines" / n, ignore_errors=True)
            self.install(*have)
            self.assertTrue(self.decide(), have)
            self.ask.assert_called_once()

    def test_marker_and_explicit_flags_are_unchanged(self):
        self.install("h3image", "ace")
        self.assertTrue(self.decide(edition={"lite": True}))          # ライト版として設定済み: 今までどおりライト
        self.assertTrue(self.decide("--lite"))                        # 明示の切り替えは効く
        self.assertFalse(self.decide("--full"))
        self.ask.assert_not_called()

    def test_back_to_full_conditions(self):
        (self.root / "LITE").touch()
        local = self.root / "studio.local.toml"
        local.write_text("[edition]\nlite = true\nimage = 'sdcpp'\nmusic = 'acecpp'\n", encoding="utf-8")
        cfg = self.cfg({"lite": True})
        tools_called = []
        with mock.patch.object(S.lite_setup, "finish_full", lambda *a, **k: tools_called.append((a, k)) or []):
            self.assertFalse(S.back_to_full(cfg, local, self.args(), True))                      # --full も --only も無い
            self.assertFalse(S.back_to_full(cfg, local, self.args("--only", "h3image"), True))   # 片方だけ
            self.assertFalse(S.back_to_full(cfg, local, self.args("--full"), True))              # エンジンが入っていない
            self.assertIn("ライト版のままです", "\n".join(self.lines))
            self.install("h3image", "ace")
            self.assertFalse(S.back_to_full(cfg, local, self.args("--full", "--no-models"), False))   # 重みを取らない実行
            self.assertEqual(tools_called, [])
            self.assertTrue(S.back_to_full(cfg, local, self.args("--full"), True))
            self.assertTrue(S.back_to_full(cfg, local, self.args("--only", "h3image,ace"), True))
            self.assertEqual(len(tools_called), 2)
            self.assertEqual([k["h3"] for _, k in tools_called], [True, False])     # --full は動画も戻す。--only h3image,ace は画像・音楽だけ
            self.assertEqual(tools_called[0][0][1], local)                          # 渡された studio.local.toml を使う

    def test_full_run_on_a_lite_checkout_reads_the_settings_as_full_in_memory_only(self):
        local = self.root / "studio.local.toml"
        text = "[edition]\nlite = true\nimage = 'sdcpp'\nmusic = 'acecpp'\n\n[components.h3.env]\nH3_PROFILE = 'lite'\nH3_OTHER = '1'\n"
        local.write_text(text, encoding="utf-8")
        (self.root / "LITE").touch()
        cfg = self.cfg({"lite": True, "image": "sdcpp", "music": "acecpp"})
        cfg.components.setdefault("h3", {})["env"] = {"H3_PROFILE": "lite", "H3_OTHER": "1"}
        S.as_full_for_this_run(cfg)
        self.assertFalse(S.edition.is_lite(cfg))                                    # 目印があっても、この実行の間はフル版
        self.assertEqual((S.edition.engine("image", cfg), S.edition.engine("music", cfg)), ("h3image", "ace"))
        self.assertEqual(cfg.component_env("h3"), {"H3_OTHER": "1"})                # ライト版の級だけ外す
        self.assertEqual(local.read_text(encoding="utf-8"), text)                   # ファイルは変えない
        self.assertTrue((self.root / "LITE").exists())
        own = self.cfg({"image": "h3image"})
        own.components.setdefault("h3", {})["env"] = {"H3_PROFILE": "32gb"}
        S.as_full_for_this_run(own)
        self.assertEqual((own.edition.get("image"), own.component_env("h3")), ("h3image", {"H3_PROFILE": "32gb"}))   # 利用者の値は残す

    def test_finish_full_without_h3_keeps_the_lite_video_profile(self):
        local = self.root / "studio.local.toml"
        tools = types.SimpleNamespace(say=self.lines.append, write_local_env=S.write_local_env)
        cfg = self.cfg()
        S.lite_setup.finish(cfg, local, tools)
        S.lite_setup.finish_full(cfg, local, tools, h3=False)
        text = local.read_text(encoding="utf-8")
        self.assertIn("H3_PROFILE = 'lite'", text)
        self.assertNotIn("sdcpp", text)
        self.assertIn("ライト版の構成(H3_PROFILE = 'lite')のままです", "\n".join(self.lines))

    def test_finish_full_removes_what_setups_own_write_local_env_wrote(self):
        local = self.root / "studio.local.toml"
        tools = types.SimpleNamespace(say=self.lines.append, write_local_env=S.write_local_env)
        cfg = self.cfg()
        S.lite_setup.finish(cfg, local, tools)
        self.assertIn("H3_PROFILE = 'lite'", local.read_text(encoding="utf-8"))
        S.lite_setup.finish_full(cfg, local, tools)
        self.assertNotIn("H3_PROFILE", local.read_text(encoding="utf-8"))
        self.assertFalse((self.root / "LITE").exists())
        import tomllib
        data = tomllib.loads(local.read_text(encoding="utf-8"))
        self.assertEqual(data["edition"], {"lite": False})


class ConfirmFullFromLiteTest(unittest.TestCase):
    """ライト版の PC で setup --full を実行したとき、取得する前に量を見せて聞く。"""

    MISSING = {"h3image": (False, False), "ace": (False, False), "int8_missing": True}
    HAVE = {"h3image": (True, True), "ace": (True, True), "int8_missing": False}
    GIB = 1024

    def setUp(self):
        self.lines = []
        self.ask = mock.Mock(return_value=False)
        for target, new in (("say", self.lines.append), ("ask_yes", self.ask)):
            p = mock.patch.object(S, target, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(S, "ASSUME_YES", False)
        p.start()
        self.addCleanup(p.stop)
        self.tty = mock.patch.object(S.sys, "stdin", mock.Mock(isatty=lambda: True))
        self.tty.start()
        self.addCleanup(self.tty.stop)

    def text(self):
        return "\n".join(self.lines)

    def names(self, plan):
        return [p[0] for p in plan["pieces"]]

    def test_nothing_missing_reuses_without_asking(self):
        plan = S.plan_full_fetch(self.HAVE, 8 * self.GIB)
        self.assertEqual(plan["pieces"], [])
        self.assertTrue(S.confirm_full_from_lite(plan, 8 * self.GIB, 500))
        self.ask.assert_not_called()
        self.assertIn("再利用します", self.text())

    def test_only_image_music_missing(self):
        plan = S.plan_full_fetch({"h3image": (True, False), "ace": (True, True), "int8_missing": False}, 8 * self.GIB)
        self.assertEqual(self.names(plan), ["MiniMax-H3-Image(画像)"])
        self.assertEqual((plan["download"], plan["disk"]), (123, 32))      # 31.5 の四捨五入(Python の round は偶数丸めで 32)
        self.assertTrue(plan["image_music"])

    def test_only_video_missing_on_a_small_pc(self):
        plan = S.plan_full_fetch({**self.HAVE, "int8_missing": True}, 8 * self.GIB)
        self.assertEqual(self.names(plan), ["MiniMax-H3(動画)の int8"])
        self.assertEqual((plan["download"], plan["disk"]), (152, 88))
        self.assertFalse(plan["image_music"])
        S.confirm_full_from_lite(plan, 8 * self.GIB, 500)
        self.assertNotIn("setup --only h3image,ace", self.text())          # 画像・音楽が足りないときだけ

    def test_no_ref_figures(self):
        plan = S.plan_full_fetch({**self.HAVE, "int8_missing": True}, 8 * self.GIB, no_ref=True)
        self.assertEqual((plan["download"], plan["disk"]), (85, 56))

    def test_a_28gib_pc_does_not_list_video(self):
        for mib in (28 * self.GIB, 96 * self.GIB):
            plan = S.plan_full_fetch(self.MISSING, mib)
            self.assertEqual([n for n in self.names(plan) if "環境" not in n], ["MiniMax-H3-Image(画像)", "ACE-Step(音楽)"])
        self.assertEqual(S.plan_full_fetch({**self.HAVE, "int8_missing": True}, 96 * self.GIB)["pieces"], [])

    def test_totals_are_sums_of_the_constants(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        f, e = S.FULL_FETCH_GB, S.FULL_ENV_GB
        self.assertEqual(plan["download"], round(f["image"][0] + f["music"][0] + f["video"][0]))     # Python の環境の取得は測っていないので入れない
        self.assertEqual(plan["download"], 290)                                                      # setup.py の冒頭の実測「int8 約 290GB」と同じ
        self.assertEqual([p[1] for p in plan["pieces"] if p[0].startswith("Python")], [None, None])
        self.assertTrue(plan["video"])
        self.assertEqual(plan["disk"], round(f["image"][1] + f["music"][1] + f["video"][1] + e["h3image"] + e["ace"]))
        self.assertEqual(len(plan["pieces"]), 5)            # 画像・音楽・動画 + Python の環境 2 つ

    def test_only_limits_the_pieces(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB, only={"h3image", "ace"})
        self.assertEqual(len(plan["pieces"]), 4)

    def test_declined_by_default_and_accepted_on_yes(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        self.assertIs(S.confirm_full_from_lite(plan, 8 * self.GIB, 500), False)     # いいえ = False(None ではない。setup は 0 で終わる)
        self.assertEqual(self.ask.call_args.kwargs.get("default"), False)           # Enter = いいえ
        self.assertIn("何も変えていません", self.text())
        self.ask.return_value = True
        self.assertTrue(S.confirm_full_from_lite(plan, 8 * self.GIB, 500))
        self.assertIn("152GB", self.text())
        self.assertIn("取得 約 123GB、残るのは約 31.5GB", self.text())
        self.assertIn("取得 約 15GB、残るのは約 15.3GB", self.text())
        self.assertIn("Python の環境(h3image): ディスクに約 5.2GB", self.text())      # 環境は残る量だけ(取得の量は測っていない)
        self.assertIn("合計: モデルの取得 約 290GB、ディスクに残るのは約 149GB", self.text())
        self.assertIn("動画の int8 は数時間かかります", self.text())

    def test_hours_note_only_when_video_is_fetched(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB, only={"h3image", "ace"})
        self.assertFalse(plan["video"])
        S.confirm_full_from_lite(plan, 8 * self.GIB, 500)
        self.assertNotIn("数時間", self.text())

    def test_yes_flag_proceeds_without_asking(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        with mock.patch.object(S, "ASSUME_YES", True):
            self.assertTrue(S.confirm_full_from_lite(plan, 8 * self.GIB, 500))
        self.ask.assert_not_called()
        self.assertIn("合計", self.text())

    def test_non_tty_does_not_proceed_and_mentions_yes(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        with mock.patch.object(S.sys, "stdin", mock.Mock(isatty=lambda: False)):
            self.assertIsNone(S.confirm_full_from_lite(plan, 8 * self.GIB, 500))    # 確認できなかった = None(setup は 1 で終わる)
        self.ask.assert_not_called()
        self.assertIn("始めませんでした", self.text())
        self.assertIn("--yes", self.text())

    def test_small_vram_warning(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        S.confirm_full_from_lite(plan, 8 * self.GIB, 500)
        self.assertIn("VRAM 12GB 以上を推奨", self.text())
        self.assertIn("VRAM 8.0GB", self.text())
        self.lines.clear()
        S.confirm_full_from_lite(S.plan_full_fetch(self.MISSING, 24 * self.GIB), 24 * self.GIB, 500)
        self.assertNotIn("VRAM 12GB 以上を推奨", self.text())

    def test_free_space_line_and_shortage(self):
        plan = S.plan_full_fetch(self.MISSING, 8 * self.GIB)
        S.confirm_full_from_lite(plan, 8 * self.GIB, 400)
        self.assertIn("いまの空き 約 400GB", self.text())
        self.assertNotIn("空きが足りません", self.text())
        self.lines.clear()
        S.confirm_full_from_lite(plan, 8 * self.GIB, plan["disk"] + S.FULL_TRANSIENT_GB - 1)
        self.assertIn("空きが足りません", self.text())

    def test_alternative_line_when_image_music_missing(self):
        S.confirm_full_from_lite(S.plan_full_fetch(self.MISSING, 8 * self.GIB), 8 * self.GIB, 500)
        self.assertIn("setup --only h3image,ace(動画はライト版の構成のまま)", self.text())

    # ---- _main: 断ったら何も走らない ----

    def run_main(self, *argv, answer=False):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            cfg = Settings({"edition": {"lite": True}, "components": {n: {"dir": str(root / n)} for n in ("h3", "h3image", "ace")}}, root)
            self.ask.return_value = answer
            run_step, clone = mock.Mock(return_value=True), mock.Mock(return_value=True)
            with mock.patch.object(S, "load_settings", return_value=cfg), mock.patch.object(S, "gpu_info", return_value=(None, 8192)), \
                    mock.patch.object(S, "check_prerequisites", return_value=False), mock.patch.object(S, "run_step", run_step), \
                    mock.patch.object(S, "git_clone", clone), mock.patch.object(S, "print_summary"):
                rc = S.main(["--full", *argv])
        return rc, run_step, clone

    def test_main_declined_runs_nothing(self):
        rc, run_step, clone = self.run_main()
        self.assertEqual(rc, 0)                 # 利用者の「いいえ」は失敗ではない
        run_step.assert_not_called()
        clone.assert_not_called()
        self.assertEqual(self.ask.call_args.args[0], "フル版に戻して、上を取得しますか?")
        self.assertIn("ライト版のまま", self.text())

    def test_main_no_models_does_not_ask(self):
        rc, _, _ = self.run_main("--no-models")
        self.assertNotIn("フル版に戻して、上を取得しますか?", [c.args[0] for c in self.ask.call_args_list])
        self.assertNotIn("取得します", self.text())

    def test_main_accepted_goes_on(self):
        rc, _, _ = self.run_main(answer=True)
        self.assertEqual(rc, 1)          # 次の check_prerequisites(モックで False)で止まる = 確認を通り抜けた
        self.assertIn("足りないものを入れてから", self.text())
