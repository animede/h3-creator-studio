# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""編集タブの書き出しの AI 拡大(studio/upscale.py と /api/upscale/tools)。子プロセスは Python の偽物、道具のファイルは空のファイル。"""
import asyncio
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import config, gpu, i18n, main, mvinstall, upscale
from studio.handlers import edit as eh
from studio.jobs import Job, JobCancelled, JobFailed
from tests.test_mvinstall import FakeProc

JP_RE = r"[぀-ヿ一-鿿]"


def fake_status(realesrgan=True, rtxvsr=False, hint_rtx="GPU の条件", hint_re="未導入", seedvr2=False, hint_sv="SeedVR2 の条件",
                relayvsr=False, hint_rl="RelayVSR の条件", vram_mib=None) -> dict:
    """status() の結果の偽物(テストが resolve に渡す)。auto は SeedVR2 と RelayVSR を選ばない(本物と同じ)。"""
    def m(mid, usable, hint):
        d = upscale.METHODS[mid]
        return {"id": mid, "label": d["ja"], "label_en": d["en"], "scales": list(d["scales"]), "installed": usable, "usable": usable,
                "installable": not usable, "hint": None if usable else hint, "license_url": d["license_url"],
                "kinds": list(d.get("kinds", upscale.KINDS)), "strength": 0.6 if mid == "relayvsr" else None}
    usable = [x for x in upscale.AUTO_ORDER if {"realesrgan": realesrgan, "rtxvsr": rtxvsr}[x]]
    return {"methods": [m("realesrgan", realesrgan, hint_re), m("rtxvsr", rtxvsr, hint_rtx), m("seedvr2", seedvr2, hint_sv),
                        m("relayvsr", relayvsr, hint_rl)], "default": "auto", "vram_mib": vram_mib,
            "auto_method": usable[0] if usable else None}


class FakeSettings:
    def __init__(self, root, **up):
        self.root = Path(root)
        self.components_dir = "components"
        self.upscale = {**config.UPSCALE_DEFAULTS, **up}


class ResolveTest(unittest.TestCase):
    def test_auto_prefers_rtxvsr_then_realesrgan(self):
        both = fake_status(realesrgan=True, rtxvsr=True)
        self.assertEqual(upscale.resolve(None, "auto", 2, 1280, 720, 3840, st=both), {"method": "rtxvsr", "scale": 2, "width": 2560, "height": 1440})
        only_re = fake_status(realesrgan=True, rtxvsr=False)
        self.assertEqual(upscale.resolve(None, "auto", "3", 640, 360, 3840, st=only_re)["method"], "realesrgan")
        self.assertEqual(upscale.resolve(None, "realesrgan", 4, 640, 360, 3840, st=both), {"method": "realesrgan", "scale": 4, "width": 2560, "height": 1440})

    def test_nothing_installed(self):
        with self.assertRaisesRegex(ValueError, "拡大の方式が入っていません。拡大の欄の「入れる」で Real-ESRGAN か RTX Video Super Resolution"):
            upscale.resolve(None, "auto", 2, 1280, 720, 3840, st=fake_status(False, False))

    def test_unusable_method_reports_its_hint(self):
        with self.assertRaisesRegex(ValueError, "^GPU の条件$"):
            upscale.resolve(None, "rtxvsr", 2, 1280, 720, 3840, st=fake_status(True, False))
        with self.assertRaisesRegex(ValueError, "拡大の方式が不明です: waifu"):
            upscale.resolve(None, "waifu", 2, 1280, 720, 3840, st=fake_status())

    def test_bad_scale_and_max_edge(self):
        st = fake_status()
        for bad in (5, 0, -2, "x", 2.5):
            with self.assertRaisesRegex(ValueError, "倍率"):
                upscale.resolve(None, "realesrgan", bad, 1280, 720, 3840, st=st)
        with self.assertRaisesRegex(ValueError, r"拡大後の長辺が 3840px を超えます\(5120×2880\)。大きさを下げてください"):
            upscale.resolve(None, "realesrgan", 4, 1280, 720, 3840, st=st)
        self.assertEqual(upscale.resolve(None, "realesrgan", 3, 1280, 720, 3840, st=st)["width"], 3840)       # ちょうどは通る
        self.assertEqual(upscale.resolve(FakeSettings("/x", max_edge=2000), "realesrgan", 2, 1000, 500, None, st=st)["width"], 2000)   # 上限は設定から
        with self.assertRaisesRegex(ValueError, "2000px"):
            upscale.resolve(FakeSettings("/x", max_edge=2000), "realesrgan", 3, 1000, 500, None, st=st)

    def test_scale_one_or_no_method_means_no_upscale(self):
        for method, scale in ((None, 2), ("", 2), ("auto", 1), ("realesrgan", "1"), ("auto", None), ("auto", "")):
            self.assertIsNone(upscale.resolve(None, method, scale, 1280, 720, 3840, st=fake_status(False, False)), (method, scale))

    def test_seedvr2_is_accepted_but_never_chosen_by_auto(self):
        st = fake_status(realesrgan=False, rtxvsr=False, seedvr2=True)
        self.assertEqual(upscale.resolve(None, "SeedVR2", 2, 512, 512, 3840, st=st), {"method": "seedvr2", "scale": 2, "width": 1024, "height": 1024})
        self.assertEqual(upscale.resolve(None, "seedvr2", 3, 511, 509, 3840, st=st)["width"], 1532)                  # 動画は偶数に
        self.assertEqual(upscale.resolve(None, "seedvr2", 3, 511, 509, 3840, st=st, kind="image")["width"], 1533)
        with self.assertRaisesRegex(ValueError, "^「自動」は時間のかかる SeedVR2 を選びません"):           # SeedVR2 しか入っていなくても auto は選ばない
            upscale.resolve(None, "auto", 2, 512, 512, 3840, st=st)
        all_ = fake_status(realesrgan=True, rtxvsr=True, seedvr2=True)
        self.assertEqual(upscale.resolve(None, "auto", 2, 512, 512, 3840, st=all_)["method"], "rtxvsr")
        with self.assertRaisesRegex(ValueError, "^SeedVR2 の条件$"):
            upscale.resolve(None, "seedvr2", 2, 512, 512, 3840, st=fake_status(seedvr2=False))
        self.assertEqual(upscale.check_params({"method": "seedvr2", "scale": 4}, {"width": 320, "height": 240})["width"], 1280)
        self.assertEqual(upscale.AUTO_ORDER, ("rtxvsr", "realesrgan"))

    def test_check_params(self):
        state = {"width": 640, "height": 360}
        self.assertEqual(upscale.check_params({"method": "RTXVSR", "scale": "2"}, state), {"method": "rtxvsr", "scale": 2, "width": 1280, "height": 720})
        for bad in ("x", {"method": "nope", "scale": 2}, {"method": "realesrgan", "scale": 7}, {"method": "realesrgan", "scale": "a"}):
            with self.assertRaises(ValueError):
                upscale.check_params(bad, state)


class GpuOkTest(unittest.TestCase):
    def test_compute_capability_and_driver(self):
        ok = upscale.rtxvsr_gpu_ok
        for cap in ("7.5", "8.9", "12.0"):
            self.assertEqual(ok(["NVIDIA GeForce RTX 4090", "580.178.04", cap], "linux"), (True, None), cap)
        res = ok(["NVIDIA TITAN V", "580.178.04", "7.0"], "linux")
        self.assertFalse(res[0])
        self.assertIn("NVIDIA TITAN V は RTX Video Super Resolution に対応していません", res[1])
        res = ok(["NVIDIA GeForce RTX 3060", "560.35.03", "8.6"], "linux")
        self.assertFalse(res[0])
        self.assertIn("ドライバが古いです(560.35.03)", res[1])
        self.assertIn("570.190 以降", res[1])
        # Windows と Linux で要るドライバが違う
        self.assertEqual(ok(["RTX 4060", "570.86", "8.9"], "win32"), (True, None))
        self.assertFalse(ok(["RTX 4060", "570.86.15", "8.9"], "linux")[0])
        self.assertIn("570.65 以降", ok(["RTX 4060", "566.36", "8.9"], "win32")[1])
        self.assertTrue(ok(["RTX 4060", "570.65", "8.9"], "win32")[0])
        self.assertTrue(ok(["RTX 4060", "570.190", "8.9"], "linux")[0])

    def test_missing_or_unreadable(self):
        self.assertIn("nvidia-smi", upscale.rtxvsr_gpu_ok(None, "linux")[1])
        self.assertIn("nvidia-smi", upscale.rtxvsr_gpu_ok(["x"], "linux")[1])
        self.assertIn("compute capability", upscale.rtxvsr_gpu_ok(["RTX", "580.1", "[N/A]"], "linux")[1])

    def test_smi_fields_parses_the_first_row_and_tolerates_commas_in_names(self):
        done = types.SimpleNamespace(returncode=0, stdout="NVIDIA RTX PRO 5000, Blackwell, 580.178.04, 12.0\n")
        with mock.patch.object(gpu, "find_nvidia_smi", return_value="/usr/bin/nvidia-smi"), mock.patch.object(gpu.subprocess, "run", return_value=done) as run:
            self.assertEqual(gpu.smi_fields(["name", "driver_version", "compute_cap"]), ["NVIDIA RTX PRO 5000, Blackwell", "580.178.04", "12.0"])
            self.assertIn("--query-gpu=name,driver_version,compute_cap", run.call_args.args[0])
        with mock.patch.object(gpu, "find_nvidia_smi", return_value=None):
            self.assertIsNone(gpu.smi_fields(["name"]))
        bad = types.SimpleNamespace(returncode=6, stdout="")
        with mock.patch.object(gpu, "find_nvidia_smi", return_value="/usr/bin/nvidia-smi"), mock.patch.object(gpu.subprocess, "run", return_value=bad):
            self.assertIsNone(gpu.smi_fields(["compute_cap"]))


class StatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = FakeSettings(self.root)
        self.good = lambda: ["NVIDIA GeForce RTX 4070", "580.178.04", "8.9", "12282"]

    def install(self, method, settings=None, skip=()):
        """道具が入った体にする(Linux と Windows の両方の置き場所に空のファイル。SeedVR2 のモデルは大きさだけある疎なファイル)。"""
        settings = settings or self.settings
        if method == "seedvr2":
            for name, path in (("python", upscale.seedvr2_python(settings, "linux")), ("python", upscale.seedvr2_python(settings, "win32")),
                               ("repo", upscale.seedvr2_repo(settings) / "inference_cli.py"),
                               ("dit", upscale.seedvr2_models(settings) / upscale.SEEDVR2_DIT), ("vae", upscale.seedvr2_models(settings) / upscale.SEEDVR2_VAE)):
                if name in skip:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "wb") as f:
                    if name in ("dit", "vae"):
                        f.truncate(upscale.SEEDVR2_MODEL_MIN_BYTES + 1)
            return
        for plat in ("linux", "win32"):
            p = upscale.realesrgan_exe(settings, plat) if method == "realesrgan" else upscale.rtxvsr_python(settings, plat)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"")

    def test_paths_follow_the_settings(self):
        self.assertEqual(upscale.tools_dir(self.settings), self.root / "components" / "upscale")
        self.assertEqual(upscale.realesrgan_exe(self.settings, "linux"), self.root / "components/upscale/realesrgan/realesrgan-ncnn-vulkan")
        self.assertEqual(upscale.realesrgan_exe(self.settings, "win32").name, "realesrgan-ncnn-vulkan.exe")
        self.assertEqual(upscale.rtxvsr_python(self.settings, "linux"), self.root / "components/upscale/rtxvsr/.venv/bin/python")
        self.assertEqual(upscale.rtxvsr_python(self.settings, "win32"), self.root / "components/upscale/rtxvsr/.venv/Scripts/python.exe")
        sv = self.root / "components/upscale/seedvr2"
        self.assertEqual((upscale.seedvr2_dir(self.settings), upscale.seedvr2_repo(self.settings), upscale.seedvr2_models(self.settings)),
                         (sv, sv / "repo", sv / "models"))
        self.assertEqual(upscale.seedvr2_python(self.settings, "linux"), sv / ".venv/bin/python")
        self.assertEqual(upscale.seedvr2_python(self.settings, "win32"), sv / ".venv/Scripts/python.exe")
        self.assertTrue(upscale.SEEDVR2_SCRIPT.is_file())
        self.assertEqual(len(upscale.SEEDVR2_COMMIT), 40)
        self.assertEqual(upscale.tools_dir(FakeSettings(self.root, tools_dir="/abs/tools")), Path("/abs/tools"))
        self.assertEqual((upscale.max_edge(self.settings), upscale.rtxvsr_quality(FakeSettings(self.root, rtxvsr_quality="high"))), (3840, "HIGH"))
        self.assertTrue(upscale.RTXVSR_SCRIPT.is_file())
        self.assertEqual(set(upscale.REALESRGAN_RELEASE), {"linux", "win32"})

    def test_nothing_installed(self):
        st = upscale.status(self.settings, smi=self.good, plat="linux")
        self.assertEqual((st["default"], st["auto_method"]), ("auto", None))
        self.assertEqual([m["id"] for m in st["methods"]], ["realesrgan", "rtxvsr", "seedvr2", "relayvsr"])
        re_, rtx, sv, rl = st["methods"]
        self.assertEqual(set(re_), {"id", "label", "label_en", "scales", "installed", "usable", "installable", "hint", "license_url", "kinds", "strength"})
        self.assertEqual((re_["label"], re_["label_en"], re_["scales"], re_["installed"], re_["usable"], re_["installable"], re_["license_url"]),
                         ("Real-ESRGAN(アニメ向け)", "Real-ESRGAN (anime)", [2, 3, 4], False, False, True, None))
        self.assertEqual(re_["hint"], "Real-ESRGAN(アニメ向け)が入っていません。拡大の欄の「入れる」で入れてください")
        self.assertEqual((rtx["installed"], rtx["usable"], rtx["installable"]), (False, False, True))
        self.assertIn("NVIDIA の利用条件への同意が要ります", rtx["hint"])
        self.assertEqual(rtx["license_url"], upscale.NVIDIA_LICENSE_URL)
        self.assertEqual((sv["label"], sv["label_en"], sv["scales"], sv["installed"], sv["usable"], sv["installable"], sv["license_url"]),
                         ("SeedVR2(高画質・時間がかかります)", "SeedVR2 (high quality, slow)", [2, 3, 4], False, False, True, None))
        self.assertEqual(sv["hint"], "SeedVR2(高画質・時間がかかります)が入っていません。拡大の欄の「入れる」で入れてください(約 7GB のダウンロードです)")
        self.assertEqual((rl["label"], rl["label_en"], rl["scales"], rl["kinds"], rl["strength"], rl["installed"], rl["usable"], rl["installable"], rl["license_url"]),
                         ("RelayVSR(動画専用・高画質・2 倍)", "RelayVSR (video only, high quality, 2×)", [2], ["video"], 0.6, False, False, True, None))
        self.assertEqual(rl["hint"], "RelayVSR(動画専用・高画質・2 倍)が入っていません。拡大の欄の「入れる」で入れてください(約 13GB のダウンロードです)")
        self.assertEqual([(m["kinds"], m["strength"]) for m in (re_, rtx, sv)], [(["video", "image"], None)] * 3)
        self.assertEqual(st["vram_mib"], 12282)

    def test_installed_and_gpu_conditions(self):
        self.install("realesrgan")
        self.install("rtxvsr")
        st = upscale.status(self.settings, smi=self.good, plat="linux")
        self.assertEqual([(m["installed"], m["usable"], m["hint"]) for m in st["methods"]][:2], [(True, True, None), (True, True, None)])
        self.assertEqual(st["auto_method"], "rtxvsr")
        for fields in (["GTX 1660", "580.1", "7.5"], ["RTX 4090", "580.1", "8.9"], ["RTX PRO 5000", "580.178.04", "12.0"],
                       ["RTX 4090", "580.1", "8.9", "24564"]):                       # 項目が 3 つでも 4 つでも(VRAM は SeedVR2 だけが見る)
            self.assertTrue(upscale.status(self.settings, smi=lambda: fields, plat="linux")["methods"][1]["usable"], fields)
        for fields, needle in ((["TITAN V", "580.1", "7.0"], "対応していません"), (["RTX 3060", "560.35.03", "8.6"], "ドライバが古い"), (None, "nvidia-smi")):
            st = upscale.status(self.settings, smi=lambda: fields, plat="linux")
            rtx = st["methods"][1]
            self.assertEqual((rtx["installed"], rtx["usable"], rtx["installable"]), (True, False, False), fields)
            self.assertIn(needle, rtx["hint"])
            self.assertEqual(st["auto_method"], "realesrgan")
        # 対応しない GPU では、入っていなくても「入れる」を出さない(入れても使えない)
        rtx = upscale.status(FakeSettings(self.root / "other"), smi=lambda: ["TITAN V", "580.1", "7.0"], plat="linux")["methods"][1]
        self.assertEqual((rtx["installed"], rtx["installable"]), (False, False))
        # Windows はドライバの条件が緩い
        self.assertTrue(upscale.status(self.settings, smi=lambda: ["RTX 4060", "570.86", "8.9"], plat="win32")["methods"][1]["usable"])
        self.assertFalse(upscale.status(self.settings, smi=lambda: ["RTX 4060", "570.86", "8.9"], plat="linux")["methods"][1]["usable"])

    def test_seedvr2_installed_and_gpu_conditions(self):
        sv = lambda st: st["methods"][2]
        self.install("seedvr2")
        st = upscale.status(self.settings, smi=self.good, plat="linux")
        self.assertEqual((sv(st)["installed"], sv(st)["usable"], sv(st)["installable"], sv(st)["hint"]), (True, True, False, None))
        self.assertIsNone(st["auto_method"])                                          # SeedVR2 だけ使えても auto は選ばない
        for fields in (["RTX 2060", "580.1", "7.5", "6144"], ["RTX 3050 6GB", "580.1", "8.6", "5938"], ["RTX PRO 5000", "580.1", "12.0", "48935"]):
            self.assertTrue(sv(upscale.status(self.settings, smi=lambda: fields, plat="linux"))["usable"], fields)
        for fields, needle in ((["GTX 1080 Ti", "580.1", "6.1", "11264"], "GTX 1080 Ti は SeedVR2 に対応していません(RTX 20 / GTX 16 以降"),
                               (["RTX 3050 Laptop", "580.1", "8.6", "4096"], "RTX 3050 Laptop の VRAM(4.0GB)では SeedVR2 を動かせません(6GB 以上が要ります)"),
                               (["RTX 4070", "580.1", "8.9"], "NVIDIA の GPU の情報を読めません"), (None, "SeedVR2 は NVIDIA の GPU だけで使えます"),
                               (["RTX", "580.1", "[N/A]", "8192"], "compute capability"), (["RTX", "580.1", "8.9", "[N/A]"], "GPU のメモリの量を読めません")):
            m = sv(upscale.status(self.settings, smi=lambda: fields, plat="linux"))
            self.assertEqual((m["installed"], m["usable"], m["installable"]), (True, False, False), fields)     # 入っていても、この GPU では使えない
            self.assertIn(needle, m["hint"])
        # 対応しない GPU では、入っていなくても「入れる」を出さない
        m = sv(upscale.status(FakeSettings(self.root / "none"), smi=lambda: ["GTX 1080", "580.1", "6.1", "8192"], plat="linux"))
        self.assertEqual((m["installed"], m["installable"]), (False, False))
        # 途中で止まった導入(モデルが無い・小さすぎる)は「入れる」でやり直す
        half = FakeSettings(self.root / "half")
        self.install("seedvr2", half, skip=("dit",))
        m = sv(upscale.status(half, smi=self.good, plat="linux"))
        self.assertEqual((m["installed"], m["usable"], m["installable"]), (False, False, True))
        self.assertEqual(m["hint"], "SeedVR2(高画質・時間がかかります)の導入が途中で止まっています。拡大の欄の「入れる」でもう一度入れてください(続きから入れます)")
        (upscale.seedvr2_models(half) / upscale.SEEDVR2_DIT).write_bytes(b"x" * 10)
        self.assertEqual(upscale.seedvr2_missing(half, "linux"), ["dit"])
        self.assertEqual(upscale.seedvr2_missing(self.settings, "linux"), [])

    def test_one_nvidia_smi_call_for_both_nvidia_methods(self):
        smi = mock.Mock(return_value=self.good())
        upscale.status(self.settings, smi=smi, plat="linux")
        self.assertEqual(smi.call_count, 1)
        self.assertEqual(upscale.SMI_FIELDS, ["name", "driver_version", "compute_cap", "memory.total"])

    def test_realesrgan_folder_without_executable(self):
        upscale.realesrgan_dir(self.settings).mkdir(parents=True)
        re_ = upscale.status(self.settings, smi=self.good, plat="linux")["methods"][0]
        self.assertEqual((re_["installed"], re_["usable"], re_["installable"]), (False, False, True))
        self.assertIn("実行ファイル(Vulkan)が見つかりません", re_["hint"])

    def test_hints_have_english(self):
        self.install("rtxvsr")
        half = FakeSettings(self.root / "half")
        self.install("seedvr2", half, skip=("vae",))
        for settings in (FakeSettings(self.root / "none"), half):
            for fields in (self.good(), ["TITAN V", "580.1", "7.0", "12288"], ["RTX 3060", "560.35.03", "8.6", "12288"], None, ["RTX", "580.1", "[N/A]"],
                           ["RTX 3050", "580.1", "8.6", "4096"], ["RTX", "580.1", "8.6", "x"]):
                for m in upscale.status(settings, smi=lambda: fields, plat="linux")["methods"]:
                    if m["hint"]:
                        self.assertNotRegex(i18n.tr(m["hint"], "en"), JP_RE, m["hint"])
                    self.assertNotRegex(i18n.tr(m["label"], "en"), JP_RE, m["label"])
        for text in (upscale.MSG_WAIT_GPU, upscale.MSG_WAIT_UPSCALE, upscale.MSG_VACATE, upscale.MSG_SEEDVR2_OOM,
                     "AI 拡大(SeedVR2)が GPU を使っています", upscale._msg_upscaling("SeedVR2", 2, 0.4), "拡大の準備をしています(SeedVR2 ×3)",
                     "拡大に失敗しました(入力の変換、ffmpeg): x", "拡大が 30 分以上進まないので止めました(python)"):
            self.assertNotRegex(i18n.tr(text, "en"), JP_RE, text)
        with self.assertRaises(ValueError) as cm:
            upscale.resolve(None, "auto", 2, 512, 512, 3840, st=fake_status(False, False, seedvr2=True))
        self.assertNotRegex(i18n.tr(str(cm.exception), "en"), JP_RE)


