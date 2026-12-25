# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""外付け SSD に重みを置く(studio/storage.py、docs/STORAGE.md): 設定・並び・環境変数・写す構成の判定・農場・写し・消す・取り込み・状態。
倉庫と作業場は一時フォルダ。scheduler / components との組み合わせ(外れていれば断る・起動の前に写す・環境変数・書いた env が勝つ)も。"""
import asyncio
import json
import os
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from studio import components, procman, storage
from studio import scheduler as S
from studio.components import ComponentSpec, get_spec
from studio.config import Settings
from studio.scheduler import Scheduler, SwitchError

GiB = 1024 ** 3
MiB = 1024 ** 2


def fill(d: Path, nbytes: int = 1024, files=("model.safetensors", "config.json")) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(files):
        (d / f).write_bytes(os.urandom(nbytes if i == 0 else 16))
    return d


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ext, self.hot = self.root / "ext", self.root / "hot"
        storage._connected_cache.clear()
        self.addCleanup(storage._connected_cache.clear)

    def cfg(self, placement=None, comps=None, **st) -> Settings:
        data = {"storage": {"external_dir": str(self.ext), "hot_dir": str(self.hot), **st,
                            "placement": placement if placement is not None else {"h3": "external", "h3image": "external",
                                                                                  "ace": "external", "llm": "external"}}}
        if comps:
            data["components"] = comps
        return Settings(data, self.root)

    def h3_store(self, sizes=None):
        sizes = sizes or {"transformer_int8": 4096, "transformer_ref_int8": 4096, "vae_decoder_fp16": 1024,
                          "te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit": 1024, "te_bnb-4bit_prune1": 512}
        for name, n in sizes.items():
            fill(self.ext / "h3" / "prequant" / name, n)
        storage.write_marker(self.ext)

    def store(self, cfg, **kw):
        kw.setdefault("vram_mib", lambda: 8192)
        kw.setdefault("ram_bytes", lambda: 16 * GiB)
        return storage.Storage(cfg, plat=kw.pop("plat", "linux"), **kw)


class SettingsTest(Base):
    def test_absent_storage_keeps_everything_local(self):
        cfg = Settings({}, self.root)
        self.assertEqual(cfg.storage, {})
        for c in storage.COMPONENTS:
            self.assertEqual(storage.placement(c, cfg), "local")
            self.assertEqual(storage.engine_env(c, cfg, True), {})
            self.assertIsNone(storage.simple_state(c, cfg))
        self.assertEqual(storage.mode(cfg), "local")
        self.assertEqual(storage.hot_root(cfg), self.root / "components" / ".hot")
        self.assertIsNone(storage.llm_dir(cfg))
        self.assertFalse(storage.connected(cfg))
        self.assertIsNone(storage.Storage(cfg).component_state("h3"))

    def test_placement_needs_the_store_and_the_word_external(self):
        cfg = Settings({"storage": {"external_dir": "", "placement": {"h3": "external"}}}, self.root)
        self.assertEqual(storage.placement("h3", cfg), "local")            # 倉庫が決まっていない
        cfg = Settings({"storage": {"external_dir": "store", "placement": {"h3": "External", "ace": "local", "aivis": "external"}}},
                       self.root)
        self.assertEqual(storage.external_root(cfg), self.root / "store")    # 相対はリポジトリ直下から
        self.assertEqual([storage.placement(c, cfg) for c in ("h3", "h3image", "ace", "aivis")],
                         ["external", "local", "local", "local"])            # AivisSpeech は対象外
        self.assertEqual(storage.mode(cfg), "external")
        self.assertEqual(storage.hot_root(Settings({"components_dir": "/abs/comps"}, self.root)), Path("/abs/comps/.hot"))

    def test_stage_and_limit_settings(self):
        self.assertEqual(storage.stage_mode(self.cfg(stage="ALWAYS")), "always")
        self.assertEqual(storage.stage_mode(self.cfg(stage="sometimes")), "auto")
        self.assertIsNone(storage.hot_limit_setting(self.cfg(hot_limit_gb="auto")))
        self.assertIsNone(storage.hot_limit_setting(self.cfg(hot_limit_gb="lots")))
        self.assertEqual(storage.hot_limit_setting(self.cfg(hot_limit_gb=80)), 80.0)

    def test_reload_reads_the_local_toml_again(self):
        (self.root / "studio.local.toml").write_text(f"[storage]\nexternal_dir = '{self.ext}'\n[storage.placement]\nh3 = 'external'\n",
                                                     encoding="utf-8")
        cfg = Settings({}, self.root)
        storage.reload(cfg)
        self.assertEqual(storage.placement("h3", cfg), "external")


class MarkerTest(Base):
    def test_marker_and_connected(self):
        cfg = self.cfg()
        self.assertFalse(storage.connected(cfg))
        data = storage.write_marker(self.ext)
        self.assertEqual(set(data), {"id", "created"})
        self.assertEqual(json.loads((self.ext / storage.MARKER).read_text())["id"], data["id"])
        self.assertEqual(storage.write_marker(self.ext)["id"], data["id"])        # 書き直しても id は同じ
        self.assertTrue(storage.connected(cfg, refresh=True))
        (self.ext / storage.MARKER).unlink()
        self.assertTrue(storage.connected(cfg))                   # しばらくは覚えている(画面は 1〜2 秒おきに聞く)
        self.assertFalse(storage.connected(cfg, refresh=True))
        (self.ext / storage.MARKER).write_text("not json")
        self.assertFalse(storage.connected(cfg, refresh=True))
        self.assertEqual(storage.simple_state("llm", cfg), {"state": "missing", "message": f"外付けの SSD({self.ext})がつながっていません"})


class EnvTest(Base):
    def test_env_per_component(self):
        cfg = self.cfg()
        ext, hot = str(self.ext), str(self.hot)
        self.assertEqual(storage.engine_env("h3", cfg), {"HF_HUB_CACHE": f"{ext}/hf-hub", "H3_TRANSFORMER_PREQUANT_DIR": f"{ext}/h3/prequant",
                                                       "H3_TE_PREQUANT_DIR": f"{ext}/h3/prequant"})
        self.assertEqual(storage.engine_env("h3", cfg, streaming=True)["H3_TRANSFORMER_PREQUANT_DIR"], f"{hot}/h3/prequant")
        self.assertEqual(storage.engine_env("h3", cfg, streaming=True)["HF_HUB_CACHE"], f"{ext}/hf-hub")      # 起動時に 1 回読むものは倉庫
        self.assertEqual(storage.engine_env("h3image", cfg, streaming=True),
                         {"HF_HUB_CACHE": f"{ext}/hf-hub", "H3IMG_MODELS_DIR": f"{ext}/h3image", "H3IMG_CACHE_DIR": f"{hot}/h3image/cache",
                          "H3IMG_TE_DIR": f"{hot}/h3image/te"})
        self.assertEqual(storage.engine_env("ace", cfg), {"HF_HUB_CACHE": f"{ext}/hf-hub", "ACESTEP_CHECKPOINTS_DIR": f"{ext}/ace/checkpoints"})
        self.assertEqual(storage.engine_env("ace", cfg, streaming=True)["ACESTEP_CHECKPOINTS_DIR"], f"{ext}/ace/checkpoints")
        self.assertEqual(storage.engine_env("llm", cfg), {})
        self.assertEqual(storage.llm_dir(cfg), self.ext / "llm")

    def test_shared_te_inside_the_store_follows_the_farm_and_other_explicit_values_win(self):
        shared = self.ext / "h3" / "prequant" / "te_bnb-4bit_prune1"
        cfg = self.cfg(comps={"h3image": {"env": {"H3IMG_TE_DIR": str(shared), "H3IMG_STEPS": "3"}}})
        self.assertEqual(storage.h3image_te_rel(cfg), "h3/prequant/te_bnb-4bit_prune1")
        self.assertEqual(storage.engine_env("h3image", cfg, streaming=True)["H3IMG_TE_DIR"], str(self.hot / "h3/prequant/te_bnb-4bit_prune1"))
        self.assertEqual(storage.explicit_env("h3image", cfg), {"H3IMG_STEPS": "3"})            # 倉庫の中を指す置き場所だけ外す
        outside = self.cfg(comps={"h3image": {"env": {"H3IMG_TE_DIR": "/elsewhere/te"}}})
        self.assertEqual(storage.h3image_te_rel(outside), "h3image/te")
        self.assertEqual(storage.explicit_env("h3image", outside), {"H3IMG_TE_DIR": "/elsewhere/te"})   # 倉庫の外: 書いた値が勝つ
        local = self.cfg(placement={}, comps={"h3image": {"env": {"H3IMG_TE_DIR": str(shared)}}})
        self.assertEqual(storage.explicit_env("h3image", local), {"H3IMG_TE_DIR": str(shared)})       # 内蔵のエンジンは触らない

    def test_check_env_points_at_the_farm_while_disconnected(self):
        cfg = self.cfg()
        self.assertEqual(storage.check_env("h3", cfg)["H3_TE_PREQUANT_DIR"], str(self.hot / "h3/prequant"))
        storage.write_marker(self.ext)
        self.assertEqual(storage.check_env("h3", cfg)["H3_TE_PREQUANT_DIR"], str(self.ext / "h3/prequant"))

    def test_cache_checks_follow_the_store(self):
        from studio import h3cache, h3imgcache
        cfg = self.cfg(comps={"h3": {"dir": str(self.root / "h3")}, "h3image": {"dir": str(self.root / "img")}})
        storage.write_marker(self.ext)
        self.assertEqual(h3cache.prequant_dir(self.root / "h3", h3cache.engine_env(cfg)), self.ext / "h3/prequant")
        self.assertEqual(h3imgcache.cache_dir(self.root / "img", h3imgcache.engine_env(cfg)), self.ext / "h3image/cache")
        self.assertEqual(h3imgcache.te_dir(self.root / "img", h3imgcache.engine_env(cfg)), self.ext / "h3image/te")


class NeedsStagingTest(Base):
    def need(self, comp, vram_gib, ram_gib, plat="linux", env=None, **st):
        return storage.needs_staging(comp, self.cfg(**st), plat, int(vram_gib * 1024), int(ram_gib * GiB), env or {})

    def test_h3_low_vram_group_tiers_with_little_ram_or_windows(self):
        self.assertTrue(self.need("h3", 8, 16))
        self.assertTrue(self.need("h3", 24, 32))                     # 32gb 級まで group
        self.assertFalse(self.need("h3", 8, 64))                     # RAM 48GB 以上の Linux は pinned(RAM から流す)
        self.assertTrue(self.need("h3", 8, 64, plat="win32"))        # Windows は常に file
        self.assertFalse(self.need("h3", 48, 16))                    # 48gb 級は group ではない
        self.assertFalse(self.need("h3", 96, 16, plat="win32"))
        self.assertTrue(self.need("h3", 96, 32, plat="win32", env={"H3_PROFILE": "32gb"}))     # share の利用枠で 32gb 級
        self.assertFalse(self.need("h3", 8, 16, env={"H3_GROUP_STREAM_HOST": "pinned"}))
        self.assertTrue(self.need("h3", 8, 64, env={"H3_GROUP_STREAM_HOST": "file"}))
        self.assertFalse(self.need("h3", 8, 16, env={"H3_LOWVRAM": "1"}))
        self.assertTrue(self.need("h3", 48, 16, env={"H3_LOWVRAM": "group"}))
        self.assertFalse(self.need("h3", 8, 16, env={"H3_TE_PRUNE": "1"}))      # 手動(級の既定を入れない)で group を書いていない
        self.assertTrue(self.need("h3", 8, 46, env={"H3_GROUP_STREAM_FILE_BELOW_GB": "60"}))
        self.assertFalse(storage.needs_staging("h3", self.cfg(), "linux", None, 16 * GiB, {}))   # VRAM が分からない

    def test_h3image_streaming_profiles_with_little_ram(self):
        self.assertTrue(self.need("h3image", 12, 32))                # 8gb 構成(TE も本体も流す)
        self.assertTrue(self.need("h3image", 16, 32))                # 16gb 構成(TE を流す)
        self.assertTrue(self.need("h3image", 31.8, 32))              # 32GB のカードも、予算(空き - 予備)では 16gb 構成
        self.assertFalse(self.need("h3image", 48, 32))
        self.assertFalse(self.need("h3image", 12, 64))               # RAM 48GiB 以上は pinned
        self.assertFalse(self.need("h3image", 12, 64, plat="win32"))  # H3-Image は OS で変えない
        self.assertFalse(self.need("h3image", 16, 32, env={"H3IMG_TE_HOST": "pinned"}))
        self.assertTrue(self.need("h3image", 12, 32, env={"H3IMG_TE_HOST": "pinned"}))       # 本体はファイルから流す
        self.assertTrue(self.need("h3image", 48, 64, env={"H3IMG_TE_STREAM": "1", "H3IMG_TE_HOST": "mmap"}))
        self.assertFalse(self.need("h3image", 16, 32, env={"H3IMG_TE_STREAM": "0", "H3IMG_TRANSFORMER_STREAM": "0"}))
        self.assertTrue(self.need("h3image", 48, 32, env={"H3IMG_VRAM_GB": "14"}))

    def test_overrides_and_components_that_never_stage(self):
        self.assertTrue(self.need("h3", 96, 512, stage="always"))
        self.assertFalse(self.need("h3", 8, 16, stage="never"))
        self.assertFalse(self.need("ace", 8, 16, stage="always"))    # 起動時に 1 回だけ読む
        self.assertFalse(self.need("llm", 8, 16, stage="always"))
        self.assertFalse(storage.needs_staging("h3", self.cfg(placement={}), "linux", 8192, 16 * GiB, {}))


class WorkingSetTest(Base):
    def test_h3_base_or_ref_with_the_projection_te(self):
        self.h3_store()
        st = self.store(self.cfg())
        proj = "h3/prequant/te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit"
        self.assertEqual(st.working_set("h3"), ["h3/prequant/transformer_int8", "h3/prequant/vae_decoder_fp16", proj])
        self.assertEqual(st.working_set("h3", "ref")[0], "h3/prequant/transformer_ref_int8")

    def test_the_int8_vae_decoder_replaces_the_fp16_copy_when_it_is_used(self):
        pq = "h3/prequant/"
        self.h3_store()
        self.assertIn(pq + "vae_decoder_fp16", self.store(self.cfg()).working_set("h3"))           # エンジンがまだ作っていない
        fill(self.ext / "h3/prequant/vae_decoder_int8", 512)
        st = self.store(self.cfg())
        for env, vae in (({}, "int8"), ({"H3_PROFILE": "16gb"}, "int8"), ({"H3_VAE_INT8": "0"}, "fp16"),      # 止めている
                         ({"H3_PROFILE": "32gb"}, "fp16"), ({"H3_LOWVRAM": "group"}, "fp16"),                 # 級の既定が入らない
                         ({"H3_LOWVRAM": "group", "H3_VAE_INT8": "1"}, "int8")):
            units = st.working_set("h3", "ref", env)
            self.assertEqual([u for u in units if "vae_decoder" in u], [pq + "vae_decoder_" + vae], env)
        for mib, vae in ((12288, "int8"), (16380, "int8"), (20475, "fp16"), (24564, "fp16"), (None, "fp16")):   # 20GB 以上は 32gb 級
            units = self.store(self.cfg(), vram_mib=lambda m=mib: m).working_set("h3", env={})
            self.assertEqual([u for u in units if "vae_decoder" in u], [pq + "vae_decoder_" + vae], mib)
        lite = {"H3_PROFILE": "lite"}
        self.assertEqual([Path(u).name for u in st.working_set("h3", "ref", lite)][1:], ["vae_decoder_int8", "te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit"])
        self.assertFalse([u for u in st.working_set("h3", env={**lite, "H3_VAE_INT8": "0"}) if "vae_decoder" in u])   # fp16 はエンジンのフォルダにある

    def test_h3image_steps_and_quant(self):
        st = self.store(self.cfg())
        self.assertEqual(st.working_set("h3image", env={}), ["h3image/te", "h3image/cache/ckw4a8_adaln_table"])     # 既定 6
        self.assertEqual(st.working_set("h3image", 3, env={})[1], "h3image/cache/ckw4a8_adaln_table_pdmd3")
        self.assertEqual(st.working_set("h3image", None, env={"H3IMG_STEPS": "2"})[1], "h3image/cache/ckw4a8_adaln_table_pdmd2")
        self.assertEqual(st.working_set("h3image", 6, env={"H3IMG_TRANSFORMER_QUANT": "int8wo"})[1], "h3image/cache/int8wo_adaln_table")
        self.assertEqual(st.working_set("ace"), [])


class LinkTest(Base):
    def test_farm_links_every_entry_keeps_copies_and_drops_stale_links(self):
        self.h3_store()
        (self.ext / "h3/prequant/.half.part").mkdir()             # 作りかけ・隠しは近道にしない
        cfg = self.cfg()
        st = self.store(cfg)
        farm = self.hot / "h3/prequant"
        fill(farm / "transformer_int8")                           # 写した実体はそのまま
        (farm).mkdir(parents=True, exist_ok=True)
        os.symlink(self.ext / "h3/prequant/gone", farm / "gone")   # 倉庫から消えたものの近道
        st.build_farm("h3")
        names = sorted(os.listdir(farm))
        self.assertEqual(names, ["te_bnb-4bit_prune1", "te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit", "transformer_int8",
                                 "transformer_ref_int8", "vae_decoder_fp16"])
        self.assertFalse(storage.is_link(farm / "transformer_int8"))
        self.assertTrue(storage.is_link(farm / "transformer_ref_int8"))
        self.assertEqual(Path(os.readlink(farm / "transformer_ref_int8")), self.ext / "h3/prequant/transformer_ref_int8")
        self.assertTrue((farm / "vae_decoder_fp16" / "config.json").is_file())       # 近道の先が読める

    def test_h3image_te_outside_the_farm_dir_is_linked_too(self):
        fill(self.ext / "h3image/te")
        fill(self.ext / "h3image/cache/ckw4a8_adaln_table")
        storage.write_marker(self.ext)
        st = self.store(self.cfg())
        st.build_farm("h3image", st.working_set("h3image", env={}))
        self.assertTrue(storage.is_link(self.hot / "h3image/te"))
        self.assertTrue(storage.is_link(self.hot / "h3image/cache/ckw4a8_adaln_table"))
        self.assertFalse(storage.is_link(self.hot / "h3image/cache"))       # 農場のフォルダそのものは実体(エンジンが新しく作れる)

    def test_windows_uses_junctions_for_folders(self):
        self.h3_store()
        calls = []

        def junction(target, link):
            calls.append((target, link))
            os.symlink(target, link, target_is_directory=True)    # Linux では同じ働きのシンボリックリンクで代える
        st = self.store(self.cfg(), plat="win32", junction=junction)
        st.build_farm("h3")
        self.assertIn((str(self.ext / "h3/prequant/transformer_int8"), str(self.hot / "h3/prequant/transformer_int8")), calls)
        self.assertEqual(len(calls), 5)
        storage.remove_link(self.hot / "h3/prequant/transformer_int8")
        self.assertTrue((self.ext / "h3/prequant/transformer_int8/config.json").is_file())     # 近道を消しても中身は残る

    def test_windows_file_links_fall_back_or_are_skipped(self):
        target, link = self.root / "f.bin", self.root / "l.bin"
        target.write_bytes(b"x")
        with mock.patch.object(os, "symlink", side_effect=OSError("privilege")), mock.patch.object(os, "link", side_effect=OSError("cross")):
            self.assertFalse(storage.make_link(target, link, plat="win32", junction=lambda a, b: None))
        self.assertTrue(storage.make_link(target, link, plat="win32", junction=lambda a, b: None))
        self.assertTrue(link.exists())


class StageTest(Base):
    def run_prepare(self, st, comp="h3", needs=None, **kw):
        steps = []
        out = asyncio.run(st.prepare(comp, lambda t, progress=False: steps.append(str(t)), needs=needs, **kw))
        return out, steps

    def test_copies_the_set_atomically_and_records_it(self):
        self.h3_store()
        st = self.store(self.cfg())
        streaming, steps = self.run_prepare(st)
        self.assertTrue(streaming)
        farm = self.hot / "h3/prequant"
        for name in ("transformer_int8", "vae_decoder_fp16", "te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit"):
            self.assertFalse(storage.is_link(farm / name), name)
            self.assertEqual((farm / name / "model.safetensors").read_bytes(), (self.ext / "h3/prequant" / name / "model.safetensors").read_bytes())
        self.assertTrue(storage.is_link(farm / "transformer_ref_int8"))          # 使わない方は近道のまま
        self.assertFalse([p for p in farm.iterdir() if p.name.endswith(".part")])
        index = json.loads((self.hot / storage.HOT_INDEX).read_text())
        self.assertEqual(set(index), {"h3/prequant/transformer_int8", "h3/prequant/vae_decoder_fp16",
                                      "h3/prequant/te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit"})
        self.assertEqual(index["h3/prequant/transformer_int8"]["size"], 4096 + 16)
        self.assertTrue(any(s.startswith("外付けから内蔵へ写しています") for s in steps))
        self.assertTrue(steps[-1].startswith("外付けから内蔵へ写しました("))
        steps2 = self.run_prepare(st)[1]
        self.assertEqual(steps2, [])                                               # 2 回目は写さない

    def test_a_failed_copy_leaves_no_half_copy_and_reads_directly(self):
        self.h3_store()
        st = self.store(self.cfg())
        real = storage._copy_file

        def flaky(src, dst, meter):
            if "transformer_int8" in str(src) and src.name == "config.json":
                raise OSError(28, "No space left on device")
            real(src, dst, meter)
        with mock.patch.object(storage, "_copy_file", flaky):
            _, steps = self.run_prepare(st)
        farm = self.hot / "h3/prequant"
        self.assertTrue(storage.is_link(farm / "transformer_int8"))               # 近道に戻っている
        self.assertFalse((farm / ".transformer_int8.part").exists())
        self.assertFalse(storage.is_link(farm / "vae_decoder_fp16"))             # ほかは写せた
        self.assertTrue(any("transformer_int8 を内蔵に写せませんでした" in s for s in steps))
        self.assertNotIn("h3/prequant/transformer_int8", st.load_index())

    def test_switching_sets_evicts_the_least_recently_used_copy(self):
        self.h3_store()
        st = self.store(self.cfg(hot_limit_gb=8000 / GiB))          # 片方の組だけ入る(4096+1024+1024 ≒ 6.2KB)
        self.run_prepare(st, needs="base")
        _, steps = self.run_prepare(st, needs="ref")
        farm = self.hot / "h3/prequant"
        self.assertTrue(storage.is_link(farm / "transformer_int8"))               # 消して近道に戻した
        self.assertFalse(storage.is_link(farm / "transformer_ref_int8"))
        self.assertFalse(storage.is_link(farm / "vae_decoder_fp16"))             # 両方の組にあるものは残る
        self.assertIn("作業場の transformer_int8 を消しました(しばらく使っていないため)", steps)
        self.assertFalse((farm / ".transformer_int8.evict").exists())

    def test_the_int8_vae_decoder_the_engine_made_stays_inside_when_switching_sets(self):
        self.h3_store()
        st = self.store(self.cfg(hot_limit_gb=8000 / GiB))
        self.run_prepare(st, needs="base")
        farm = self.hot / "h3/prequant"
        fill(farm / "vae_decoder_int8", 512)                        # 1 回目の起動でエンジンが作った
        for needs in ("ref", "base", "ref"):
            self.run_prepare(st, needs=needs)
            self.assertFalse(storage.is_link(farm / "vae_decoder_int8"), needs)      # 外付けへの近道に戻さない(毎回読む)
        self.assertTrue((self.ext / "h3/prequant/vae_decoder_int8/model.safetensors").is_file())    # 倉庫にも残る
        self.assertIn("h3/prequant/vae_decoder_int8", st.current["h3"])

    def test_protected_copies_are_not_evicted_and_the_new_set_is_read_directly(self):
        self.h3_store()
        st = self.store(self.cfg(hot_limit_gb=8000 / GiB))
        self.run_prepare(st, needs="base")
        _, steps = self.run_prepare(st, needs="ref", protect={"h3/prequant/transformer_int8"})
        farm = self.hot / "h3/prequant"
        self.assertFalse(storage.is_link(farm / "transformer_int8"))
        self.assertTrue(storage.is_link(farm / "transformer_ref_int8"))
        self.assertIn("作業場に空きが足りないので、transformer_ref_int8 は外付けから直接読みます(生成が遅くなります)", steps)

    def test_a_copy_that_cannot_be_removed_is_kept(self):
        # Windows で開いているファイルのあるフォルダは名前を変えられない: 写しを残し、新しく要るものは倉庫から直接読む
        self.h3_store()
        st = self.store(self.cfg(hot_limit_gb=8000 / GiB))
        self.run_prepare(st, needs="base")
        real = os.replace

        def busy(src, dst):
            if str(dst).endswith(".evict"):
                raise PermissionError(32, "being used by another process")
            return real(src, dst)
        with mock.patch.object(storage.os, "replace", busy):
            _, steps = self.run_prepare(st, needs="ref")
        farm = self.hot / "h3/prequant"
        self.assertFalse(storage.is_link(farm / "transformer_int8"))
        self.assertTrue(storage.is_link(farm / "transformer_ref_int8"))
        self.assertIn("h3/prequant/transformer_int8", st.load_index())
        self.assertTrue(any("transformer_ref_int8 は外付けから直接読みます" in s for s in steps))

    def test_not_enough_internal_space_reads_directly(self):
        self.h3_store()
        st = self.store(self.cfg())
        with mock.patch.object(storage.Storage, "_free_bytes", return_value=0):
            _, steps = self.run_prepare(st)
        self.assertTrue(storage.is_link(self.hot / "h3/prequant/transformer_int8"))
        self.assertEqual(len([s for s in steps if "直接読みます" in s]), 3)

    def test_a_farm_that_cannot_be_built_falls_back_to_the_store(self):
        self.h3_store()
        st = self.store(self.cfg())
        with mock.patch.object(storage.Storage, "build_farm", side_effect=PermissionError(13, "denied")):
            streaming, steps = self.run_prepare(st)
        self.assertFalse(streaming)                                     # 空の農場を指さない(倉庫から直接)
        self.assertEqual(st.decisions["h3"], False)
        self.assertIn("作業場の準備に失敗しました([Errno 13] denied)。外付けから直接読みます(生成が遅くなります)", steps)
        self.assertEqual(st.status()["error"], "作業場の準備に失敗しました: [Errno 13] denied")

    def test_a_newer_store_copy_is_staged_again(self):
        self.h3_store()
        st = self.store(self.cfg())
        self.run_prepare(st)
        f = self.ext / "h3/prequant/transformer_int8/model.safetensors"
        f.write_bytes(b"new weights")
        later = time.time() + 100
        os.utime(f, (later, later))
        _, steps = self.run_prepare(st)
        self.assertEqual((self.hot / "h3/prequant/transformer_int8/model.safetensors").read_bytes(), b"new weights")
        self.assertTrue(any(s.startswith("外付けから内蔵へ写しました") for s in steps))

    def test_local_components_and_non_streaming_hosts_do_nothing(self):
        self.h3_store()
        st = self.store(self.cfg(placement={}))
        self.assertEqual(self.run_prepare(st), (False, []))
        st = self.store(self.cfg(), ram_bytes=lambda: 128 * GiB)       # RAM が多い Linux: 倉庫から直接(起動時に読む)
        self.assertEqual(self.run_prepare(st), (False, []))
        self.assertFalse((self.hot / "h3").exists())

    def test_disconnected_store_refuses_starts_but_a_loaded_engine_keeps_its_copies(self):
        self.h3_store()
        st = self.store(self.cfg())
        self.run_prepare(st, needs="base")
        (self.ext / storage.MARKER).unlink()
        with self.assertRaises(storage.StorageMissing) as cm:
            self.run_prepare(st, needs="base")                          # 写しがそろっていても起動は断る(hf-hub は倉庫から読む)
        self.assertEqual(cm.exception.message, f"外付けの SSD({self.ext})がつながっていません。つなぎ直してからもう一度試すか、"
                                               "エンジンの欄の「ローカルに入れ直す」で内蔵に取り直してください")
        with self.assertRaises(storage.StorageMissing):
            self.run_prepare(st, needs="base", engine_alive=True)       # GPU に戻す(reload)も読み直すので断る
        out, steps = self.run_prepare(st, needs="base", engine_alive=True, ready=True)    # 載っているエンジンの次の仕事
        self.assertEqual((out, steps), (True, [storage.OFFLINE_LOADED]))
        with self.assertRaises(storage.StorageMissing):
            self.run_prepare(st, needs="ref", engine_alive=True, ready=True)              # 参照モード用は写していない
        with self.assertRaises(storage.StorageMissing):
            self.run_prepare(st, comp="ace")                            # 起動時に倉庫から読む

    def test_limit_auto_from_the_store_sizes(self):
        self.h3_store()
        st = self.store(self.cfg())
        self.assertEqual(st.hot_limit_bytes(), storage.MIN_HOT_LIMIT)          # 小さければ最低 20GB
        sizes = {"h3/prequant/transformer_int8": 32 * GiB, "h3/prequant/transformer_ref_int8": 32 * GiB,
                 "h3/prequant/vae_decoder_fp16": 4.6 * GiB, "h3/prequant/te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit": 2.9 * GiB,
                 "h3image/te": 17 * GiB, "h3image/cache/ckw4a8_adaln_table": 11 * GiB}
        with mock.patch.object(storage.Storage, "size_of", lambda self, rel, refresh=False: (int(sizes.get(rel, 0)), 0.0)):
            self.assertAlmostEqual(st.hot_limit_bytes() / GiB, 39.5 * 1.1, places=3)       # H3 の組 + 1 割(約 44GB)
            st.mode = "share"
            self.assertAlmostEqual(st.hot_limit_bytes() / GiB, (39.5 + 28) * 1.1, places=3)   # 同時に載る H3-Image の組も
            st.decisions["h3image"] = False
            self.assertAlmostEqual(st.hot_limit_bytes() / GiB, 39.5 * 1.1, places=3)       # 写さない構成のエンジンは数えない
        self.assertEqual(self.store(self.cfg(hot_limit_gb=80)).hot_limit_bytes(), 80 * GiB)

    def test_meter_text_with_eta_and_slow_hint(self):
        lines = []
        m = storage._Meter(32 * GiB, lambda t, progress=False: lines.append(t), mock.Mock(is_set=lambda: False))
        self.assertEqual(m.text(), "外付けから内蔵へ写しています 0/32GB")
        m.done = 12 * GiB
        m.t0 = time.monotonic() - 12 * GiB / 1e9           # 1GB/s
        self.assertEqual(m.text(), "外付けから内蔵へ写しています 12/32GB(残り 約 21 秒)")
        m.t0 = time.monotonic() - 12 * GiB / 0.1e9         # 100MB/s
        self.assertEqual(m.text(), "外付けから内蔵へ写しています 12/32GB(残り 約 4 分)。"
                                   "外付けの読み出しが遅くなっています。setup --refresh-storage で戻ります")
        from studio.i18n import tr
        self.assertEqual(tr(m.text(), "en"), "Copying from the external SSD to the internal SSD 12/32GB (about 4 min left). "
                                              "Reading from the external SSD has become slow. setup --refresh-storage restores the speed")


class AdoptTest(Base):
    def test_engine_created_folders_go_to_the_store_and_stay_as_copies(self):
        self.h3_store({"transformer_int8": 1024, "vae_decoder_fp16": 512})
        st = self.store(self.cfg())
        st.build_farm("h3")
        fill(self.hot / "h3/prequant/te_proj_new_bnb-4bit", 2048)        # エンジンが初回起動時に作った
        fill(self.hot / "h3/prequant/te_half.tmp")                       # 作りかけ(エンジンが名前を変える前)
        adopted = st.adopt_new("h3")
        self.assertEqual(adopted, ["h3/prequant/te_proj_new_bnb-4bit"])
        self.assertTrue((self.ext / "h3/prequant/te_proj_new_bnb-4bit/model.safetensors").is_file())
        self.assertFalse((self.ext / "h3/prequant/te_half.tmp").exists())
        self.assertTrue(st.staged("h3/prequant/te_proj_new_bnb-4bit"))
        self.assertIn("h3/prequant/te_proj_new_bnb-4bit", st.working_set("h3"))      # 次からは毎回読む組に入る
        self.assertEqual(st.adopt_new("h3"), [])


class StatusTest(Base):
    def test_status_shape_and_component_states(self):
        self.h3_store()
        cfg = self.cfg()
        st = self.store(cfg)
        asyncio.run(st.prepare("h3", None))
        js = st.status()
        self.assertEqual(set(js), {"mode", "external_dir", "connected", "hot_dir", "hot_limit_gb", "hot_used_gb", "staged", "missing",
                                   "relocalizing", "progress_text", "error"})
        self.assertEqual((js["mode"], js["external_dir"], js["connected"], js["hot_dir"]), ("external", str(self.ext), True, str(self.hot)))
        self.assertIsInstance(js["hot_limit_gb"], float)
        self.assertEqual(js["hot_limit_gb"], 20.0)
        self.assertEqual(sorted(s["name"] for s in js["staged"]), ["te_proj_Qwen--Qwen3-VL-4B-Instruct_bnb-4bit", "transformer_int8",
                                                                  "vae_decoder_fp16"])
        self.assertEqual(set(js["staged"][0]), {"component", "name", "size_gb", "last_used"})
        self.assertEqual(js["missing"], [])
        self.assertEqual(st.component_state("h3"), {"state": "ok", "message": ""})
        (self.ext / storage.MARKER).unlink()
        st.connected(refresh=True)
        missing = {"state": "missing", "message": f"外付けの SSD({self.ext})がつながっていません"}
        self.assertEqual(st.component_state("h3"), missing)                    # 写しがあっても、止まっていれば起動できない
        self.assertEqual(st.component_state("h3", loaded=True), {"state": "ok", "message": storage.OFFLINE_LOADED})    # 載っていれば使える
        self.assertEqual([m["component"] for m in st.status(loaded={"h3"})["missing"]], ["h3image", "ace", "llm"])
        self.assertEqual(st.component_state("ace"), missing)
        self.assertEqual(st.component_state("llm"), missing)
        js = st.status()
        self.assertEqual([m["component"] for m in js["missing"]], ["h3", "h3image", "ace", "llm"])
        self.assertEqual(js["missing"][3], {"component": "llm", "label": "同梱 LLM", "size_gb": 5})
        st.staging["h3image"] = "外付けから内蔵へ写しています 1/17GB"
        self.assertEqual(st.component_state("h3image"), {"state": "staging", "message": "外付けから内蔵へ写しています 1/17GB"})


# ---- scheduler / components と組み合わせて ----

class FakeHttp:
    def __init__(self):
        self.calls = []

    async def get(self, url, timeout=3.0):
        return 200, {}

    async def post(self, url, timeout=30.0):
        self.calls.append(("post", url.rsplit("/", 1)[-1]))
        return 200

    def start(self, sp, extra_env=None):
        self.calls.append(("start", sp.name, dict(extra_env or {})))
        return types.SimpleNamespace(spec=sp, popen=types.SimpleNamespace(poll=lambda: None, returncode=None), external=False, pid=1, job=None)

    def stop(self, proc, grace_s=20):
        self.calls.append(("stop", proc.spec.name))


class SchedulerStorageTest(Base, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Base.setUp(self)

    def make(self, cfg, **kw):
        fake = FakeHttp()
        specs = {n: get_spec(n, cfg) for n in ("h3", "h3image", "ace")}
        for sp in specs.values():
            sp.build_command = lambda d: ["x"]
            sp.env = lambda d, p: {}
            sp.health_ok = lambda j: True          # ACE の本物は models_initialized を待つ
        for p in [mock.patch.object(S, "http_get_json", fake.get), mock.patch.object(S, "http_post", fake.post),
                  mock.patch.object(S.procman, "start", fake.start), mock.patch.object(S.procman, "stop", fake.stop),
                  mock.patch.object(S.procman, "adopt_if_running", lambda sp: None),
                  mock.patch.object(S.procman, "is_alive", lambda p: p is not None),
                  mock.patch.object(S.procman, "log_tail", lambda n, k=20: "")]:
            p.start()
            self.addCleanup(p.stop)
        st = self.store(cfg, **kw)
        return Scheduler(specs, monitor=None, poll_s=0.01, storage=st), fake

    async def test_missing_store_refuses_with_the_message(self):
        cfg = self.cfg()
        s, fake = self.make(cfg)
        with self.assertRaises(SwitchError) as cm:
            await s.ensure("ace")
        self.assertTrue(cm.exception.message.startswith(f"外付けの SSD({self.ext})がつながっていません。"))
        self.assertFalse([c for c in fake.calls if c[0] == "start"])
        st = s.status()["ace"]
        self.assertEqual((st["state"], st["storage"]["state"]), ("error", "missing"))
        self.assertEqual(st["storage"]["message"], f"外付けの SSD({self.ext})がつながっていません")
        self.assertIsNone(Scheduler({"x": get_spec("aivis", cfg)}, storage=None).status()["x"]["storage"])
        storage.write_marker(self.ext)                                  # つなぎ直した
        s.clear_error("ace")
        await s.ensure("ace")
        self.assertEqual(fake.calls[-1], ("start", "ace", storage.engine_env("ace", cfg)))

    async def test_staging_happens_before_the_start_and_the_env_points_at_the_farm(self):
        self.h3_store()
        cfg = self.cfg()
        s, fake = self.make(cfg)
        seen = {}

        def start(sp, extra_env=None):
            seen["staged"] = s.storage.staged("h3/prequant/transformer_ref_int8")
            return FakeHttp.start(fake, sp, extra_env)
        with mock.patch.object(S.procman, "start", start):
            op = s.new_operation("ensure", "h3")
            op.needs = "ref"
            await s.ensure("h3", op)
        self.assertTrue(seen["staged"])                                  # 写してから起動した
        env = fake.calls[-1][2]
        self.assertEqual(env["H3_TRANSFORMER_PREQUANT_DIR"], str(self.hot / "h3/prequant"))
        self.assertEqual(env["HF_HUB_CACHE"], str(self.ext / "hf-hub"))
        msgs = [x["msg"] for x in op.steps]
        self.assertTrue(any(m.startswith("外付けから内蔵へ写しました(") for m in msgs))
        self.assertEqual(msgs[-1], "準備完了")
        self.assertTrue(s.comps["h3"].storage_streaming)
        # 載ったまま、次の仕事は本体: 参照モード用はほかに使っていないので、上限を超えれば消してよい
        op = s.new_operation("ensure", "h3")
        op.needs = "base"
        await s.ensure("h3", op)
        self.assertTrue(s.storage.staged("h3/prequant/transformer_int8"))
        self.assertEqual([c for c in fake.calls if c[0] == "start"].__len__(), 1)     # 起動し直さない

    async def test_a_resident_engines_set_is_protected(self):
        self.h3_store()
        fill(self.ext / "h3image/te", 4096)
        fill(self.ext / "h3image/cache/ckw4a8_adaln_table", 4096)
        cfg = self.cfg(hot_limit_gb=12000 / GiB)
        s, fake = self.make(cfg, vram_mib=lambda: 12 * 1024)
        s.mode = "share"
        s.total_mib = 24 * 1024                 # 利用枠: H3 12GiB(8gb 級 = group)、H3-Image 8GiB(流す構成)
        op = s.new_operation("ensure", "h3image")
        op.needs = 6
        await s.ensure("h3image", op)
        self.assertTrue(s.storage.staged("h3image/te"))
        op = s.new_operation("ensure", "h3")
        await s.ensure("h3", op)                                         # H3-Image が載ったまま: その組は消さない
        self.assertTrue(s.storage.staged("h3image/te"))
        self.assertTrue(storage.is_link(self.hot / "h3/prequant/transformer_int8"))      # 入らない分は倉庫から直接
        self.assertTrue(s.storage.staged("h3/prequant/vae_decoder_fp16"))
        self.assertIn("作業場に空きが足りないので、transformer_int8 は外付けから直接読みます(生成が遅くなります)", [x["msg"] for x in op.steps])

    async def test_a_loaded_streaming_engine_keeps_working_offline_but_cannot_restart(self):
        self.h3_store()
        cfg = self.cfg()
        s, fake = self.make(cfg)
        op = s.new_operation("ensure", "h3")
        op.needs = "base"
        await s.ensure("h3", op)
        self.assertTrue(s.comps["h3"].storage_streaming)
        (self.ext / storage.MARKER).unlink()
        storage._connected_cache.clear()
        self.assertEqual(s.status()["h3"]["storage"], {"state": "ok", "message": storage.OFFLINE_LOADED})
        op = s.new_operation("ensure", "h3")
        op.needs = "base"
        await s.ensure("h3", op)                                         # 載ったまま、写してある組の仕事は続ける
        self.assertIn(storage.OFFLINE_LOADED, [x["msg"] for x in op.steps])
        op = s.new_operation("ensure", "h3")
        op.needs = "ref"
        with self.assertRaises(SwitchError):
            await s.ensure("h3", op)                                     # 参照モード用は写していない
        s.comps["h3"].state = "stopped"                                  # 止まったら(載っていない)起動は断る
        self.assertEqual(s.status()["h3"]["storage"]["state"], "missing")
        with self.assertRaises(SwitchError):
            await s.ensure("h3")
        self.assertEqual(len([c for c in fake.calls if c[0] == "start"]), 1)

    async def test_a_loaded_non_streaming_h3_refuses_a_set_it_has_not_read_yet_offline(self):
        self.h3_store()
        cfg = self.cfg()
        s, fake = self.make(cfg, ram_bytes=lambda: 128 * GiB)           # RAM が多い Linux: 写さず、倉庫から直接読む
        op = s.new_operation("ensure", "h3")
        op.needs = "base"
        await s.ensure("h3", op)
        self.assertFalse(s.comps["h3"].storage_streaming)
        (self.ext / storage.MARKER).unlink()
        storage._connected_cache.clear()
        op = s.new_operation("ensure", "h3")
        op.needs = "base"
        await s.ensure("h3", op)                                         # 読んだ組: 外付けが無くても動く
        op = s.new_operation("ensure", "h3")
        op.needs = "ref"
        with self.assertRaises(SwitchError) as cm:                       # 参照モード用はまだ読んでいない(最初の参照モードの仕事で読む)
            await s.ensure("h3", op)
        self.assertTrue(cm.exception.message.startswith(f"外付けの SSD({self.ext})がつながっていません。"))
        self.assertEqual(s.comps["h3"].state, "ready")                   # 載ったまま
        storage.write_marker(self.ext)                                   # つなぎ直して参照モードを使えば、外れても続けられる
        await s.ensure("h3", op)
        (self.ext / storage.MARKER).unlink()
        storage._connected_cache.clear()
        await s.ensure("h3", op)

    async def test_non_streaming_engine_that_is_already_loaded_keeps_working_offline(self):
        cfg = self.cfg()
        storage.write_marker(self.ext)
        s, fake = self.make(cfg)
        await s.ensure("ace")
        (self.ext / storage.MARKER).unlink()
        storage._connected_cache.clear()
        await s.ensure("ace")                                            # 載っていれば読まない
        self.assertEqual(len([c for c in fake.calls if c[0] == "start"]), 1)

    def test_components_pass_the_storage_env_and_explicit_env_wins(self):
        cfg = self.cfg(comps={"h3": {"dir": str(self.root / "h3"), "env": {"HF_HUB_CACHE": "/my/hub"}},
                              "h3image": {"dir": str(self.root / "img"),
                                          "env": {"H3IMG_TE_DIR": str(self.ext / "h3/prequant/te_bnb-4bit_prune1")}}})
        sp = get_spec("h3", cfg)
        self.assertEqual(sp.storage_env(True)["H3_TE_PREQUANT_DIR"], str(self.hot / "h3/prequant"))
        self.assertEqual(sp.extra_env, {"HF_HUB_CACHE": "/my/hub"})
        img = get_spec("h3image", cfg)
        self.assertEqual(img.extra_env, {})                                # 倉庫の中の共有 TE は storage_env が読み替える
        self.assertEqual(img.storage_env(True)["H3IMG_TE_DIR"], str(self.hot / "h3/prequant/te_bnb-4bit_prune1"))
        captured = {}
        sp.build_command = lambda d: ["x"]
        sp.dir = self.root
        popen = mock.Mock(pid=1)
        with mock.patch.object(procman.subprocess, "Popen", lambda cmd, env=None, **kw: captured.update(env) or popen), \
                mock.patch.object(procman, "log_path", lambda n: self.root / f"{n}.log"), mock.patch.object(procman, "_started", []), \
                mock.patch.object(procman, "LOG_DIR", self.root), mock.patch.object(components, "smi_mib", lambda f: None), \
                mock.patch.object(procman.gpu, "pin_env", lambda env: {}):
            procman.start(sp, extra_env=sp.storage_env(True))
        self.assertEqual(captured["HF_HUB_CACHE"], "/my/hub")              # 書いた値が勝つ
        self.assertEqual(captured["H3_TRANSFORMER_PREQUANT_DIR"], str(self.hot / "h3/prequant"))


if __name__ == "__main__":
    unittest.main()
