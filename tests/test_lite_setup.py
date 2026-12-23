# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from studio import h3config, lite_setup


class RecommendTest(unittest.TestCase):
    def test_small_pc_gets_lite(self):
        self.assertEqual(lite_setup.recommend(8192, 16, 300)[0], "lite")        # VRAM 8GB
        self.assertEqual(lite_setup.recommend(24576, 16, 300)[0], "lite")       # RAM 16GB
        self.assertEqual(lite_setup.recommend(24576, 64, 120)[0], "lite")       # 空き 120GB(28GiB 未満は int8 の流れで 165 要る)
        self.assertEqual(lite_setup.recommend(24576, 64, 164)[0], "lite")
        self.assertEqual(lite_setup.recommend(24576, 64, 165)[0], "full")
        self.assertEqual(lite_setup.recommend(32768, 64, 109)[0], "lite")       # 28GiB 以上は 4bit だけの 110
        self.assertEqual(lite_setup.recommend(32768, 64, 110)[0], "full")
        self.assertEqual(lite_setup.recommend(None, 64, 120)[0], "lite")        # GPU 不明は int8 の流れ(165)
        self.assertEqual(lite_setup.recommend(24576, 64, 300)[0], "full")
        self.assertEqual(lite_setup.recommend(None, None, None)[0], "full")     # 分からなければフル(聞くのは呼び出し側)
        self.assertIn("VRAM", lite_setup.recommend(6144, 64, 300)[1])

    def test_hf_url_and_files(self):
        self.assertEqual(lite_setup.hf_url(lite_setup.H3_VAE),
                         "https://huggingface.co/unsloth/MiniMax-H3-GGUF/resolve/babc040eff0084465460ead58fdb8ec44296f8dd/vae/minimax_h3_video_vae_fp16.safetensors")
        self.assertEqual({f.dest.split("/")[1] for f in lite_setup.SDCPP_FILES}, {"diffusion_models", "text_encoders", "vae"})
        self.assertEqual(len(lite_setup.ACECPP_FILES), 4)