class HelpersTest(unittest.TestCase):
    def test_argv_builders(self):
        argv = upscale.realesrgan_argv("/t/realesrgan/realesrgan-ncnn-vulkan", "/w/in", "/w/out", 2)
        self.assertEqual(argv, ["/t/realesrgan/realesrgan-ncnn-vulkan", "-i", "/w/in", "-o", "/w/out", "-n", "realesr-animevideov3", "-s", "2", "-f", "png",
                                "-m", "/t/realesrgan/models"])
        argv = upscale.rtxvsr_argv("/t/.venv/bin/python", "/v/src.mp4", "/w/video_only.mp4", 3)
        self.assertEqual(argv, ["/t/.venv/bin/python", str(upscale.RTXVSR_SCRIPT), "/v/src.mp4", "/w/video_only.mp4", "--scale", "3", "--quality", "ULTRA"])
        self.assertEqual(upscale.rtxvsr_argv("py", "s", "t", 4, "HIGH")[-1], "HIGH")
        ex = upscale.extract_args("ffmpeg", "/v/src.mp4", "/w/in")
        self.assertEqual((ex[0], ex[ex.index("-i") + 1], ex[-1]), ("ffmpeg", "/v/src.mp4", str(Path("/w/in") / "%06d.png")))
        self.assertIn("-progress", ex)
        enc = upscale.encode_args("ffmpeg", "/w/out", "/v/src.mp4", "/v/dst.mp4.part", 29.97)
        self.assertEqual(enc[enc.index("-framerate") + 1], "29.97")
        self.assertEqual(enc[enc.index("-i") + 1], str(Path("/w/out") / "%06d.png"))
        self.assertEqual(enc[enc.index("-i", enc.index("-i") + 1) + 1], "/v/src.mp4")
        for flag, value in (("-map", "0:v"), ("-c:v", "libx264"), ("-crf", "14"), ("-preset", "medium"), ("-pix_fmt", "yuv420p"), ("-c:a", "copy"), ("-f", "mp4")):
            self.assertIn(value, enc[enc.index(flag):enc.index(flag) + 3], flag)
        self.assertIn("1:a?", enc)
        self.assertIn("-shortest", enc)
        self.assertEqual(enc[-1], "/v/dst.mp4.part")
        self.assertEqual(upscale.encode_args("f", "o", "s", "d", 24)[upscale.encode_args("f", "o", "s", "d", 24).index("-framerate") + 1], "24")
        mux = upscale.mux_args("ffmpeg", "/w/video_only.mp4", "/v/src.mp4", "/v/dst.mp4.part")
        self.assertEqual((mux[mux.index("-i") + 1], mux[mux.index("-c") + 1], mux[-1]), ("/w/video_only.mp4", "copy", "/v/dst.mp4.part"))
        self.assertIn("1:a?", mux)
        self.assertEqual(mux[mux.index("-f") + 1], "mp4")

    def test_parse_progress_and_frames(self):
        self.assertEqual(upscale.parse_progress("progress 12/124"), (12, 124))
        self.assertEqual(upscale.parse_progress("progress 124/124\n"), (124, 124))
        for line in ("done", "progress", "progress x/y", "encoder h264_nvenc", "", None):
            self.assertIsNone(upscale.parse_progress(line), line)
        self.assertEqual(upscale.ffmpeg_frame("frame=42\n"), 42)
        for line in ("frame=N/A", "out_time=1", "", "fps=12"):
            self.assertIsNone(upscale.ffmpeg_frame(line), line)

    def test_upscaled_path_numbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "edit_abc.mp4"
            self.assertEqual(upscale.upscaled_path(dest, 2), Path(tmp) / "edit_abc_x2.mp4")
            (Path(tmp) / "edit_abc_x2.mp4").write_bytes(b"x")
            self.assertEqual(upscale.upscaled_path(dest, 2), Path(tmp) / "edit_abc_x2_2.mp4")
            (Path(tmp) / "edit_abc_x2_2.mp4").write_bytes(b"x")
            self.assertEqual(upscale.upscaled_path(dest, 2), Path(tmp) / "edit_abc_x2_3.mp4")
            self.assertEqual(upscale.upscaled_path(dest, 4), Path(tmp) / "edit_abc_x4.mp4")
            self.assertEqual(upscale.upscaled_path(Path(tmp) / "edit_abc_2.mp4", 3), Path(tmp) / "edit_abc_2_x3.mp4")

    def test_gpu_busy(self):
        self.assertFalse(upscale.gpu_busy(types.SimpleNamespace(sched=None)))
        self.assertFalse(upscale.gpu_busy(types.SimpleNamespace(sched=types.SimpleNamespace())))
        self.assertFalse(upscale.gpu_busy(types.SimpleNamespace(sched=types.SimpleNamespace(_busy={}))))
        self.assertFalse(upscale.gpu_busy(types.SimpleNamespace(sched=types.SimpleNamespace(_busy={"h3": 0}))))
        self.assertTrue(upscale.gpu_busy(types.SimpleNamespace(sched=types.SimpleNamespace(_busy={"h3": 1}))))


