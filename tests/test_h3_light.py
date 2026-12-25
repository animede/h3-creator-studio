# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""28GiB 未満のフル版で、動画のモデルを「今までどおり(int8)」と「軽くて速い(4bit)」から選ぶ(2026-12-25)。
studio/h3config.py(small_pc)・h3cache.py・components.py・storage.py・/api/h3/settings と、setup の問い・オプション(scripts/setup.py decide_h3_small)。
いちばん大事な約束: 選んでいない人(int8 のある PC)は、4bit を足しても今までどおり int8 で、エンジンに渡す環境も変わらない。
GPU もネットワークも使わない。"""
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from scripts import setup as S
from studio import components, h3cache, h3config, i18n, lite_setup, main, storage
from studio.config import Settings, load_settings
from tests.test_h3config import Base

GIB = 1024
T8, T12, T16, T24, T32, T96 = 8188, 12282, 16380, 24564, 32607, 97887
JA = r"[぀-ヿ一-鿿]"


def touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def put_int8(pq: Path, names=(h3cache.BASE_CACHE, h3cache.REF_CACHE)):
    for name in names:
        touch(pq / name / "config.json")
        touch(pq / name / "meta.json")


def put_4bit(pq: Path, names=h3cache.W4A8_CACHES, state=h3cache.LITE_STATE, config=True):
    for name in names:
        touch(pq / name / state)
        if config:
            touch(pq / name / "config.json")


class LightBase(Base):
    def setUp(self):
        super().setUp()
        self.n = 0
        os.environ["HF_HUB_CACHE"] = str(self.root / "hub")          # この PC の HF のキャッシュ(bf16 の原本)に左右されない
        p = mock.patch.object(h3cache, "total_ram_gb", return_value=32.0)      # ファイルから流す PC(RAM 48GB 未満)
        self.ram = p.start()
        self.addCleanup(p.stop)

    def cfg(self, int8=True, four_bit=True, conf=None, look=None, env=None, lite=False) -> Settings:
        self.n += 1
        root = self.root / f"pc{self.n}"
        self.pq = root / "h3" / "models" / "prequant"
        self.pq.mkdir(parents=True)
        if int8:
            put_int8(self.pq)
        if four_bit:
            put_4bit(self.pq)
        data = {"components": {"h3": {"dir": str(root / "h3"), **({"env": env} if env else {})}},
                "h3": {k: v for k, v in (("config", conf), ("look", look)) if v}}
        if lite:
            data["edition"] = {"lite": True}
        return Settings(data, root)


class ResolveTest(LightBase):
    def test_int8_users_stay_on_int8_even_after_adding_the_4bit(self):
        for total in (T8, T12, T16, T24):
            for four_bit in (False, True):
                r = h3config.resolve(self.cfg(four_bit=four_bit), total)
                self.assertEqual((r["config"], r["env"], r["warning"], r["available"]), ("best", {}, None, False), (total, four_bit))
                self.assertTrue(r["small"] and r["select"])

    def test_choosing_the_4bit_switches_the_engine_tier(self):
        r = h3config.resolve(self.cfg(conf="light"), T16)
        self.assertEqual((r["config"], r["env"], r["warning"]), ("light", {"H3_PROFILE": "lite"}, None))

    def test_only_4bit_installed_runs_the_4bit_without_a_setting(self):
        r = h3config.resolve(self.cfg(int8=False), T16)
        self.assertEqual((r["config"], r["warning"]), ("light", None))

    def test_a_missing_choice_falls_to_the_other_one_and_says_so(self):
        r = h3config.resolve(self.cfg(four_bit=False, conf="light"), T16)
        self.assertEqual((r["config"], r["env"]), ("best", {}))
        self.assertIn("setup --only h3 --h3-4bit", r["warning"])
        self.assertIn("今までどおり(int8)で起動します", r["warning"])
        r = h3config.resolve(self.cfg(int8=False, conf="best"), T16)           # int8 のフォルダを消した人: 約 133GB の取得を始めない
        self.assertEqual(r["config"], "light")
        self.assertIn("軽くて速い(4bit)で起動します", r["warning"])

    def test_the_4bit_choice_without_any_weights_does_not_fall_to_int8(self):
        r = h3config.resolve(self.cfg(int8=False, four_bit=False, conf="light"), T16)      # setup が途中で止まった人
        self.assertEqual((r["config"], r["select"]), ("light", False))
        self.assertIn("setup --only h3 --h3-4bit", r["warning"])
        r = h3config.resolve(self.cfg(int8=False, four_bit=False), T16)                    # 何も選んでいない: 今までどおり
        self.assertEqual((r["config"], r["env"], r["warning"], r["select"]), ("best", {}, None, False))

    def test_the_4bit_needs_both_safetensors_and_config(self):
        cfg = self.cfg(four_bit=False)
        put_4bit(self.pq, names=h3cache.W4A8_CACHES[:1])
        self.assertFalse(h3config.light_ready(cfg))
        put_4bit(self.pq, state="pruned_ck_w4a8_state.pt")                  # 標準の構成は .pt でよいが、ファイルから流す級は読めない
        (self.pq / h3cache.LITE_BASE_CACHE / h3cache.LITE_STATE).unlink()
        self.assertTrue(h3config.w4a8_ready(cfg))
        self.assertFalse(h3config.light_ready(cfg))

    def test_int8_counts_when_only_the_base_exists_or_the_engine_can_build_it(self):
        cfg = self.cfg(int8=False)
        put_int8(self.pq, (h3cache.BASE_CACHE,))                             # --no-ref の人
        self.assertEqual(h3config.resolve(cfg, T16)["config"], "best")
        cfg = self.cfg(int8=False)
        touch(self.root / "hub" / h3cache.HF_MODEL_DIR / "snapshots" / "r" / "transformer" / "diffusion_pytorch_model-00001-of-00014.safetensors")
        with mock.patch.object(h3cache, "file_streaming", return_value=False):      # RAM の多い Linux: bf16 から起動時に作る
            self.assertEqual(h3config.resolve(cfg, T16)["config"], "best")
        self.assertEqual(h3config.resolve(cfg, T16)["config"], "light")

    def test_a_written_profile_wins(self):
        r = h3config.resolve(self.cfg(conf="light", env={"H3_PROFILE": "8gb"}), T16)
        self.assertEqual((r["config"], r["env"], r["manual"]), ("best", {}, {"H3_PROFILE": "8gb"}))
        self.assertEqual(h3config.resolve(self.cfg(env={"H3_PROFILE": "lite"}), T16)["config"], "light")

    def test_lite_edition_and_28gib_pcs_are_untouched(self):
        r = h3config.resolve(self.cfg(lite=True, conf="light"), T16)
        self.assertEqual((r["small"], r["select"], r["env"]), (False, False, {}))
        r = h3config.resolve(self.cfg(), T32)
        self.assertEqual((r["config"], r["small"], r["select"]), ("standard", False, False))
        r = h3config.resolve(self.cfg(conf="light"), T32)                    # カードを替えた: 未設定とみなす
        self.assertEqual((r["config"], r["saved"]["config"], r["warning"]), ("standard", None, None))
        self.assertFalse(h3config.small_pc(self.cfg(), None))                # 総 VRAM が分からなければ、今までどおり
        self.assertEqual(h3config.resolve(self.cfg(conf="light"), None)["env"], {})

    def test_a_28gib_setting_on_a_small_pc_counts_as_unset(self):
        r = h3config.resolve(self.cfg(conf="standard"), T16)
        self.assertEqual((r["config"], r["saved"]["config"]), ("best", None))

    def test_saving_keeps_the_choice_in_the_local_file(self):
        cfg = self.cfg()
        h3config.save(cfg, "light")
        self.assertIn("config = 'light'", (Path(cfg.root) / "studio.local.toml").read_text(encoding="utf-8"))
        self.assertEqual(h3config.resolve(cfg, T16)["config"], "light")


class EngineEnvTest(LightBase):
    def env(self, cfg, total):
        with mock.patch.object(components, "smi_mib", return_value=total):
            return components.get_spec("h3", cfg).env(cfg.component_dir("h3"), 8611)

    def test_the_engine_env_changes_only_when_chosen(self):
        for total in (T12, T16, T24):
            before = self.env(self.cfg(four_bit=False), total)
            self.assertEqual({**self.env(self.cfg(), total)}, before, total)                         # 4bit を足しただけ: 1 つも変わらない
            self.assertEqual(self.env(self.cfg(conf="light"), total), {**before, "H3_PROFILE": "lite"}, total)

    def test_24gb_overrides_the_16gb_tier(self):
        self.assertEqual(self.env(self.cfg(), T24)["H3_PROFILE"], "16gb")
        self.assertEqual(self.env(self.cfg(conf="light"), T24)["H3_PROFILE"], "lite")

    def test_the_vram_budget_keeps_its_limit(self):
        for conf, prof in ((None, "8gb"), ("light", "lite")):
            with mock.patch.object(components, "smi_mib", return_value=T16):
                env = components.get_spec("h3", self.cfg(conf=conf)).budget_env(12 * GIB)
            self.assertEqual(env["H3_PROFILE"], prof)
            self.assertEqual(env["H3_VRAM_LIMIT_GB"], components.h3_budget_env(12 * GIB)["H3_VRAM_LIMIT_GB"])


class CacheAndStorageTest(LightBase):
    def test_reference_mode_checks_the_4bit_when_it_is_active(self):
        cfg = self.cfg(int8=False)
        st = h3cache.ref_cache_state(cfg, total_mib=T16)
        self.assertTrue(st["needed"] and st["ready"] and st["light"])
        self.assertIsNone(h3cache.ref_cache_hint(st, cfg))
        cfg = self.cfg(int8=False, four_bit=False, conf="light")
        st = h3cache.ref_cache_state(cfg, total_mib=T16)
        self.assertEqual((st["ready"], st["command"]), (False, h3cache.LIGHT_COMMAND))
        hint = h3cache.ref_cache_hint(st, cfg)
        self.assertIn("--only h3 --h3-4bit", str(hint))
        self.assertNotRegex(i18n.tr(str(hint), "en"), JA)

    def test_int8_users_are_still_checked_for_int8(self):
        cfg = self.cfg(four_bit=True)
        touch(cfg.component_dir("h3") / "scripts" / "prepare_lowvram.py")
        st = h3cache.ref_cache_state(cfg, "win32", T16)
        self.assertNotIn("light", st)
        self.assertEqual(Path(st["cache_dir"]).name, h3cache.REF_CACHE)

    def test_the_external_drive_copies_the_4bit_only_when_it_is_active(self):
        for conf, names in ((None, (storage.H3_BASE, storage.H3_REF)), ("light", h3cache.W4A8_CACHES)):
            cfg = self.cfg(conf=conf)
            ext = self.root / f"ext{self.n}"
            (ext / storage.H3_PREQUANT / "te_proj_x").mkdir(parents=True)
            put_int8(ext / storage.H3_PREQUANT)
            put_4bit(ext / storage.H3_PREQUANT)
            cfg.storage = {"external": str(ext), "placement": {"h3": "external"}}
            st = storage.Storage(cfg, plat="linux", vram_mib=lambda: T16, ram_bytes=lambda: 128 * 2 ** 30)
            with mock.patch.object(storage, "is_external", return_value=True), mock.patch.object(storage, "external_root", return_value=ext), \
                    mock.patch.object(storage, "connected", return_value=True):
                for needs, name in zip(("base", "ref"), names):
                    units = st.working_set("h3", needs)
                    self.assertEqual(units[0], f"{storage.H3_PREQUANT}/{name}")
                    self.assertEqual(units[-1], f"{storage.H3_PREQUANT}/te_proj_x")
                self.assertEqual(st.streaming("h3"), conf == "light")        # RAM が多くても、4bit はいつもファイルから流す


class ViewRecordTest(LightBase):
    def test_choices_and_reasons(self):
        v = h3config.view(self.cfg(), T16)
        self.assertEqual([(c["key"], c["label"], c["available"]) for c in v["choices"]],
                         [("best", "今までどおり(int8)", True), ("light", "軽くて速い(4bit)", True)])
        self.assertEqual((v["available"], v["select"], v["finish_choices"], v["look_applies"], v["size_cap"]), (False, True, False, False, None))
        for kw, key, word in (({"four_bit": False}, "light", "--h3-4bit"), ({"int8": False}, "best", "--h3-best")):
            c = next(c for c in h3config.view(self.cfg(**kw), T16)["choices"] if c["key"] == key)
            self.assertEqual((c["available"], c["reason"]), (False, "weights"))
            self.assertIn(word, c["note"])
        self.assertEqual(h3config.view(self.cfg(int8=False, four_bit=False), T16)["choices"], [])
        self.assertNotIn("light", [c["key"] for c in h3config.choices(self.cfg(), T32)])

    def test_everything_shown_has_english(self):
        texts = [h3config.LIGHT_UNREADY, h3config.INT8_UNREADY, h3config.LIGHT_ONLY_SMALL, h3config.SMALL_ONLY, *h3config.SMALL_LABEL.values(), *h3config.SMALL_NOTE.values(),
                 h3config.resolve(self.cfg(four_bit=False, conf="light"), T16)["warning"], h3config.resolve(self.cfg(int8=False, conf="best"), T16)["warning"]]
        for t in texts:
            self.assertNotRegex(i18n.tr(t, "en"), JA, t)

    def test_projects_record_the_model_and_warn_only_when_it_changed(self):
        int8, light = self.cfg(), self.cfg(conf="light")
        self.assertEqual(h3config.record(int8, T16), {"h3_config": "best", "h3_look": "soft", "finish": "standard"})       # 今までと同じ記録
        rec = h3config.record(light, T16)
        self.assertEqual(rec["h3_config"], "light")
        self.assertEqual(h3config.mismatch_warning(rec, light, T16), "")
        self.assertEqual(h3config.mismatch_warning({}, int8, T16), "")
        w = h3config.mismatch_warning({}, light, T16)
        self.assertIn("今までどおり(int8) で作りました", w)
        self.assertIn("今の設定(軽くて速い(4bit))", w)
        self.assertNotRegex(i18n.tr(w, "en"), JA)


class ApiTest(LightBase):
    def use(self, cfg, total=T16, state="stopped", busy=False):
        for name, value in (("settings", cfg), ("_project_in_progress", lambda: False)):
            p = mock.patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.launched = []
        main.app.state.sched = types.SimpleNamespace(total_mib=total, _busy={}, comps={"h3": types.SimpleNamespace(state=state, external=False)},
                                                     is_busy=lambda: busy, launch=lambda kind, name: self.launched.append((kind, name)))
        main.app.state.jobs = types.SimpleNamespace(lane_status=lambda: {"h3": {"running_jobs": [], "queued": 0}})
        return TestClient(main.app)

    def test_switching_stops_only_the_video_engine(self):
        c = self.use(self.cfg(), state="ready")
        r = c.put("/api/h3/settings", json={"config": "light"})
        self.assertEqual((r.status_code, r.json()["config"], r.json()["restarting"]), (200, "light", True))
        self.assertEqual(self.launched, [("stop", "h3")])
        r = c.put("/api/h3/settings", json={"config": "best"})                # いつでも戻せる
        self.assertEqual((r.status_code, r.json()["config"]), (200, "best"))

    def test_not_while_generating(self):
        c = self.use(self.cfg(), state="ready", busy=True)
        self.assertEqual(c.put("/api/h3/settings", json={"config": "light"}).status_code, 409)
        self.assertEqual(self.launched, [])

    def test_refusals(self):
        c = self.use(self.cfg(four_bit=False))
        r = c.put("/api/h3/settings", json={"config": "light"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("--h3-4bit", r.json()["detail"])
        for body in ({"config": "standard"}, {"config": "high48"}, {"look": "crisp"}):
            self.assertEqual(c.put("/api/h3/settings", json=body).status_code, 400, body)
        self.assertEqual(self.use(self.cfg(), T32).put("/api/h3/settings", json={"config": "light"}).status_code, 400)
        self.assertEqual(self.use(self.cfg(lite=True)).put("/api/h3/settings", json={"config": "light"}).status_code, 400)


NOTHING, INT8, FOUR, BOTH = ({"int8": i, "w4a8": w} for i, w in ((False, False), (True, False), (False, True), (True, True)))


class SetupDecisionTest(unittest.TestCase):
    def decide(self, have, answer=False, **kw):
        ask = mock.Mock(return_value=answer)
        t = S.decide_h3_small(have, ask=ask, **kw)
        return (t["int8"], t["w4a8"], t["write_light"]), ask

    def test_a_new_install_asks_once_and_enter_keeps_int8(self):
        got, ask = self.decide(NOTHING, False)
        self.assertEqual(got, (True, False, False))
        ask.assert_called_once_with(S.H3_LIGHT_QUESTION, default=False)
        self.assertEqual(self.decide(NOTHING, True)[0], (False, True, True))

    def test_int8_users_are_never_asked_and_never_switched(self):
        for kw, want in (({}, (True, False, False)), ({"four_bit": True}, (True, True, False)), ({"best": True}, (True, False, False))):
            got, ask = self.decide(INT8, **kw)
            self.assertEqual(got, want)
            ask.assert_not_called()
        self.assertEqual(self.decide(BOTH)[0], (True, True, False))

    def test_flags_and_4bit_only_users(self):
        for have, kw, want in ((NOTHING, {"four_bit": True}, (False, True, True)), (NOTHING, {"best": True}, (True, False, False)),
                               (NOTHING, {"best": True, "four_bit": True}, (True, True, False)), (NOTHING, {"chosen": "light"}, (False, True, True)),
                               (NOTHING, {"chosen": "best"}, (True, False, False)),
                               (FOUR, {}, (False, True, True)), (FOUR, {"best": True}, (True, True, True)), (NOTHING, {"prior": FOUR}, (False, True, True))):
            got, ask = self.decide(have, **kw)
            self.assertEqual(got, want, (have, kw))
            ask.assert_not_called()

    def test_eligibility(self):
        cfg = Settings({"components": {}}, Path("/nonexistent-root"))
        self.assertTrue(S.h3_small_eligible(True, False, T16, cfg))
        for a in ((False, False, T16), (True, True, T16), (True, False, T32), (True, False, None)):
            self.assertFalse(S.h3_small_eligible(*a, cfg), a)
        self.assertFalse(S.h3_small_eligible(True, False, T16, Settings({"components": {}, "edition": {"lite": True}}, Path("/nonexistent-root"))))

    def test_adding_4bit_to_int8_asks_only_for_the_added_space(self):
        both, full = {"int8": True, "w4a8": True}, {"base": True, "ref": True, "w4a8": False}
        self.assertEqual(S.h3_add_need_gib(["h3"], full, both), 35)
        self.assertEqual(S.h3_add_need_gib(["h3"], {**full, "w4a8": True}, both), 0)                          # もう入っている
        self.assertEqual(S.h3_add_need_gib(["h3"], {**full, "ref": False}, both, ref=False), 35)              # --no-ref の人
        for sel, st, tier, kw in ((["h3", "ace"], full, both, {}), (["h3"], {**full, "ref": False}, both, {}), (["h3"], {**full, "base": False}, both, {}),
                                  (["h3"], full, {"int8": True, "w4a8": False}, {}), (["h3"], full, {"int8": False, "w4a8": True}, {}),
                                  (["h3"], full, None, {}), (["h3"], full, both, {"high48": True})):
            self.assertIsNone(S.h3_add_need_gib(sel, st, tier, **kw), (sel, st, tier, kw))
        self.assertIsNone(S.disk_warning(41, True, h3_best=True, h3_add=35))
        self.assertIn("約 35GB", S.disk_warning(20, True, h3_best=True, h3_add=35))
        self.assertIsNone(S.disk_warning(5, True, h3_best=True, h3_add=0))
        self.assertIsNone(S.disk_warning(20, False, h3_add=35))

    def test_disk_estimate_and_lite_to_full_plan(self):
        self.assertIn("120GB", S.disk_warning(110, True, True, h3_light=True))
        self.assertIsNone(S.disk_warning(125, True, True, h3_light=True))
        self.assertIn("165GB", S.disk_warning(125, True, True))
        have = {"h3image": (True, True), "ace": (True, True), "int8_missing": True}
        self.assertTrue(S.plan_full_fetch(have, T16)["video"])                                # ライト版から --full: 今までどおり int8 を取る
        self.assertEqual(S.plan_full_fetch(have, T16, four_bit=True)["pieces"], [])           # --full --h3-4bit: いまの 4bit のまま

    def test_the_small_files_cover_what_the_lite_tier_reads(self):
        code = lite_setup.h3_4bit_small_code() + lite_setup.h3_light_extras_code()
        for repo in lite_setup.H3_SMALL:
            self.assertIn(repo, code)
        self.assertNotIn("8step", code)                                                       # 画の傾向は選べないので取らない
        compile(lite_setup.h3_light_extras_code(), "x", "exec")


class SetupMainTest(unittest.TestCase):
    """main の流れ(16GB の GPU)。取得も変換もしない。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.d = self.root / "minimax-h3"
        touch(self.d / "scripts" / "prepare_lowvram.py")
        touch(self.d / "venv" / "bin" / "python")
        self.pq = self.d / "models" / "prequant"
        self.lines, self.steps = [], []
        self.ask = mock.Mock(return_value=False)
        self.install = mock.Mock(return_value=True)
        env = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.root / "hub")})
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.startswith("H3_")]:
            del os.environ[k]
        for obj, name, value in ((S, "gpu_info", lambda: ("NVIDIA GeForce RTX 4060 Ti", T16)), (S, "say", self.lines.append), (S, "ask_yes", self.ask),
                                 (S, "run_step", lambda step, d: self.steps.append(step) or True), (S, "check_prerequisites", mock.Mock(return_value=True)),
                                 (S, "ensure_h3_skill", mock.Mock()), (S, "sweep_h3_leftovers", mock.Mock()), (S, "offer_shortcut", mock.Mock()),
                                 (S, "print_summary", mock.Mock()), (S.lite_setup, "install_h3_4bit", self.install),
                                 (S.h3cache, "file_streaming", mock.Mock(return_value=True))):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.local = self.root / "studio.local.toml"

    def run_main(self, *argv):
        cfg = Settings({"components": {"h3": {"dir": str(self.d)}}}, self.root)
        with mock.patch.object(S, "load_settings", return_value=cfg):
            return S.main(["--only", "h3", *argv])

    def test_int8_user_without_flags_changes_nothing(self):
        put_int8(self.pq)
        self.assertEqual(self.run_main(), 0)
        self.ask.assert_not_called()
        self.install.assert_not_called()
        self.assertEqual((self.steps, self.local.exists()), ([], False))
        self.assertIn(h3cache.LIGHT_COMMAND, "\n".join(self.lines))                 # 足し方だけ知らせる

    def test_int8_user_adds_the_4bit_and_stays_on_int8(self):
        put_int8(self.pq)
        self.assertEqual(self.run_main("--h3-4bit"), 0)
        self.install.assert_called_once()
        self.assertTrue(self.install.call_args.kwargs["light"] and self.install.call_args.kwargs["want_vae"])
        self.assertFalse(self.local.exists())
        self.assertTrue((self.pq / h3cache.BASE_CACHE / "config.json").exists())
        put_4bit(self.pq)
        self.assertEqual(h3config.resolve(Settings({"components": {"h3": {"dir": str(self.d)}}}, self.root), T16)["config"], "best")

    def test_choosing_the_4bit_skips_int8_and_records_the_choice(self):
        self.ask.return_value = True
        self.assertEqual(self.run_main(), 0)
        self.assertEqual([c.args[0] for c in self.ask.call_args_list], [S.H3_LIGHT_QUESTION])
        self.assertEqual(self.steps, [])
        self.install.assert_called_once()
        self.assertEqual(load_settings(self.root).h3.get("config") if (self.root / "studio.toml").exists() else "light", "light")
        self.assertIn("config = 'light'", self.local.read_text(encoding="utf-8"))
        self.assertTrue(S.check_prerequisites.call_args.kwargs["h3_light"])

    def test_the_choice_is_recorded_before_a_failing_install(self):
        self.install.return_value = False
        self.assertEqual(self.run_main("--h3-4bit"), 1)
        self.assertIn("config = 'light'", self.local.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