class TomlSectionTest(unittest.TestCase):
    def test_write_section_adds_and_replaces(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "studio.local.toml"
            p.write_text("[components.h3]\ndir = '/x'\n", encoding="utf-8")
            lite_setup.write_toml_section(p, "edition", {"lite": True, "image": "sdcpp"})
            text = p.read_text(encoding="utf-8")
            self.assertIn("[edition]\nlite = true\nimage = 'sdcpp'\n", text)
            self.assertTrue(text.startswith("[components.h3]\ndir = '/x'\n"))
            lite_setup.write_toml_section(p, "edition", {"lite": False})
            text = p.read_text(encoding="utf-8")
            self.assertIn("lite = false", text)
            self.assertNotIn("lite = true", text)
            self.assertIn("image = 'sdcpp'", text)       # 触っていないキーは残る
            import tomllib
            self.assertEqual(tomllib.loads(text)["edition"], {"lite": False, "image": "sdcpp"})


class WindowsBinariesTest(unittest.TestCase):
    def test_extract_binaries_flattens_and_filters(self):
        import zipfile

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            archive = d / "x.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("sd-master/sd-server.exe", b"exe")
                z.writestr("sd-master/ggml-cuda.dll", b"dll")
                z.writestr("nvidia/cublas/bin/cublas64_13.dll", b"dll13")
                z.writestr("sd-master/README.md", b"doc")
                z.writestr("sd-master/sub/", b"")
            got = lite_setup.extract_binaries(archive, d / "bin")
            self.assertEqual(sorted(got), ["cublas64_13.dll", "ggml-cuda.dll", "sd-server.exe"])
            self.assertEqual((d / "bin" / "cublas64_13.dll").read_bytes(), b"dll13")
            self.assertFalse((d / "bin" / "README.md").exists())
            self.assertEqual(lite_setup.extract_binaries(archive, d / "bin2", suffixes=(".dll",), keep=("ggml-cuda.dll",)), ["ggml-cuda.dll"])

    def test_windows_sources_are_pinned(self):
        self.assertTrue(all(lite_setup.SDCPP_WIN_TAG in u for u in lite_setup.SDCPP_WIN_ZIPS))
        self.assertEqual(lite_setup.SDCPP_WIN_ZIPS[0].rsplit("/", 1)[1], "sd-master-b3319c0-bin-win-cuda12-x64.zip")   # 上流の実際の名前
        self.assertIn("ace-server.exe", lite_setup.ACECPP_WIN_FILES)
        self.assertTrue(all(u.endswith("win_amd64.whl") for u in lite_setup.CUDA13_WHEELS))


class BuildStepsTest(unittest.TestCase):
    def test_skips_when_binary_exists(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "bin").mkdir()
            (d / "bin" / "sd-server").write_text("")
            tools = types.SimpleNamespace(Step=lambda label, argv, cwd=".", env=None: (label, argv))
            self.assertEqual(lite_setup.cpp_build_steps("sdcpp", d, lite_setup.SDCPP_URL, ["sd-server"], ["-DSD_CUDA=ON"], tools), [])


class W4A8InstallTest(unittest.TestCase):
    """Kijai の W4A8 の取得と変換の手順(install_w4a8_caches / install_h3_4bit / install_h3_lite)。取得も変換もしない(fetch と run_step は偽物)。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name) / "minimax-h3"
        (self.d / "scripts").mkdir(parents=True)
        self.steps, self.lines, self.fetched = [], [], []
        self.fail_on = None

        def run_step(step, comp_dir):
            self.steps.append((step, comp_dir))
            return step.label != self.fail_on
        self.tools = types.SimpleNamespace(
            say=self.lines.append, run_step=run_step, download=mock.Mock(),
            Step=lambda label, argv, cwd=".", env=None: types.SimpleNamespace(label=label, argv=argv, cwd=cwd, env=env or {}))

        def fake_fetch(dl, comp_dir, tools, label):
            self.fetched.append(dl.file)
            p = comp_dir / dl.dest
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
            return p
        p = mock.patch.object(lite_setup, "fetch", side_effect=fake_fetch)
        p.start()
        self.addCleanup(p.stop)
        self.pq = self.d / "models" / "prequant"
        self.py = lite_setup.h3_python(self.d)

    def converts(self):
        return [st for st, _ in self.steps if "convert_kijai_w4a8" in " ".join(st.argv)]

    def test_both_caches_are_fetched_converted_and_the_source_removed(self):
        self.assertTrue(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools, True, {"HF_HUB_CACHE": "/hub"}))
        self.assertEqual(self.fetched, [lite_setup.H3_BASE.file, lite_setup.H3_REF.file])
        base, ref = self.converts()
        self.assertEqual(base.argv[:2], [self.py, "scripts/convert_kijai_w4a8.py"])
        self.assertEqual(base.argv[base.argv.index("--dst") + 1], str(self.pq / "transformer_base_pruned_ck_w4a8"))
        self.assertEqual(ref.argv[ref.argv.index("--dst") + 1], str(self.pq / "transformer_ref_pruned_ck_w4a8"))
        self.assertEqual(base.argv[base.argv.index("--source-revision") + 1], lite_setup.KIJAI_REV)
        self.assertEqual(base.env, {"HF_HUB_CACHE": "/hub"})
        self.assertFalse((self.d / lite_setup.H3_BASE.dest).exists())       # 変換したら元を消す
        self.assertFalse((self.d / lite_setup.H3_REF.dest).exists())

    def test_finished_caches_are_skipped_and_want_ref_false_skips_the_ref(self):
        out = self.pq / "transformer_base_pruned_ck_w4a8" / "pruned_ck_w4a8_state.safetensors"
        out.parent.mkdir(parents=True)
        out.write_bytes(b"x")
        (out.parent / "config.json").write_text("{}")
        self.assertTrue(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools, True))
        self.assertEqual(self.fetched, [lite_setup.H3_REF.file])
        self.assertIn("  transformer_base_pruned_ck_w4a8: あります", self.lines)
        self.fetched.clear()
        self.steps.clear()
        shutil.rmtree(self.pq)
        self.assertTrue(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools, False))     # ライト版の --no-ref
        self.assertEqual(self.fetched, [lite_setup.H3_BASE.file])

    def test_a_failed_conversion_stops_and_keeps_the_source(self):
        self.fail_on = "h3: transformer_base_pruned_ck_w4a8 に変換(scripts/convert_kijai_w4a8.py)"
        self.assertFalse(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools))
        self.assertEqual(len(self.converts()), 1)
        self.assertTrue((self.d / lite_setup.H3_BASE.dest).exists())

    def test_a_state_without_config_json_is_converted_again(self):
        """変換は state → config.json の順に書く。間で落ちた state だけのものは「あります」にしない(VAE も同じ)。"""
        out = self.pq / "transformer_base_pruned_ck_w4a8" / "pruned_ck_w4a8_state.safetensors"
        out.parent.mkdir(parents=True)
        out.write_bytes(b"x")
        self.assertTrue(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools, False))
        self.assertEqual(self.fetched, [lite_setup.H3_BASE.file])
        self.assertEqual(len(self.converts()), 1)
        (out.parent / "config.json").write_text("{}")
        self.steps.clear()
        self.fetched.clear()
        self.assertTrue(lite_setup.install_w4a8_caches(self.d, self.py, self.pq, self.tools, False))
        self.assertEqual((self.steps, self.fetched), ([], []))
        vae = self.d / "models" / "vae_fp16" / "diffusion_pytorch_model.safetensors"
        vae.parent.mkdir(parents=True)
        vae.write_bytes(b"x")
        self.assertTrue(lite_setup.install_fp16_vae(self.d, self.py, self.tools))
        self.assertEqual(len(self.steps), 1)                                   # config.json が無いので作り直す

    def test_install_h3_4bit_converts_both_and_prefetches_the_looks(self):
        (self.d / "scripts" / "convert_kijai_w4a8.py").write_text("")
        (self.d / "models" / "kijai").mkdir(parents=True)
        self.assertTrue(lite_setup.install_h3_4bit(None, self.tools, self.d, self.pq, {"X": "1"}, "/venv/bin/python"))
        base, ref, extras = [st for st, _ in self.steps]
        self.assertEqual((base.argv[0], ref.argv[0], extras.argv[:2]), ("/venv/bin/python", "/venv/bin/python", ["/venv/bin/python", "-c"]))
        self.assertEqual(extras.env, {"X": "1"})
        for name in h3config.LOOK_FILES.values():                              # くっきり(8step)もやわらか(4step)も
            self.assertIn(name, extras.argv[2])
        self.assertIn(lite_setup.H3_STANDARD_LORAS[2], extras.argv[2])          # 文章から動画・最初と最後の画の 4step
        self.assertIn("multimodalart/MiniMax-H3-Pruned", extras.argv[2])
        self.assertNotIn("Qwen3-VL-4B", extras.argv[2])                          # 4B + 投影のテキストエンコーダは w4a8 の級で使わない
        self.assertFalse((self.d / "models" / "kijai").exists())
        self.assertEqual(lite_setup.H3_STANDARD_LORAS[0], h3config.LOOK_FILES["crisp"])

    def test_install_h3_4bit_with_want_vae_converts_the_fp16_vae_after_the_caches(self):
        """標準の構成の 4bit だけ(int8 の無い人): 4bit の 2 つ → fp16 の映像 VAE の取得と変換 → LoRA、元(kijai / unsloth)を消す。"""
        for f in ("convert_kijai_w4a8.py", "convert_comfy_vae_fp16.py"):
            (self.d / "scripts" / f).write_text("")
        (self.d / "models" / "unsloth").mkdir(parents=True)
        self.assertTrue(lite_setup.install_h3_4bit(None, self.tools, self.d, self.pq, {"X": "1"}, "/venv/bin/python", want_vae=True))
        self.assertEqual([st.label for st, _ in self.steps],
                         ["h3: transformer_base_pruned_ck_w4a8 に変換(scripts/convert_kijai_w4a8.py)",
                          "h3: transformer_ref_pruned_ck_w4a8 に変換(scripts/convert_kijai_w4a8.py)",
                          "h3: 映像 VAE を diffusers 形式に変換(scripts/convert_comfy_vae_fp16.py)",
                          "h3: pruned の設定と turbo LoRA を取得"])
        vae = self.steps[2][0]
        self.assertEqual(vae.env, {"X": "1"})
        self.assertEqual(vae.argv[vae.argv.index("--dst") + 1], str(self.d / "models" / "vae_fp16"))
        self.assertIn(lite_setup.H3_VAE.file, self.fetched)
        self.assertFalse((self.d / lite_setup.H3_VAE.dest).exists())            # 変換したら元を消す
        self.assertFalse((self.d / "models" / "unsloth").exists())

    def test_install_h3_4bit_without_want_vae_never_touches_the_vae(self):
        (self.d / "scripts" / "convert_kijai_w4a8.py").write_text("")
        self.assertTrue(lite_setup.install_h3_4bit(None, self.tools, self.d, self.pq, None, "/venv/bin/python"))
        self.assertNotIn(lite_setup.H3_VAE.file, self.fetched)
        self.assertFalse(any("convert_comfy_vae_fp16" in " ".join(st.argv) for st, _ in self.steps))

    def test_install_h3_4bit_with_want_vae_needs_the_vae_convert_script(self):
        (self.d / "scripts" / "convert_kijai_w4a8.py").write_text("")
        self.assertFalse(lite_setup.install_h3_4bit(None, self.tools, self.d, self.pq, None, "/venv/bin/python", want_vae=True))
        self.assertEqual(self.steps, [])
        self.assertIn("convert_comfy_vae_fp16.py がありません", "\n".join(self.lines))

    def test_install_fp16_vae_skips_a_finished_one_and_stops_on_a_failed_conversion(self):
        out = self.d / "models" / "vae_fp16" / "diffusion_pytorch_model.safetensors"
        out.parent.mkdir(parents=True)
        out.write_bytes(b"x")
        (out.parent / "config.json").write_text("{}")
        self.assertTrue(lite_setup.install_fp16_vae(self.d, self.py, self.tools))
        self.assertEqual((self.steps, self.fetched), ([], []))
        out.unlink()
        self.fail_on = "h3: 映像 VAE を diffusers 形式に変換(scripts/convert_comfy_vae_fp16.py)"
        self.assertFalse(lite_setup.install_fp16_vae(self.d, self.py, self.tools))
        self.assertTrue((self.d / lite_setup.H3_VAE.dest).exists())             # 失敗したら元を残す

    def test_the_small_files_code_skips_the_fp32_video_vae(self):
        code = lite_setup.h3_4bit_small_code()
        self.assertEqual(lite_setup.H3_4BIT_SMALL_PATTERNS, lite_setup.H3_SMALL["MiniMaxAI/MiniMax-H3"])    # ライト版と同じ小物
        self.assertIn("'vae/config.json'", code)
        self.assertNotIn("'vae/*'", code)
        self.assertNotIn("Qwen", code)                                          # 投影のテキストエンコーダは取らない
        ns = {}
        with mock.patch("huggingface_hub.snapshot_download") as snap:
            exec(code, ns)
        snap.assert_called_once_with("MiniMaxAI/MiniMax-H3", allow_patterns=list(lite_setup.H3_4BIT_SMALL_PATTERNS))

    def test_install_h3_4bit_needs_the_convert_script(self):
        self.assertFalse(lite_setup.install_h3_4bit(None, self.tools, self.d, self.pq))
        self.assertEqual(self.steps, [])
        self.assertIn("convert_kijai_w4a8.py がありません", "\n".join(self.lines))

    def test_the_lite_install_keeps_its_steps(self):
        """共通の部品に切り出しても、ライト版の手順(小物 → base → ref → VAE の変換 → 元を消す)は変わらない。"""
        with mock.patch("huggingface_hub.hf_hub_download"), mock.patch("huggingface_hub.snapshot_download"):
            self.assertTrue(lite_setup.install_h3_lite(types.SimpleNamespace(component_dir=lambda n: self.d), self.tools, True))
        self.assertEqual([st.label for st, _ in self.steps],
                         ["h3: transformer_base_pruned_ck_w4a8 に変換(scripts/convert_kijai_w4a8.py)",
                          "h3: transformer_ref_pruned_ck_w4a8 に変換(scripts/convert_kijai_w4a8.py)",
                          "h3: 映像 VAE を diffusers 形式に変換(scripts/convert_comfy_vae_fp16.py)"])
        self.assertTrue(all(st.env == {} for st, _ in self.steps))
        self.assertEqual(self.steps[0][0].argv[self.steps[0][0].argv.index("--dst") + 1], str(self.pq / "transformer_base_pruned_ck_w4a8"))


if __name__ == "__main__":
    unittest.main()


class FinishFullTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.local = self.root / "studio.local.toml"
        self.lines = []
        self.tools = types.SimpleNamespace(say=self.lines.append, write_local_env=self._env)

    def _env(self, local_toml, name, key, value):
        lite_setup_env(local_toml, name, key, value)

    def cfg(self):
        import tomllib
        from studio.config import Settings
        data = tomllib.loads(self.local.read_text(encoding="utf-8")) if self.local.is_file() else {}
        return Settings({"components": {}, **({"edition": data["edition"]} if "edition" in data else {})}, self.root)

    def engines(self):
        from studio import edition
        cfg = self.cfg()
        return edition.is_lite(cfg), edition.engine("image", cfg), edition.engine("music", cfg)

    def test_round_trip_after_finish_restores_the_full_edition(self):
        self.local.write_text("# メモ\n[components.h3]\ndir = '/x'\n", encoding="utf-8")
        lite_setup.finish(self.cfg(), self.local, self.tools)
        self.assertEqual(self.engines(), (True, "sdcpp", "acecpp"))
        self.assertTrue((self.root / "LITE").exists())
        done = lite_setup.finish_full(self.cfg(), self.local, self.tools)
        self.assertTrue(done)
        self.assertEqual(self.engines(), (False, "h3image", "ace"))
        self.assertFalse((self.root / "LITE").exists())
        text = self.local.read_text(encoding="utf-8")
        self.assertNotIn("H3_PROFILE", text)
        self.assertIn("# メモ", text)
        self.assertIn("dir = '/x'", text)
        self.assertIn("フル版に戻しました", "\n".join(self.lines))
        self.assertEqual(lite_setup.finish_full(self.cfg(), self.local, self.tools), [])     # 2 回目は何もしない

    def test_users_own_values_survive(self):
        self.local.write_text("[edition]\nimage = 'h3image'\nmusic = 'acecpp'  # 自分で選んだ\n\n[components.h3.env]\nH3_PROFILE = '32gb'\nOTHER = '1'\n"
                              "\n[storage]\nroot = '/s'\n", encoding="utf-8")
        self.assertEqual(lite_setup.finish_full(self.cfg(), self.local, self.tools), ["[edition] music = 'acecpp'"])
        import tomllib
        data = tomllib.loads(self.local.read_text(encoding="utf-8"))
        self.assertEqual(data["edition"], {"image": "h3image"})                 # image は利用者の値なので残り、music は finish の値なので外れる
        self.assertEqual(data["components"]["h3"]["env"], {"H3_PROFILE": "32gb", "OTHER": "1"})
        self.assertEqual(data["storage"], {"root": "/s"})

    def test_a_lone_sdcpp_line_is_the_lite_value_and_is_removed(self):
        self.local.write_text("[edition]\nimage = 'sdcpp'\n", encoding="utf-8")        # 画像だけ sdcpp を選んでいる人も finish の値と同じ: 外す(フル版の既定へ)
        lite_setup.finish_full(self.cfg(), self.local, self.tools)
        self.assertNotIn("sdcpp", self.local.read_text(encoding="utf-8"))

    def test_no_file_does_not_crash_or_create_one(self):
        self.assertEqual(lite_setup.finish_full(self.cfg(), self.local, self.tools), [])
        self.assertFalse(self.local.exists())
        (self.root / "LITE").touch()                                            # 目印だけのライト版(別配布の zip)
        self.assertEqual(lite_setup.finish_full(self.cfg(), self.local, self.tools), ["LITE の目印"])
        self.assertFalse(self.local.exists())
        self.assertEqual(self.engines(), (False, "h3image", "ace"))

    def test_remove_toml_key_only_in_its_section(self):
        self.local.write_text("[a]\nk = 'v'\n[b]\nk = 'v'  # c\n", encoding="utf-8")
        self.assertFalse(lite_setup.remove_toml_key(self.local, "b", "k", ("x",)))
        self.assertTrue(lite_setup.remove_toml_key(self.local, "b", "k", ("v",)))
        self.assertEqual(self.local.read_text(encoding="utf-8"), "[a]\nk = 'v'\n[b]\n")
        self.assertEqual(lite_setup.toml_section_get(self.local, "a", "k"), "v")
        self.assertIsNone(lite_setup.toml_section_get(self.local, "b", "k"))


def lite_setup_env(local_toml, name, key, value):
    """setup.py の write_local_env と同じ書き方(テスト用の写し)。"""
    lite_setup.write_toml_section(local_toml, f"components.{name}.env", {key: value})


class AcemusicSetupTest(unittest.TestCase):
    """任意の音楽エンジン ACE Music v1 Flash(setup --only acemusic)。取得はせず、判断だけを見る。"""

    def tools(self, yes=False):
        said = []
        return types.SimpleNamespace(say=said.append, ask_yes=lambda q, default=True: yes, said=said, download=mock.Mock(),
                                     run_step=mock.Mock(return_value=True), Step=lambda label, argv, cwd=".": (label, argv, cwd))

    def test_without_consent_nothing_is_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = types.SimpleNamespace(root=Path(tmp), component_dir=lambda n: Path(tmp) / "components" / n)
            tools = self.tools(yes=False)
            self.assertFalse(lite_setup.install_acemusic(cfg, tools, accept_license=False))
            tools.download.assert_not_called()
            tools.run_step.assert_not_called()
            self.assertFalse((Path(tmp) / "components" / "acemusic" / "LICENSE_ACCEPTED.txt").exists())
            self.assertTrue(any("Community License" in s for s in tools.said))

    def test_windows_zip_is_found_and_unpacked_with_cuda_dlls_copied(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d, acecpp_bin = root / "components" / "acemusic", root / "components" / "acecpp" / "bin"
            d.mkdir(parents=True)
            acecpp_bin.mkdir(parents=True)
            for leaf in ("cublas64_13.dll", "cublasLt64_13.dll", "cudart64_13.dll", "ace-server.exe"):
                (acecpp_bin / leaf).write_bytes(b"x")
            with zipfile.ZipFile(root / lite_setup.ACEMUSIC_WIN_ZIP, "w") as z:
                for leaf in ("am-server.exe", "ggml.dll", "ggml-cuda.dll", "licenses/LICENSE", "source.txt"):
                    z.writestr(leaf, "x")
            tools = self.tools()
            self.assertTrue(lite_setup.install_acemusic_windows(d, root, acecpp_bin, tools))
            self.assertEqual(sorted(p.name for p in (d / "bin").iterdir()),
                             ["am-server.exe", "cublas64_13.dll", "cublasLt64_13.dll", "cudart64_13.dll", "ggml-cuda.dll", "ggml.dll", "source.txt"])
            tools.download.assert_not_called()

    def test_windows_without_zip_says_where_to_put_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = self.tools()
            with mock.patch.object(lite_setup.Path, "home", lambda: root / "nohome"), mock.patch.object(lite_setup, "ACEMUSIC_WIN_URL", ""):
                self.assertFalse(lite_setup.install_acemusic_windows(root / "c", root, root / "none", tools))
            self.assertTrue(any(lite_setup.ACEMUSIC_WIN_ZIP in s for s in tools.said))
            tools.download.assert_not_called()

    def zip_bytes(self):
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for leaf in ("am-server.exe", "ggml.dll"):
                z.writestr(leaf, "x")
        return buf.getvalue()

    def fake_download(self, data, sha_text=None, fail=None):
        import hashlib
        text = sha_text if sha_text is not None else f"{hashlib.sha256(data).hexdigest()}  {lite_setup.ACEMUSIC_WIN_ZIP}\n"

        def download(url, dest):
            if fail and url.endswith(fail):
                raise RuntimeError("404 Not Found")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(text.encode() if url.endswith(".sha256") else data)
        return download

    def run_windows_fetch(self, download):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d, acecpp_bin = root / "components" / "acemusic", root / "components" / "acecpp" / "bin"
            acecpp_bin.mkdir(parents=True)
            (acecpp_bin / "cublas64_13.dll").write_bytes(b"x")
            tools = self.tools()
            tools.download = mock.Mock(side_effect=download)
            with mock.patch.object(lite_setup.Path, "home", lambda: root / "nohome"):
                ok = lite_setup.install_acemusic_windows(d, root, acecpp_bin, tools)
            return ok, tools, (d / "bin" / "am-server.exe").is_file(), (d / "download").exists()

    def test_windows_zip_is_fetched_from_the_release_and_checked(self):
        self.assertIn("/releases/download/acemusic-cpp-win-", lite_setup.ACEMUSIC_WIN_URL)
        self.assertTrue(lite_setup.ACEMUSIC_WIN_URL.endswith(lite_setup.ACEMUSIC_WIN_ZIP))
        ok, tools, unpacked, left = self.run_windows_fetch(self.fake_download(self.zip_bytes()))
        self.assertEqual((ok, unpacked, left), (True, True, False))
        self.assertEqual([c.args[0] for c in tools.download.call_args_list], [lite_setup.ACEMUSIC_WIN_URL, lite_setup.ACEMUSIC_WIN_URL + ".sha256"])

    def test_windows_zip_with_a_wrong_sha256_is_not_unpacked(self):
        ok, tools, unpacked, left = self.run_windows_fetch(self.fake_download(self.zip_bytes(), sha_text="0" * 64 + "  x.zip\n"))
        self.assertEqual((ok, unpacked, left), (False, False, False))
        self.assertTrue(any("sha256" in s for s in tools.said))

    def test_windows_zip_that_cannot_be_fetched_falls_back_to_the_manual_note(self):
        for fail in (".zip", ".sha256"):
            ok, tools, unpacked, left = self.run_windows_fetch(self.fake_download(self.zip_bytes(), fail=fail))
            self.assertEqual((ok, unpacked, left), (False, False, False), fail)
            self.assertTrue(any("取得できませんでした" in s for s in tools.said) and any(lite_setup.ACEMUSIC_WIN_ZIP in s for s in tools.said))

    def test_a_pinned_sha256_wins_over_the_published_one(self):
        import hashlib
        data = self.zip_bytes()
        with mock.patch.object(lite_setup, "ACEMUSIC_WIN_SHA256", hashlib.sha256(data).hexdigest()):
            ok, tools, unpacked, _ = self.run_windows_fetch(self.fake_download(data, sha_text="unused"))
        self.assertEqual((ok, unpacked, tools.download.call_count), (True, True, 1))