class RunTest(unittest.TestCase):
    """本物の _run を、子プロセスの代わりの Python で動かす(進み・失敗・中止)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        p = mock.patch.object(upscale, "POLL_S", 0.05)
        p.start()
        self.addCleanup(p.stop)

    def script(self, body: str) -> list:
        return [sys.executable, "-c", "import sys, time\n" + body]

    def job(self) -> Job:
        return Job(id="ju", tab="edit", kind="edit.export", params={})

    def test_stdout_lines_tick_and_stderr_tail(self):
        lines, ticks, job, procs = [], [], self.job(), {}
        body = "print('progress 1/4', flush=True)\nprint('warn', file=sys.stderr, flush=True)\ntime.sleep(0.2)\nprint('progress 4/4', flush=True)\nprint('last', file=sys.stderr)\n"
        code, tail = upscale._run(job, self.script(body), procs, on_line=lines.append, tick=lambda: ticks.append(1))
        self.assertEqual((code, lines, tail), (0, ["progress 1/4", "progress 4/4"], "warn\nlast"))
        self.assertGreaterEqual(len(ticks), 2)
        self.assertEqual(procs, {})

    def test_failure_code_and_tail_and_missing_executable(self):
        code, tail = upscale._run(self.job(), self.script("print('bad thing', file=sys.stderr)\nsys.exit(3)\n"), {})
        self.assertEqual((code, tail), (3, "bad thing"))
        with self.assertRaisesRegex(JobFailed, "拡大に失敗しました: ffmpeg-xyz を起動できません"):
            upscale._run(self.job(), ["/nonexistent/ffmpeg-xyz"], {})
        with self.assertRaises(JobFailed) as cm:
            upscale._check(3, "a\nlast line", self.dir / "nope.mp4", "Real-ESRGAN(アニメ向け)")
        self.assertEqual((cm.exception.message, cm.exception.log_tail), ("拡大に失敗しました(Real-ESRGAN(アニメ向け)): last line", "a\nlast line"))
        empty = self.dir / "empty.mp4"
        empty.write_bytes(b"")
        with self.assertRaisesRegex(JobFailed, "終了コード 0"):
            upscale._check(0, "", empty, "x")

    def test_cancel_kills_the_registered_process(self):
        job, result = self.job(), {}

        def run():
            try:
                upscale._run(job, self.script("print('progress 1/9', flush=True)\ntime.sleep(60)\n"), eh._procs)
            except Exception as e:  # noqa: BLE001
                result["error"] = e
        t = threading.Thread(target=run)
        t.start()
        deadline = time.monotonic() + 10
        while job.id not in eh._procs and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn(job.id, eh._procs)
        job.cancel_requested = True
        asyncio.run(eh.cancel_ffmpeg(job, None))               # 編集の既存の中止の口が、同じ _procs から止める
        t.join(15)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(result.get("error"), JobCancelled)
        self.assertEqual(eh._procs, {})

    def test_cancel_before_start(self):
        job = self.job()
        job.cancel_requested = True
        with self.assertRaises(JobCancelled):
            upscale._run(job, self.script("time.sleep(60)\n"), {})

    def test_stall_is_stopped(self):
        with mock.patch.object(upscale, "STALL_S", 0.2):
            with self.assertRaisesRegex(JobFailed, "進まないので止めました"):
                upscale._run(self.job(), self.script("time.sleep(60)\n"), {})


class FakeRun:
    """upscale._run の代わり: 段ごとに、ffmpeg なら出力のファイルを書き、Real-ESRGAN ならコマを拡大した体で out に写し、道具の Python なら進みの行を流す。"""

    def __init__(self, frames=5, fail_at=None, short=False, rc_tail="boom"):
        self.frames, self.fail_at, self.short, self.rc_tail = frames, fail_at, short, rc_tail
        self.calls, self.messages = [], []

    def __call__(self, job, argv, procs, on_line=None, tick=None, env=None):
        self.calls.append(list(argv))
        step = len(self.calls)
        if self.fail_at == step:
            return 1, self.rc_tail
        if argv[0] == "ffmpeg" and "%06d.png" in argv[-1]:                                 # コマの取り出し
            Path(argv[-1]).parent.mkdir(parents=True, exist_ok=True)
            for n in range(1, self.frames + 1):
                (Path(argv[-1]).parent / f"{n:06d}.png").write_bytes(b"png")
        elif argv[0] == "ffmpeg":                                                             # 動画の作成・音声の結合
            if on_line is not None:
                on_line("frame=2")
                self.messages.append(job.message)
            Path(argv[-1]).write_bytes(b"mp4")
        elif argv[0].endswith("realesrgan-ncnn-vulkan"):
            out = Path(argv[argv.index("-o") + 1])
            for n in range(1, self.frames + (0 if not self.short else -2) + 1):
                (out / f"{n:06d}.png").write_bytes(b"big")
                tick()
                self.messages.append(job.message)
        else:                                                                                 # 道具の Python
            on_line("encoder h264_nvenc")
            on_line(f"progress 3/{self.frames}")
            self.messages.append(job.message)
            Path(argv[3]).write_bytes(b"video")
        return 0, ""


class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "video" / "edit_p.mp4"
        self.src.parent.mkdir()
        self.src.write_bytes(b"src")
        self.dst = self.root / "video" / "edit_p_x2.mp4"
        self.work = self.root / "edit" / "p" / "upscale"
        self.job = Job(id="jr", tab="edit", kind="edit.export", params={})

    def test_realesrgan_pipeline(self):
        fake = FakeRun(frames=4)
        with mock.patch.object(upscale, "_run", fake):
            out = upscale.run_realesrgan(self.job, "/t/realesrgan-ncnn-vulkan", self.src, self.dst, 2, 24, self.work, "ffmpeg", {})
        self.assertEqual((out, self.dst.read_bytes()), (self.dst, b"mp4"))
        self.assertEqual([c[0] for c in fake.calls], ["ffmpeg", "/t/realesrgan-ncnn-vulkan", "ffmpeg"])
        self.assertEqual(fake.calls[0][-1], str(self.work / "in" / "%06d.png"))
        self.assertEqual(fake.calls[1][fake.calls[1].index("-s") + 1], "2")
        self.assertEqual(fake.calls[2][-1], str(self.dst) + ".part")
        self.assertEqual(fake.messages[:4], [f"拡大しています(Real-ESRGAN(アニメ向け) ×2) {p}%" for p in (25, 50, 75, 100)])
        self.assertEqual(fake.messages[4], "拡大した動画を作っています 50%")
        self.assertFalse(self.work.exists())                                                 # コマのフォルダは消す
        self.assertFalse((self.root / "video" / "edit_p_x2.mp4.part").exists())
        self.assertEqual(self.job.progress, 0.945)                                                # 動画の作成が frame=2/4 まで進んだ所(0.9〜0.99)

    def test_realesrgan_failures_clean_up(self):
        for fail_at, needle in ((1, "コマの取り出し、ffmpeg"), (2, "Real-ESRGAN(アニメ向け)"), (3, "動画の作成、ffmpeg")):
            fake = FakeRun(frames=3, fail_at=fail_at, rc_tail="line1\nthe reason")
            with mock.patch.object(upscale, "_run", fake), self.assertRaises(JobFailed) as cm:
                upscale.run_realesrgan(self.job, "/t/realesrgan-ncnn-vulkan", self.src, self.dst, 2, 24, self.work, "ffmpeg", {})
            self.assertEqual(cm.exception.message, f"拡大に失敗しました({needle}): the reason", fail_at)
            self.assertEqual(cm.exception.log_tail, "line1\nthe reason")
            self.assertFalse(self.work.exists())
            self.assertFalse(self.dst.exists())
            self.assertFalse((self.root / "video" / "edit_p_x2.mp4.part").exists())
        with mock.patch.object(upscale, "_run", FakeRun(frames=4, short=True)), self.assertRaisesRegex(JobFailed, r"拡大できたコマが足りません\(2/4\)"):
            upscale.run_realesrgan(self.job, "/t/realesrgan-ncnn-vulkan", self.src, self.dst, 2, 24, self.work, "ffmpeg", {})
        with mock.patch.object(upscale, "_run", FakeRun(frames=0)), self.assertRaisesRegex(JobFailed, "コマを取り出せませんでした"):
            upscale.run_realesrgan(self.job, "/t/realesrgan-ncnn-vulkan", self.src, self.dst, 2, 24, self.work, "ffmpeg", {})

    def test_rtxvsr_pipeline(self):
        fake = FakeRun(frames=6)
        with mock.patch.object(upscale, "_run", fake):
            out = upscale.run_rtxvsr(self.job, "/t/.venv/bin/python", self.src, self.dst, 3, 24, self.work, "ffmpeg", {}, "HIGH")
        self.assertEqual((out, self.dst.read_bytes()), (self.dst, b"mp4"))
        py, mux = fake.calls
        self.assertEqual(py[:4], ["/t/.venv/bin/python", str(upscale.RTXVSR_SCRIPT), str(self.src), str(self.work / "video_only.mp4")])
        self.assertEqual(py[py.index("--quality") + 1], "HIGH")
        self.assertEqual((mux[0], mux[mux.index("-i") + 1], mux[-1]), ("ffmpeg", str(self.work / "video_only.mp4"), str(self.dst) + ".part"))
        self.assertEqual(fake.messages[0], "拡大しています(RTX Video Super Resolution ×3) 50%")
        self.assertFalse(self.work.exists())
        self.dst.unlink()
        fake = FakeRun(frames=6, fail_at=1, rc_tail="error: CUDA の GPU が見えません")
        with mock.patch.object(upscale, "_run", fake), self.assertRaises(JobFailed) as cm:
            upscale.run_rtxvsr(self.job, "/t/.venv/bin/python", self.src, self.dst, 2, 24, self.work, "ffmpeg", {})
        self.assertEqual(cm.exception.message, "拡大に失敗しました(RTX Video Super Resolution): error: CUDA の GPU が見えません")
        self.assertFalse(self.dst.exists())
        self.assertFalse(self.work.exists())


class ToolsApiTest(unittest.TestCase):
    """GET /api/upscale/tools と POST /api/upscale/tools/install(導入の子プロセスは偽物)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.procs = []

        def popen(argv, **kw):
            p = FakeProc()
            self.procs.append(p)
            self.argv = argv
            return p
        saved = getattr(main.app.state, "installers", None)
        self.addCleanup(lambda: setattr(main.app.state, "installers", saved))
        main.app.state.installers = {}
        for mid, m in upscale.METHODS.items():
            main.app.state.installers[m["target"]] = mvinstall.ToolsInstaller(m["target"], m["install_args"], popen=popen, log_path=Path(tmp.name) / f"{mid}.log")
        self.addCleanup(lambda: [p.release() for p in self.procs])
        p = mock.patch.object(upscale, "status", return_value=fake_status(realesrgan=False, rtxvsr=False))
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def test_get_shape(self):
        js = self.client.get("/api/upscale/tools").json()
        self.assertEqual(set(js), {"methods", "default", "auto_method", "vram_mib", "installing", "progress_text", "error", "max_edge"})
        self.assertEqual((js["default"], js["auto_method"], js["installing"], js["progress_text"], js["error"]), ("auto", None, None, None, None))
        self.assertEqual(js["max_edge"], upscale.max_edge(main.settings))
        self.assertEqual([m["id"] for m in js["methods"]], ["realesrgan", "rtxvsr", "seedvr2", "relayvsr"])
        self.assertEqual(set(js["methods"][0]), {"id", "label", "label_en", "scales", "installed", "usable", "installable", "hint", "license_url", "kinds", "strength"})
        en = self.client.get("/api/upscale/tools", headers={"Accept-Language": "en"}).json()
        self.assertEqual(en["methods"][0]["label"], "Real-ESRGAN (anime)")                       # label は訳す項目
        self.assertEqual(en["methods"][2]["label"], "SeedVR2 (high quality, slow)")

    def test_install_validation(self):
        r = self.client.post("/api/upscale/tools/install", json={"method": "waifu"})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "拡大の方式が不明です: waifu"))
        r = self.client.post("/api/upscale/tools/install", json={"method": "rtxvsr"})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "NVIDIA の利用条件への同意が必要です"))
        r = self.client.post("/api/upscale/tools/install", json={"method": "rtxvsr", "accept_license": False}, headers={"Accept-Language": "en"})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "You must accept NVIDIA's license terms"))
        self.assertEqual(self.procs, [])

    def test_install_realesrgan_then_conflict_then_done(self):
        r = self.client.post("/api/upscale/tools/install", json={"method": "realesrgan"})
        self.assertEqual(r.status_code, 202, r.text)
        js = r.json()
        self.assertEqual((js["installing"], js["error"]), ("realesrgan", None))
        self.assertEqual(self.argv[1:], [str(mvinstall.SETUP_PY), "--only", "upscale-realesrgan", "--no-models"])
        r = self.client.post("/api/upscale/tools/install", json={"method": "rtxvsr", "accept_license": True})      # 別の方式でも、導入中なら 409
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"], "拡大の道具(Real-ESRGAN)を入れている最中です。終わるまでお待ちください")
        r = self.client.post("/api/upscale/tools/install", json={"method": "realesrgan"}, headers={"Accept-Language": "en"})
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "Installing the upscaling tool (Real-ESRGAN). Please wait until it finishes"))
        for _ in range(100):
            if self.client.get("/api/upscale/tools").json()["progress_text"] == "done":
                break
            time.sleep(0.01)
        self.assertEqual(self.client.get("/api/upscale/tools").json()["installing"], "realesrgan")
        self.procs[0].release()
        main.app.state.installers["upscale-realesrgan"]._thread.join(5)
        js = self.client.get("/api/upscale/tools").json()
        self.assertEqual((js["installing"], js["progress_text"], js["error"]), (None, None, None))

    def test_install_rtxvsr_passes_the_license_flag_and_reports_failure(self):
        r = self.client.post("/api/upscale/tools/install", json={"method": "rtxvsr", "accept_license": True})
        self.assertEqual((r.status_code, r.json()["installing"]), (202, "rtxvsr"))
        self.assertEqual(self.argv[1:], [str(mvinstall.SETUP_PY), "--only", "upscale-rtxvsr", "--no-models", "--accept-nvidia-license"])
        self.procs[0].rc = 2
        self.procs[0].release()
        main.app.state.installers["upscale-rtxvsr"]._thread.join(5)
        js = self.client.get("/api/upscale/tools").json()
        self.assertEqual((js["installing"], js["error"]),
                         (None, "拡大の道具(RTX Video Super Resolution)を入れられませんでした(終了コード 2)。logs/upscale-rtxvsr-install.log を見てください"))
        en = self.client.get("/api/upscale/tools", headers={"Accept-Language": "en"}).json()
        self.assertEqual(en["error"], "Could not install the upscaling tool (RTX Video Super Resolution) (exit code 2). See logs/upscale-rtxvsr-install.log")


# SeedVR2 の CLI の実際のログ(2026-11-29、8GB に絞った 512² → 1024²)から抜いた行
SEEDVR2_LOG = [
    ("[00:15:59.588] 🎬   Input: 124 frames, 512x512px → Output: 1024x1024px (shortest edge: 1024px)", None),
    ("[00:15:59.588] 🎬   Batch size: 21, Temporal overlap: 4, Seed: 42, Channels: RGB", None),
    ("[00:15:59.589]  ━━━━━━━━ Phase 1: VAE encoding ━━━━━━━━", 0.0),
    ("[00:15:59.783] 🎨 Encoding batch 1/8", 0.0),
    ("[00:16:24.015] 🎨 Encoding batch 8/8", 0.175),
    ("[00:16:25.042]  ━━━━━━━━ Phase 2: DiT upscaling ━━━━━━━━", 0.2),
    ("[00:16:25.067] 🔀 BlockSwap: 32/32 transformer blocks + I/O components offloaded to CPU", None),
    ("[00:16:38.937] 🎬 Upscaling batch 5/8", 0.3),
    ("EulerSampler: 100%|██████████| 1/1 [00:03<00:00,  3.29s/it]", None),
    ("[00:16:50.819]  ━━━━━━━━ Phase 3: VAE decoding ━━━━━━━━", 0.4),
    ("[00:17:41.549] 🎨 Decoding batch 6/8", 0.725),
    ("[00:18:05.805]  ━━━━━━━━ Phase 4: Post-processing ━━━━━━━━", 0.92),
    ("[00:18:06.502] 📹 Post-processing batch 3/8", 0.9275),
    ("[00:18:08.146] 🎬 Output assembled: 124 frames (152 computed with 28 overlap removed), Resolution: 1024x1024px, Channels: RGB", None),
    ("[00:18:09.192] ✅ All upscaling processes completed successfully in 129.99s", 0.95),
    ("[00:18:09.192] ⭐💝 https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler", None),
]


class SeedVR2MemoryTest(unittest.TestCase):
    """大きな出力・長い動画: 重みの置き方は空き VRAM そのもので、PC のメモリはチャンクで抑える(2026-11-29、2560×3200 の 720 コマで RAM 88GB → 強制終了)。"""
    G = 1024 ** 3

    def test_weights_follow_raw_free_vram_not_output_size(self):
        args, _, _ = upscale.seedvr2_args(46 * 1024, "video", 2560, 3200, 80 * self.G, 720)
        self.assertIn("--batch_size", args)
        self.assertEqual(args[args.index("--batch_size") + 1], "13")          # 大きな出力なので、バッチは小さな段
        self.assertNotIn("--dit_offload_device", args)                        # でも 48GB なので重みは GPU に置いたまま
        self.assertNotIn("--blocks_to_swap", args)
        args, _, _ = upscale.seedvr2_args(6 * 1024, "video", 1024, 1024, 8 * self.G, 120)
        self.assertIn("--blocks_to_swap", args)                               # 小さな GPU は今までどおり

    def test_chunk_from_available_ram(self):
        # 2560×3200 は 1 コマ約 131MB。空き 80GB → 1 チャンク 24GiB(上限)→ 196 コマ → batch 13 の倍数で 195
        self.assertEqual(upscale.seedvr2_chunk(2560, 3200, 13, 80 * self.G, 720), 195)
        self.assertEqual(upscale.seedvr2_chunk(1280, 1600, 13, 8 * self.G, 720), 65)          # 空きの少ない PC: 2GB の下限 → 65 コマ
        self.assertIsNone(upscale.seedvr2_chunk(1024, 1024, 61, 80 * self.G, 124))           # 全部収まれば分けない
        self.assertEqual(upscale.seedvr2_chunk(3840, 2160, 61, 1 * self.G, 720), 61)          # 少なくとも 1 バッチ
        args, _, _ = upscale.seedvr2_args(46 * 1024, "video", 2560, 3200, 80 * self.G, 720)
        self.assertEqual(args[args.index("--chunk_size") + 1], "195")
        args, _, _ = upscale.seedvr2_args(46 * 1024, "image", 2560, 3200, 80 * self.G, None)
        self.assertNotIn("--chunk_size", args)

    def test_progress_spans_chunks(self):
        self.assertEqual(upscale.parse_seedvr2_chunk("[00:01] 🎬 Chunk 2/4: 182 new + 4 context frames"), (2, 4))
        self.assertIsNone(upscale.parse_seedvr2_chunk("Decoding batch 2/8"))
        self.assertEqual(upscale.seedvr2_overall((1, 4), 0.0), 0.0)
        self.assertEqual(upscale.seedvr2_overall((2, 4), 0.0), round(0.95 / 4, 4))
        self.assertEqual(upscale.seedvr2_overall((4, 4), 0.475), round(0.95 * 3.5 / 4, 4))
        self.assertEqual(upscale.seedvr2_overall((4, 4), 0.95), 0.95)
        self.assertEqual(upscale.seedvr2_overall((1, 1), 0.4), 0.4)                         # 分けないときは今までどおり

    def test_reason_skips_exit_warnings_and_names_the_kill(self):
        warn = ("/usr/lib/python3.12/multiprocessing/resource_tracker.py:254: UserWarning: resource_tracker: There appear to be 1 leaked semaphore objects\n"
                "  warnings.warn('resource_tracker: There appear to be %d '")
        self.assertIn("PC のメモリが足りなかった", upscale.seedvr2_reason([], warn, -9))
        self.assertIn("PC のメモリが足りなかった", upscale.last_reason(warn, 137))
        self.assertEqual(upscale.last_reason("RuntimeError: boom\n" + warn, 1), "RuntimeError: boom")
        self.assertEqual(upscale.last_reason(warn, 1), "終了コード 1")


class SeedVR2ArgsTest(unittest.TestCase):
    def tier_of(self, free_mib, kind="video"):
        args, vae, env = upscale.seedvr2_args(free_mib, kind, 1024, 1024)
        opt = lambda flag: args[args.index(flag) + 1] if flag in args else None
        return {"batch": opt("--batch_size"), "vae": vae, "env": env, "tile": opt("--vae_decode_tile_size"), "swap": opt("--blocks_to_swap"),
                "offload": opt("--dit_offload_device"), "overlap": opt("--temporal_overlap"), "args": args}

    def test_tiers_by_free_vram_at_each_boundary(self):
        expand = {"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}
        G = 1024
        cases = [(48 * G, ("61", 2.0, {}, None, None, None)), (40 * G, ("61", 2.0, {}, None, None, None)),
                 (40 * G - 1, ("29", 0.5, expand, None, None, None)), (20 * G, ("29", 0.5, expand, None, None, None)),
                 (20 * G - 1, ("21", 0.5, expand, "768", None, None)), (16 * G, ("21", 0.5, expand, "768", None, None)),    # 16GB 以上は重みを逃がさない
                 (16 * G - 1, ("21", 0.5, expand, "768", None, "cpu")), (10 * G, ("21", 0.5, expand, "768", None, "cpu")),
                 (10 * G - 1, ("21", 0.5, expand, "512", "32", "cpu")), (7 * G, ("21", 0.5, expand, "512", "32", "cpu")),
                 (7 * G - 1, ("13", 0.5, expand, "384", "32", "cpu")), (3000, ("13", 0.5, expand, "384", "32", "cpu")),
                 (None, ("21", 0.5, expand, "512", "32", "cpu"))]          # 測れなければ 7〜10GB の段
        for free, (batch, vae, env, tile, swap, offload) in cases:
            t = self.tier_of(free)
            self.assertEqual((t["batch"], t["vae"], t["env"], t["tile"], t["swap"], t["offload"]), (batch, vae, env, tile, swap, offload), free)
            self.assertEqual(int(t["batch"]) % 4, 1)                                       # CLI のバッチは 4n+1
            if tile:
                self.assertEqual(t["tile"], t["args"][t["args"].index("--vae_encode_tile_size") + 1])
                self.assertIn("--vae_encode_tiled", t["args"])
                self.assertIn("--vae_decode_tiled", t["args"])
            if swap:
                self.assertIn("--swap_io_components", t["args"])
                self.assertEqual(t["args"][t["args"].index("--vae_offload_device") + 1], "cpu")
        self.assertEqual([upscale.seedvr2_tier(x) for x in (None, 0, 7 * 1024, 64 * 1024)], [3, 4, 3, 0])

    def test_large_outputs_discount_the_free_vram_by_pixels(self):
        G = 1024
        # 24GB の GPU(空き 23730 MiB)で 1532×1526: 1024² 換算で 10.4GB → 10〜20GB の段(実機で batch 29 は OOM、この段は山 13.8GB で通った)
        self.assertEqual(upscale.seedvr2_tier(23730, 1532 * 1526), 2)
        self.assertEqual(upscale.seedvr2_args(23730, "video", 1532, 1526)[0][3:8], ["1526", "--max_resolution", "1532", "--batch_size", "21"])
        self.assertEqual(upscale.seedvr2_tier(23730, 1024 * 1024), 1)                           # 1024² ちょうどは割り引かない
        self.assertEqual(upscale.seedvr2_tier(23730, 512 * 512), 1)                             # 小さな出力でも上げない
        self.assertEqual(upscale.seedvr2_tier(46 * G, 3840 * 2160), 4)                          # 48GB でも 4K は小さな段で
        self.assertEqual(upscale.seedvr2_tier(80 * G, 2560 * 1440), 1)                          # 80GB の 1440p は 22.8GB 換算
        self.assertEqual(upscale.seedvr2_tier(None, 1024 * 1024), 3)                            # 測れなければ 8GB とみなす
        self.assertEqual(upscale.seedvr2_tier(None, 2048 * 2048), 4)

    def test_common_args_and_images(self):
        args, _, _ = upscale.seedvr2_args(30000, "video", 2560, 1440)
        opt = lambda flag: args[args.index(flag) + 1]
        self.assertEqual((opt("--dit_model"), opt("--resolution"), opt("--max_resolution"), opt("--temporal_overlap"), opt("--color_correction"),
                          opt("--video_backend")), (upscale.SEEDVR2_DIT, "1440", "2560", "4", "lab", "ffmpeg"))
        args, _, _ = upscale.seedvr2_args(30000, "video", 1280, 1600)                     # 縦長: 短辺は幅
        self.assertEqual((args[args.index("--resolution") + 1], args[args.index("--max_resolution") + 1]), ("1280", "1600"))
        for free in (50000, 30000, 12000, 8000, 5000):
            t = self.tier_of(free, "image")
            self.assertEqual((t["batch"], t["overlap"]), ("1", None), free)                 # 画像は 1 コマのバッチで、重ねは無し
        self.assertEqual(self.tier_of(5000, "image")["tile"], "384")                          # 載せ方は動画と同じ段

    def test_argv(self):
        argv = upscale.seedvr2_argv("/t/py", "/t/models", "/v/a.mp4", "/w/out", "video", ["--x", "1"], 2.0)
        self.assertEqual(argv, ["/t/py", str(upscale.SEEDVR2_SCRIPT), "--vae-mem", "2", "--", "/v/a.mp4", "--output", "/w/out",
                                "--output_format", "mp4", "--model_dir", "/t/models", "--x", "1"])
        self.assertEqual(upscale.seedvr2_argv("p", "m", "a.png", "o", "image", [], 0.5)[2:4], ["--vae-mem", "0.5"])
        self.assertIn("png", upscale.seedvr2_argv("p", "m", "a.png", "o", "image", [], 0.5))
        conv = upscale.seedvr2_input_args("ffmpeg", "/u/a.webm", "/w/input.mp4", 29.97)
        self.assertEqual((conv[conv.index("-i") + 1], conv[conv.index("-r") + 1], conv[-1]), ("/u/a.webm", "29.97", "/w/input.mp4"))
        self.assertIn("-an", conv)
        self.assertEqual(conv[conv.index("-vf") + 1], "crop=trunc(iw/2)*2:trunc(ih/2)*2")              # 奇数の寸法の webm(実機で libx264 が断った)

    def test_parse_log_lines(self):
        for line, want in SEEDVR2_LOG:
            self.assertEqual(upscale.parse_seedvr2(line), want, line)
        for line in ("", None, "Decoding batch x/y", "Phase 9: x"):
            self.assertIsNone(upscale.parse_seedvr2(line), line)

    def test_failure_reason(self):
        out = ["[00:00:01.000] 🎬 Processing video: a.mp4", "[00:00:02.000] ❌ [ERROR] Error during processing: Cannot open video file: a.mp4",
               "[00:00:02.001] 🧹 Process 1 terminating - VRAM will be automatically freed", "[00:00:02.002] ⭐💝 https://github.com/numz/x"]
        self.assertEqual(upscale.seedvr2_reason(out, "Traceback...\nValueError: x", 1), "Error during processing: Cannot open video file: a.mp4")
        self.assertEqual(upscale.seedvr2_reason(out[:1], "Traceback...\nValueError: x\n", 1), "ValueError: x")
        self.assertEqual(upscale.seedvr2_reason([], "", 2), "終了コード 2")
        self.assertEqual(upscale.short_label("seedvr2"), "SeedVR2")
        self.assertEqual(upscale.short_label("realesrgan"), "Real-ESRGAN")
        self.assertEqual(upscale.short_label("rtxvsr"), "RTX Video Super Resolution")


class SeedVR2FakeRun:
    """upscale._run の代わり: SeedVR2 のスクリプトならログの行を流して out に出力を書き、ffmpeg なら出力のファイルを書く。"""

    def __init__(self, code=0, write=True, lines=None, err=""):
        self.code, self.write, self.err = code, write, err
        self.lines = [x for x, _ in SEEDVR2_LOG] if lines is None else lines
        self.calls, self.messages = [], []

    def __call__(self, job, argv, procs, on_line=None, tick=None, env=None, cwd=None, stall_s=None):
        self.calls.append({"argv": list(argv), "env": env, "cwd": cwd, "stall_s": stall_s, "procs": procs})
        if argv[1] == str(upscale.SEEDVR2_SCRIPT):
            for line in self.lines:
                on_line(line)
                self.messages.append(job.message)
            if self.write:
                src, out = Path(argv[argv.index("--") + 1]), Path(argv[argv.index("--output") + 1])
                (out / (src.stem + (".mp4" if "mp4" in argv else ".png"))).write_bytes(b"sv")
            return self.code, self.err
        Path(argv[-1]).write_bytes(b"mp4")
        return 0, ""


class SeedVR2RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "video" / "edit_p.mp4"
        self.src.parent.mkdir()
        self.src.write_bytes(b"src")
        self.dst = self.root / "video" / "edit_p_x2.mp4"
        self.work = self.root / "edit" / "p" / "upscale"
        self.job = Job(id="js", tab="edit", kind="edit.export", params={})

    def run_it(self, fake, src=None, free=None, audio=upscale.AUDIO_COPY, w=1024, h=1024):
        with mock.patch.object(upscale, "_run", fake):
            return upscale.run_seedvr2(self.job, "/t/py", "/t/repo", "/t/models", src or self.src, self.dst, 2, 24.0, self.work, "/usr/bin/ffmpeg",
                                       {}, w, h, free_mib=free, audio=audio)

    def test_pipeline_runs_in_the_repo_finds_the_output_and_muxes_the_audio(self):
        fake = SeedVR2FakeRun()
        self.assertEqual(self.run_it(fake, free=30000), self.dst)
        self.assertEqual(self.dst.read_bytes(), b"mp4")
        cli, mux = fake.calls
        argv = cli["argv"]
        self.assertEqual(argv[:11], ["/t/py", str(upscale.SEEDVR2_SCRIPT), "--vae-mem", "0.5", "--", str(self.src), "--output", str(self.work / "out"),
                                     "--output_format", "mp4", "--model_dir"])
        self.assertEqual(argv[11], "/t/models")
        self.assertEqual(argv[argv.index("--batch_size") + 1], "29")                          # 空き 30000 MiB → 20〜40GB の段
        self.assertEqual((cli["cwd"], cli["stall_s"]), ("/t/repo", upscale.SEEDVR2_STALL_S))
        self.assertEqual(cli["env"]["PYTHONUNBUFFERED"], "1")
        self.assertTrue(cli["env"]["PATH"].startswith("/usr/bin" + os.pathsep))            # CLI の書き出しが呼ぶ ffmpeg
        self.assertEqual(mux["argv"], upscale.mux_args("/usr/bin/ffmpeg", self.work / "out" / "edit_p.mp4", self.src, Path(str(self.dst) + ".part")))
        self.assertIn("拡大しています(SeedVR2 ×2) 72%", fake.messages)                     # デコード 6/8 = 0.725
        self.assertEqual(fake.messages[-1], "拡大しています(SeedVR2 ×2) 95%")
        self.assertEqual((self.job.progress, self.job.message), (0.95, "拡大した動画に音声を付けています"))
        self.assertFalse(self.work.exists())
        self.assertFalse(Path(str(self.dst) + ".part").exists())

    def test_low_vram_env_and_vae_limit_on_a_large_gpu(self):
        fake = SeedVR2FakeRun()
        self.run_it(fake, free=None)
        self.assertEqual(fake.calls[0]["env"]["PYTORCH_CUDA_ALLOC_CONF"], "expandable_segments:True")
        self.dst.unlink()
        fake = SeedVR2FakeRun()
        self.run_it(fake, free=46000)
        self.assertEqual(fake.calls[0]["argv"][3], "2")                                        # 40GB 以上の空き: VAE の分割上限 2.0

    def test_progress_never_goes_back(self):
        fake = SeedVR2FakeRun(lines=["Phase 3: VAE decoding", "Decoding batch 5/8", "Decoding batch 2/8", "Phase 1: VAE encoding"])
        self.run_it(fake)
        self.assertEqual(fake.messages, ["拡大しています(SeedVR2 ×2) 40%", "拡大しています(SeedVR2 ×2) 66%", "拡大しています(SeedVR2 ×2) 66%",
                                         "拡大しています(SeedVR2 ×2) 66%"])

    def test_non_mp4_input_is_converted_first_and_audio_is_reencoded(self):
        webm = self.root / "uploads" / "clip.webm"
        webm.parent.mkdir()
        webm.write_bytes(b"webm")
        fake = SeedVR2FakeRun()
        self.run_it(fake, src=webm, audio=upscale.AUDIO_AAC)
        conv, cli, mux = fake.calls
        self.assertEqual(conv["argv"], upscale.seedvr2_input_args("/usr/bin/ffmpeg", webm, self.work / "input.mp4", 24.0))
        self.assertEqual(cli["argv"][cli["argv"].index("--") + 1], str(self.work / "input.mp4"))
        self.assertEqual(mux["argv"], upscale.mux_args("/usr/bin/ffmpeg", self.work / "out" / "input.mp4", webm, Path(str(self.dst) + ".part"),
                                                       upscale.AUDIO_AAC))

    def test_out_of_memory_and_other_failures_leave_nothing(self):
        oom = "Traceback (most recent call last):\ntorch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB"
        for fake, message in ((SeedVR2FakeRun(code=1, write=False, err=oom), upscale.MSG_SEEDVR2_OOM),
                              (SeedVR2FakeRun(code=1, write=False, lines=["[00:00:01.000] ❌ [ERROR] Error during processing: CUDA out of memory."]),
                               upscale.MSG_SEEDVR2_OOM),
                              (SeedVR2FakeRun(code=1, write=False, lines=["[00:00:01.000] ❌ [ERROR] Error during processing: bad input", "⭐💝 https://x"]),
                               "拡大に失敗しました(SeedVR2): Error during processing: bad input"),
                              (SeedVR2FakeRun(code=0, write=False), "拡大に失敗しました(SeedVR2): 拡大した動画ができませんでした"),
                              (SeedVR2FakeRun(code=1, write=True, err="boom"), "拡大に失敗しました(SeedVR2): boom")):
            with self.assertRaises(JobFailed) as cm:
                self.run_it(fake)
            self.assertEqual(cm.exception.message, message)
            self.assertTrue(cm.exception.log_tail)
            self.assertFalse(self.work.exists())
            self.assertFalse(self.dst.exists())
            self.assertFalse(Path(str(self.dst) + ".part").exists())
            self.assertEqual(len(fake.calls), 1)                                               # 音声は付けない
        self.assertEqual(i18n.tr(upscale.MSG_SEEDVR2_OOM, "en"),
                         "Upscaling failed (SeedVR2): the GPU ran out of memory. Choose a smaller size or close other apps that use the GPU")

    def test_a_recovered_out_of_memory_warning_is_not_a_failure(self):
        fake = SeedVR2FakeRun(lines=["[00:00:01.000] ⚠️ [WARNING] OOM during decode: CUDA out of memory", "Phase 4: Post-processing"])
        self.assertEqual(self.run_it(fake), self.dst)

    def test_image(self):
        src = self.root / "image" / "a.png"
        src.parent.mkdir()
        src.write_bytes(b"png")
        dst = self.root / "image" / "a_x2.png"
        work = self.root / "upscale" / "job"
        work.mkdir(parents=True)
        (work / "input.png").write_bytes(b"keep")                                              # 呼び出し側の入力(消さない)
        fake = SeedVR2FakeRun(lines=["Phase 1: VAE encoding", "Encoding batch 1/1", "Phase 3: VAE decoding"])
        with mock.patch.object(upscale, "_run", fake):
            self.assertEqual(upscale.run_seedvr2_image(self.job, "/t/py", "/t/repo", "/t/models", src, dst, 2, work, {}, 1280, 720, free_mib=8000), dst)
        (cli,) = fake.calls
        argv = cli["argv"]
        self.assertEqual((argv[argv.index("--output_format") + 1], argv[argv.index("--batch_size") + 1], argv[argv.index("--output") + 1], cli["cwd"]),
                         ("png", "1", str(work / "seedvr2_out"), "/t/repo"))
        self.assertNotIn("--temporal_overlap", argv)
        self.assertEqual((argv[argv.index("--resolution") + 1], argv[argv.index("--max_resolution") + 1]), ("720", "1280"))
        self.assertEqual((dst.read_bytes(), (work / "input.png").exists(), (work / "seedvr2_out").exists()), (b"sv", True, False))
        self.assertEqual(fake.messages[-1], "拡大しています(SeedVR2 ×2) 40%")
        dst.unlink()
        with mock.patch.object(upscale, "_run", SeedVR2FakeRun(code=1, write=False, err="x")), self.assertRaisesRegex(JobFailed, r"^拡大に失敗しました\(SeedVR2\): x$"):
            upscale.run_seedvr2_image(self.job, "/t/py", "/t/repo", "/t/models", src, dst, 2, work, {}, 1280, 720)
        self.assertFalse(dst.exists() or (work / "seedvr2_out").exists())

    def test_output_size_reads_the_file_and_falls_back(self):
        with mock.patch.object(upscale.media, "probe", return_value={"width": 1530, "height": 1526, "fps": 24.0, "duration_s": 1.0}):
            self.assertEqual(upscale.output_size("/x.mp4", 1532, 1526), (1530, 1526))
        with mock.patch.object(upscale.media, "probe", return_value={"width": None, "height": None, "fps": None, "duration_s": None}):
            self.assertEqual(upscale.output_size("/x.mp4", 1532, 1526), (1532, 1526))

    def test_image_input_is_made_8bit_rgb_for_seedvr2(self):
        from PIL import Image
        gray = self.root / "gray.png"
        Image.new("L", (20, 10), 128).save(gray)
        work = self.root / "w"
        self.assertEqual(upscale.prepare_image_input(gray, work), gray)                        # ほかの方式はそのまま
        out = upscale.prepare_image_input(gray, work, rgb_only=True)
        self.assertEqual(out, work / "input.png")
        with Image.open(out) as im:
            self.assertEqual((im.mode, im.size), ("RGB", (20, 10)))
        rgba = self.root / "rgba.png"
        Image.new("RGBA", (8, 8)).save(rgba)
        self.assertEqual(upscale.prepare_image_input(rgba, work, rgb_only=True), rgba)        # 透過はそのまま(CLI が保つ)


class SessionSched:
    """gpu_session が使う scheduler の口の偽物(押さえ・降ろす・仕事中の印)。呼ばれた順を events に残す。"""

    def __init__(self, events, busy=None):
        self.events, self._busy, self.gpu_holds = events, busy if busy is not None else {}, {}

    def hold_gpu(self, holder, reason):
        self.gpu_holds[holder] = reason
        self.events.append(("hold", holder, reason))

    def release_gpu(self, holder):
        self.gpu_holds.pop(holder, None)
        self.events.append(("release", holder))

    async def vacate_gpu(self):
        self.events.append("vacate")
        return ["h3"]


class SessionLlm:
    def __init__(self, events):
        self.events = events

    async def release_before_gpu(self):
        self.events.append("llm")
        return True


class GpuSessionTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.sched = SessionSched(self.events)
        self.ctx = types.SimpleNamespace(sched=self.sched, llm=SessionLlm(self.events))
        for p in (mock.patch.object(upscale, "GPU_WAIT_POLL_S", 0.01), mock.patch.object(gpu, "smi_mib", side_effect=self.smi)):
            p.start()
            self.addCleanup(p.stop)

    def smi(self, field):
        self.events.append(("smi", field))
        return 22000

    def job(self, jid="j1") -> Job:
        return Job(id=jid, tab="video", kind="upscale.output", params={})

    def test_seedvr2_holds_waits_frees_the_gpu_and_measures(self):
        job = self.job()

        async def go():
            async with upscale.gpu_session(job, self.ctx, "seedvr2") as session:
                self.events.append(("body", session.free_mib, dict(self.sched.gpu_holds), upscale._session_lock.locked()))
        asyncio.run(go())
        self.assertEqual(self.events, [("hold", "j1", "AI 拡大(SeedVR2)が GPU を使っています"), "llm", "vacate", ("smi", "free"),
                                       ("body", 22000, {"j1": "AI 拡大(SeedVR2)が GPU を使っています"}, True), ("release", "j1")])
        self.assertEqual(job.message, upscale.MSG_VACATE)
        self.assertFalse(upscale._session_lock.locked())

    def test_other_methods_only_hold(self):
        for method, label in (("realesrgan", "Real-ESRGAN"), ("rtxvsr", "RTX Video Super Resolution")):
            self.events.clear()

            async def go():
                async with upscale.gpu_session(self.job(), self.ctx, method) as session:
                    self.events.append(("body", session.free_mib))
            asyncio.run(go())
            self.assertEqual(self.events, [("hold", "j1", f"AI 拡大({label})が GPU を使っています"), ("body", None), ("release", "j1")], method)

    def test_hold_is_released_on_failure_and_on_cancel_while_waiting(self):
        async def fail():
            async with upscale.gpu_session(self.job(), self.ctx, "seedvr2"):
                raise JobFailed("x")
        with self.assertRaises(JobFailed):
            asyncio.run(fail())
        self.assertEqual((self.events[-1], self.sched.gpu_holds, upscale._session_lock.locked()), (("release", "j1"), {}, False))
        # GPU の生成が終わるのを待っている間の中止
        self.events.clear()
        self.sched._busy["h3"] = 1
        job = self.job("j2")

        async def cancel_while_waiting():
            asyncio.get_running_loop().call_later(0.05, lambda: setattr(job, "cancel_requested", True))
            async with upscale.gpu_session(job, self.ctx, "seedvr2"):
                self.events.append("body")
        with self.assertRaises(JobCancelled):
            asyncio.run(cancel_while_waiting())
        self.assertEqual(self.events, [("hold", "j2", "AI 拡大(SeedVR2)が GPU を使っています"), ("release", "j2")])
        self.assertEqual((job.message, self.sched.gpu_holds, upscale._session_lock.locked()), (upscale.MSG_WAIT_GPU, {}, False))
        # 管理役の停止(タスクの取り消し)でも外す
        self.events.clear()
        self.sched._busy.clear()

        async def stopped():
            async with upscale.gpu_session(self.job("j3"), self.ctx, "realesrgan"):
                raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(stopped())
        self.assertEqual((self.events[-1], upscale._session_lock.locked()), (("release", "j3"), False))

    def test_upscales_run_one_at_a_time(self):
        order, j1, j2, j3 = [], self.job("a"), self.job("b"), self.job("c")

        async def one(job, hold_s):
            async with upscale.gpu_session(job, self.ctx, "realesrgan"):
                order.append(("start", job.id, dict(self.sched.gpu_holds)))
                await asyncio.sleep(hold_s)
                order.append(("end", job.id))

        async def go():
            first = asyncio.create_task(one(j1, 0.1))
            await asyncio.sleep(0.02)
            second = asyncio.create_task(one(j2, 0.0))
            third = asyncio.create_task(one(j3, 0.0))
            await asyncio.sleep(0.03)
            self.assertEqual((j2.message, j3.message), (upscale.MSG_WAIT_UPSCALE, upscale.MSG_WAIT_UPSCALE))
            j3.cancel_requested = True                                                      # 順番待ちの間の中止
            await asyncio.gather(first, second, third, return_exceptions=True)
            return third.exception()
        exc = asyncio.run(go())
        self.assertIsInstance(exc, JobCancelled)
        self.assertEqual(order, [("start", "a", {"a": "AI 拡大(Real-ESRGAN)が GPU を使っています"}), ("end", "a"),
                                 ("start", "b", {"b": "AI 拡大(Real-ESRGAN)が GPU を使っています"}), ("end", "b")])
        self.assertNotIn(("hold", "c", "AI 拡大(Real-ESRGAN)が GPU を使っています"), self.events)          # 待っていただけの c は押さえない
        self.assertFalse(upscale._session_lock.locked())

    def test_a_sched_without_holds_still_works(self):
        async def go():
            async with upscale.gpu_session(self.job(), types.SimpleNamespace(sched=types.SimpleNamespace(_busy={})), "seedvr2") as session:
                return session.free_mib
        self.assertEqual(asyncio.run(go()), 22000)


class SeedVR2ScriptTest(unittest.TestCase):
    """scripts/upscale_seedvr2.py を本物の Python で動かす(SeedVR2 の本体の代わりに、同じ名前の小さな偽物を cwd に置く)。"""

    FAKE_CLI = (
        "import sys\n"
        "from src.models.video_vae_v3.modules.video_vae import VideoAutoencoderKL\n"
        "from src.models.video_vae_v3.modules.attn_video_vae import VideoAutoencoderKLWrapper, Inner\n"
        "a, b, c = VideoAutoencoderKL(), VideoAutoencoderKLWrapper(), Inner()\n"
        "for m in (a, b): m.set_memory_limit(conv_max_mem=0.5, norm_max_mem=0.5)\n"
        "c.set_memory_limit(0.5)\n"
        "print('argv', sys.argv[1:], 'limits', a.got, b.got, c.got, 'name', __name__, flush=True)\n"
        "sys.exit(int(sys.argv[-1]))\n")
    VAE = ("class VideoAutoencoderKL:\n"
           "    got = None\n"
           "    def set_memory_limit(self, conv_max_mem, norm_max_mem):\n"
           "        self.got = (conv_max_mem, norm_max_mem)\n")
    ATTN = ("class VideoAutoencoderKLWrapper:\n"
            "    got = None\n"
            "    def set_memory_limit(self, conv_max_mem, norm_max_mem):\n"
            "        self.got = (conv_max_mem, norm_max_mem)\n"
            "class Inner:\n"
            "    got = None\n"
            "    def set_memory_limit(self, value):\n"
            "        self.got = value\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        mods = self.repo / "src" / "models" / "video_vae_v3" / "modules"
        mods.mkdir(parents=True)
        (self.repo / "inference_cli.py").write_text(self.FAKE_CLI, encoding="utf-8")
        (mods / "video_vae.py").write_text(self.VAE, encoding="utf-8")
        (mods / "attn_video_vae.py").write_text(self.ATTN, encoding="utf-8")

    def run_script(self, *args, cwd=None):
        import subprocess
        return subprocess.run([sys.executable, str(upscale.SEEDVR2_SCRIPT), *args], cwd=cwd or self.repo, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)

    def test_default_limit_runs_the_cli_untouched_and_keeps_the_exit_code(self):
        r = self.run_script("--vae-mem", "0.5", "--", "in.mp4", "--output", "o", "3")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("argv ['in.mp4', '--output', 'o', '3'] limits (0.5, 0.5) (0.5, 0.5) 0.5 name __main__", r.stdout)
        self.assertNotIn("[upscale_seedvr2]", r.stdout)

    def test_a_larger_limit_patches_only_the_two_vae_classes(self):
        r = self.run_script("--vae-mem", "2", "--", "x.png", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("limits (2.0, 2.0) (2.0, 2.0) 0.5", r.stdout)                            # 1 つの値の層はそのまま
        self.assertIn("[upscale_seedvr2] VAE memory_limit = 2 GiB (video_vae.VideoAutoencoderKL, attn_video_vae.VideoAutoencoderKLWrapper)", r.stdout)

    def test_missing_repo_fails_with_a_reason(self):
        with tempfile.TemporaryDirectory() as empty:
            r = self.run_script("--", "a.mp4", cwd=empty)
        self.assertEqual(r.returncode, 1)
        self.assertIn("SeedVR2 の本体(inference_cli.py)が見つかりません", r.stderr)


if __name__ == "__main__":
    unittest.main()
