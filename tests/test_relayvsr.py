# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""RelayVSR(動画専用の拡大): メモリの見積もり(studio/relayvsr.py)・使えるか・強さ・実行(studio/upscale.py)・導入(scripts/setup.py)・
2 つのハンドラと API。GPU もネットワークも使わない(道具のファイルは大きさだけある疎なファイル、子プロセスは偽物)。"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from scripts import setup as S
from studio import config, i18n, media, mv_audio, relayvsr as R, upscale
from studio.config import Settings
from studio.handlers import edit as eh, upscale as hu
from studio.jobs import Job, JobFailed
from tests.test_upscale import JP_RE, FakeSettings, SessionLlm, SessionSched, fake_status

GOOD_GPU = ["NVIDIA GeForce RTX 4060", "621.24", "8.9", "8188"]
GIB = R.GIB


def sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)


def install(home: Path, skip=(), plats=("linux", "win32")) -> None:
    """道具が入った体にする。skip: env / marker / flash / q8。"""
    if "env" not in skip:
        for plat in plats:
            sparse(R.python_of(home, plat), 0)
    if "marker" not in skip:
        home.mkdir(parents=True, exist_ok=True)
        R.env_marker(home).write_text(json.dumps(R.TORCH + R.packages("linux")), encoding="utf-8")
    if "flash" not in skip:
        sparse(R.weights_dir(home) / R.FLASH, R.WEIGHTS[R.FLASH][0])
    if "q8" not in skip:
        sparse(R.weights_dir(home) / R.Q8, 5000)
        groups = [{"size": 100}, {"size": 164_000_000}, {"size": 999_000_000}]          # 最後は段以外の重み
        (R.weights_dir(home) / R.Q8_INDEX).write_text(json.dumps({"version": R.Q8_VERSION, "size": 5000, "groups": groups}), encoding="utf-8")


class PlanTest(unittest.TestCase):
    """実機で測った置き方(2026-12-26)と同じ答えになる。"""

    def plan(self, w, h, vram, ram, **kw):
        return R.plan(R.tokens_of(w, h), vram * GIB, ram * GIB, 164_000_000, **kw)

    def test_matches_the_measured_pcs(self):
        self.assertEqual((R.tokens_of(768, 448), R.tokens_of(768, 768), R.tokens_of(1344, 768), R.tokens_of(511, 301)), (5376, 9216, 16128, 64 * 38))
        for size, blocks in (((768, 448), 30), ((768, 768), 28), ((1344, 768), 16)):         # RTX 4060 Ti 16GB: 空き 14.88GiB
            p = self.plan(*size, 14.88, 27.1)
            self.assertEqual((p["gpu_blocks"], p["weights"], p["ram_fits"], p["vram_fits"]), (blocks, "gpu" if blocks == 30 else "ram", True, True), size)
        self.assertFalse(self.plan(1344, 768, 7.0, 9.9)["ram_fits"])                         # 8GB ノート(RAM 16GB): 1344×768 は RAM が足りない
        p = self.plan(768, 768, 7.0, 9.9)
        self.assertEqual((p["weights"], p["ram_fits"], p["vram_fits"]), ("file", True, True))      # 768×768 は重みをファイルから読めば動く

    def test_history_goes_to_the_gpu_first_when_ram_is_short(self):
        """8GB ノートでスタジオとブラウザを開いたまま(RAM の空き 8GB 前後)でも、768×768 が動く置き方になる(2026-12-26 に実機で断られた)。"""
        full = self.plan(768, 768, 6.94, 9.9)
        self.assertEqual((full["gpu_blocks"], full["kv_blocks"], full["ram_need_gib"]), (6, 6, 8.4))      # RAM が足りる間は、実機で測った置き方のまま
        previous = 6
        for ram in (8.3, 8.0, 7.7, 7.4):
            p = self.plan(768, 768, 6.94, ram)
            self.assertEqual((p["ram_fits"], p["vram_fits"], p["weights"]), (True, True, "file"), ram)
            self.assertLessEqual(p["ram_need_gib"], ram + 0.05)
            self.assertGreater(p["kv_blocks"], p["gpu_blocks"])
            self.assertLessEqual(p["gpu_blocks"], previous)
            previous = p["gpu_blocks"]
            kv = 9216 * 8 * (3072 + 96)                                          # GPU に置く量が、使ってよい VRAM を超えない
            self.assertLessEqual(p["gpu_blocks"] * 164_000_000 + p["kv_blocks"] * kv, (6.94 - p["vram_need_gib"] + 0.05) * GIB)
        p = self.plan(768, 768, 6.94, 6.5)
        self.assertEqual((p["ram_fits"], p["ram_need_gib"]), (False, 7.3))           # それでも足りないときは、いちばん少ない量を伝える
        for ram in (4, 8, 16, 64):                                              # 置く数は、いつも 0〜30 の中
            for vram in (4.5, 7, 12, 40):
                p = self.plan(768, 768, vram, ram)
                self.assertTrue(0 <= p["gpu_blocks"] <= p["kv_blocks"] <= 30, p)

    def test_limits(self):
        p = self.plan(1920, 1080, 7.0, 64)
        self.assertEqual((p["vram_fits"], p["gpu_blocks"]), (False, 0))
        self.assertGreater(p["vram_need_gib"], 9)
        self.assertEqual(self.plan(768, 768, 7.0, 64, weights="file")["weights"], "file")
        self.assertEqual(self.plan(768, 448, 40, 64, weights="file")["weights"], "gpu")       # 全部 GPU に載れば、読む段は無い
        previous = 31
        for w in (256, 512, 768, 1024, 1344, 1920):                                          # 大きいほど GPU に置ける段は減り、RAM は増える
            p = self.plan(w, 768, 14, 200)
            self.assertLessEqual(p["gpu_blocks"], previous)
            previous = p["gpu_blocks"]

    def test_module_needs_only_the_standard_library(self):
        """道具の venv(管理役の依存が無い)でも読める。"""
        code = "import sys; sys.path.insert(0, sys.argv[1]); from studio import relayvsr; print(sorted(m for m in ('fastapi','psutil','httpx','PIL') if m in sys.modules))"
        r = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(config.REPO_ROOT)], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "[]"), r.stderr)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = FakeSettings(self.root)
        self.home = upscale.relayvsr_home(self.settings)


class StatusTest(Base):
    def status(self, fields=GOOD_GPU, plat="linux", settings=None):
        return upscale.status(settings or self.settings, smi=lambda: fields, plat=plat)

    def test_paths_and_missing(self):
        self.assertEqual(self.home, self.root / "components/upscale/relayvsr")
        self.assertEqual(R.python_of(self.home, "win32"), self.home / ".venv/Scripts/python.exe")
        self.assertEqual(R.missing(self.home, "linux"), ["env", "flash", "q8"])
        install(self.home)
        self.assertEqual(R.missing(self.home, "linux"), [])
        self.assertEqual(R.missing(self.home, "win32"), ["env"])                 # 部品の版が違う(Triton は OS ごとに別の配布物)
        self.assertEqual(R.block_bytes(self.home), 164_000_000)
        self.assertEqual(R.block_bytes(self.root), R.BLOCK_BYTES)
        sparse(R.weights_dir(self.home) / R.Q8, 4999)
        self.assertEqual(R.missing(self.home, "linux"), ["q8"])

    def test_usable_and_gpu_conditions(self):
        install(self.home)
        st = self.status()
        m = st["methods"][3]
        self.assertEqual((m["id"], m["installed"], m["usable"], m["installable"], m["hint"]), ("relayvsr", True, True, False, None))
        self.assertIsNone(st["auto_method"])                                     # これだけ使えても auto は選ばない
        self.assertEqual(st["vram_mib"], 8188)
        for fields, needle in ((["GeForce RTX 2080", "580.1", "7.5", "8192"], "GeForce RTX 2080 は RelayVSR に対応していません(RTX 30 以降"),
                               (["RTX 3050", "580.1", "8.6", "6144"], "RTX 3050 の VRAM(6.0GB)では RelayVSR を動かせません(8GB 以上が要ります)"),
                               (["RTX 4070", "580.1", "8.9"], "NVIDIA の GPU の情報を読めません"), (None, "RelayVSR は NVIDIA の GPU だけで使えます"),
                               (["RTX", "580.1", "[N/A]", "8192"], "compute capability"), (["RTX", "580.1", "8.9", "[N/A]"], "GPU のメモリの量を読めません")):
            m = self.status(fields)["methods"][3]
            self.assertEqual((m["usable"], m["installable"]), (False, False), fields)
            self.assertIn(needle, m["hint"])
            self.assertNotRegex(i18n.tr(m["hint"], "en"), JP_RE)

    def test_half_installed_continues(self):
        for skip in ("marker", "flash", "q8"):
            s = FakeSettings(self.root / skip)
            install(upscale.relayvsr_home(s), skip=(skip,))
            m = self.status(settings=s)["methods"][3]
            self.assertEqual((m["installed"], m["usable"], m["installable"]), (False, False, True), skip)
            self.assertIn("導入が途中で止まっています", m["hint"])
            self.assertNotRegex(i18n.tr(m["hint"], "en"), JP_RE)

    def test_strength_setting(self):
        self.assertEqual(config.UPSCALE_DEFAULTS["relayvsr_strength"], R.STRENGTH_DEFAULT)
        for value, want in ((0.8, 0.8), ("0.5", 0.5), (0, 0.0), (2, 0.6), ("x", 0.6), (None, 0.6), (float("nan"), 0.6)):
            s = FakeSettings(self.root, relayvsr_strength=value)
            self.assertEqual(upscale.relayvsr_strength(s), want, value)
            self.assertEqual(self.status(settings=s)["methods"][3]["strength"], want)


class ResolveTest(Base):
    def resolve(self, method="relayvsr", scale=2, w=768, h=768, ram=64, **kw):
        kw.setdefault("st", fake_status(realesrgan=False, relayvsr=True, vram_mib=8188))
        with mock.patch.object(upscale, "_total_ram", return_value=int(ram * GIB)):
            return upscale.resolve(self.settings, method, scale, w, h, 3840, **kw)

    def refuse(self, needle, **kw):
        with self.assertRaises(ValueError) as cm:
            self.resolve(**kw)
        self.assertIn(needle, str(cm.exception))
        self.assertNotRegex(i18n.tr(str(cm.exception), "en"), JP_RE)

    def test_strength_goes_into_the_answer(self):
        self.assertEqual(self.resolve(), {"method": "relayvsr", "scale": 2, "width": 1536, "height": 1536, "strength": 0.6})
        self.assertEqual(self.resolve(strength="0.85")["strength"], 0.85)
        self.assertEqual(self.resolve(strength=0)["strength"], 0.0)
        for bad in ("x", -0.1, 1.1, float("nan"), [1]):
            self.refuse("細部の強さは 0〜1 の数で指定してください", strength=bad)
        self.assertNotIn("strength", self.resolve(method="realesrgan", st=fake_status(), strength=0.9))      # ほかの方式には付けない

    def test_only_videos_and_only_2x(self):
        self.refuse("RelayVSR は動画だけに使えます。画像はほかの方式を選んでください", kind="image")
        self.refuse("RelayVSR(動画専用・高画質・2 倍)の倍率は 2 のいずれかです", scale=4)
        self.refuse("「自動」は時間のかかる RelayVSR を選びません", method="auto")
        self.refuse("拡大の方式が入っていません", method="auto", kind="image")
        self.refuse("x: RelayVSR", st=fake_status(relayvsr=False, hint_rl="x: RelayVSR"))

    def test_sizes_this_pc_can_never_run_are_refused_up_front(self):
        """8GB ノート(RAM 16GB)の実測: 768×768 は動き、1344×768 は RAM が足りない。"""
        self.resolve(ram=15.7)
        self.refuse("PC のメモリ(RAM)の空きが約", w=1344, ram=15.7)
        self.resolve(w=1344, ram=31.8)
        self.refuse("GPU のメモリの空きが約", w=1920, h=1080, ram=64)
        self.resolve(w=1344, ram=15.7, st=fake_status(relayvsr=True))          # VRAM の総量が分からなければ、走る直前の確かめに任せる

    def test_check_params_and_shown_params(self):
        p = upscale.check_params({"method": "relayvsr", "scale": 2, "strength": 0.8}, {"width": 768, "height": 448})
        self.assertEqual(p, {"method": "relayvsr", "scale": 2, "width": 1536, "height": 896, "strength": 0.8})
        self.assertEqual(upscale.shown_params(p), {"method": "relayvsr", "scale": 2, "strength": 0.8})
        self.assertEqual(upscale.shown_params({"method": "rtxvsr", "scale": "3", "width": 1}), {"method": "rtxvsr", "scale": 3})


class RunTest(Base):
    """run_relayvsr(子プロセスは偽物)。"""

    def setUp(self):
        super().setUp()
        self.src, self.dst, self.work = self.root / "video/a.mp4", self.root / "video/a_x2.mp4", self.root / "work"
        self.src.parent.mkdir()
        self.src.write_bytes(b"src")
        self.job = Job(id="j", tab="video", kind="upscale.output", params={})
        self.calls, self.messages, self.fail, self.info = [], [], None, {"width": 768, "height": 768, "fps": 24.0}

    def fake(self, job, argv, procs, on_line=None, tick=None, env=None, cwd=None, stall_s=None):
        self.calls.append({"argv": argv, "env": env, "stall_s": stall_s})
        if argv[0] == "/t/py":
            for line in ("plan 768x768 x2: gpu 7 + file 23", "progress 5/20", "progress 20/20", 'info {"x": 1}', "done"):
                on_line(line)
                self.messages.append(job.message)
            if self.fail:
                return 1, self.fail
            Path(argv[argv.index("--output") + 1]).write_bytes(b"video")
        else:
            Path(argv[-1]).write_bytes(b"mp4")
        return 0, ""

    def go(self, src=None, free=7000, ram=12, audio=upscale.AUDIO_COPY):
        with mock.patch.object(upscale, "_run", self.fake), mock.patch.object(media, "probe", side_effect=lambda p: dict(self.info)), \
                mock.patch("psutil.virtual_memory", return_value=types.SimpleNamespace(available=ram * GIB, total=64 * GIB)):
            return upscale.run_relayvsr(self.job, "/t/py", self.home, src or self.src, self.dst, 2, 24.0, self.work, "ffmpeg", {}, 0.8, free_mib=free, audio=audio)

    def test_runs_the_script_then_muxes_the_audio(self):
        self.assertEqual(self.go(), self.dst)
        run, mux = self.calls
        self.assertEqual(run["argv"], ["/t/py", str(upscale.RELAYVSR_SCRIPT), "run", "--home", str(self.home), "--strength", "0.8",
                                       "--input", str(self.src), "--output", str(self.work / "video_only.mp4")])
        self.assertEqual((run["env"]["TRITON_CACHE_DIR"], run["env"]["PYTHONUNBUFFERED"], run["stall_s"]), (str(self.home / "tc"), "1", upscale.RELAYVSR_STALL_S))
        self.assertEqual(mux["argv"], upscale.mux_args("ffmpeg", self.work / "video_only.mp4", self.src, Path(str(self.dst) + ".part")))
        self.assertEqual(self.messages[0], "拡大の準備をしています(RelayVSR ×2)")
        self.assertEqual(self.messages[1:3], ["拡大しています(RelayVSR ×2) 25%", "拡大しています(RelayVSR ×2) 100%"])
        self.assertEqual(self.job.progress, upscale.RELAYVSR_DONE)
        self.assertTrue(self.dst.is_file())
        self.assertFalse(self.work.exists() or Path(str(self.dst) + ".part").exists())

    def test_webm_is_converted_first(self):
        webm = self.root / "video/c.webm"
        webm.write_bytes(b"w")
        self.go(webm, audio=upscale.AUDIO_AAC)
        self.assertEqual([c["argv"][0] for c in self.calls], ["ffmpeg", "/t/py", "ffmpeg"])
        self.assertIn(str(self.work / "input.mp4"), self.calls[1]["argv"])
        self.assertIn("aac", self.calls[2]["argv"])
        self.assertIn(str(webm), self.calls[2]["argv"])                          # 音声は元のファイルから

    def test_not_enough_memory_is_refused_before_starting(self):
        for kw, needle in (({"free": 3000}, "GPU のメモリの空きが約"), ({"ram": 5}, "PC のメモリ(RAM)の空きが約")):
            with self.assertRaises(JobFailed) as cm:
                self.go(**kw)
            self.assertIn(needle, cm.exception.message)
            self.assertNotRegex(i18n.tr(cm.exception.message, "en"), JP_RE)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.work.exists())
        self.info = {}                                                          # 寸法や空き VRAM が分からなければ、道具の側の確かめに任せる
        self.go(free=None)

    def test_failures_in_plain_words(self):
        for tail, want in (("x\nerror: vram: CUDA out of memory", upscale.MSG_RELAYVSR_OOM), ("error: ram: 9 GiB needed", upscale.MSG_RELAYVSR_RAM),
                           ("Traceback\nerror: 重みの名前が合いません", "拡大に失敗しました(RelayVSR): error: 重みの名前が合いません")):
            self.fail = tail
            with self.assertRaises(JobFailed) as cm:
                self.go()
            self.assertEqual(cm.exception.message, want)
            self.assertFalse(self.dst.exists() or self.work.exists())
        for m in (upscale.MSG_RELAYVSR_OOM, upscale.MSG_RELAYVSR_RAM):
            self.assertNotRegex(i18n.tr(m, "en"), JP_RE)

    def test_gpu_session_frees_the_gpu_first(self):
        events = []
        ctx = types.SimpleNamespace(sched=SessionSched(events), llm=SessionLlm(events))

        async def go():
            async with upscale.gpu_session(self.job, ctx, "relayvsr") as session:
                return session.free_mib
        with mock.patch.object(upscale.gpu, "smi_mib", return_value=7100):
            self.assertEqual(asyncio.run(go()), 7100)
        self.assertEqual(events, [("hold", "j", "AI 拡大(RelayVSR)が GPU を使っています"), "llm", "vacate", ("release", "j")])


class HandlerTest(Base):
    def test_both_handlers_pass_the_strength(self):
        job = Job(id="j", tab="edit", kind="edit.export", params={})
        for module, args in ((eh, ("relayvsr",)), (hu, ("video", "relayvsr"))):
            with mock.patch.object(mv_audio, "_ffmpeg", return_value="ffmpeg"), mock.patch.object(upscale, "relayvsr_home", return_value=self.home), \
                    mock.patch.object(upscale, "run_relayvsr") as run:
                for strength, want in ((0.4, 0.4), (0.0, 0.0), (None, upscale.relayvsr_strength())):
                    module._runner(job, *args, Path("a.mp4"), Path("b.mp4"), 2, 24.0, Path("w"), (1536, 1536), 7000, strength)()
                    a, kw = run.call_args
                    self.assertEqual((a[1], a[2], a[-1], kw["free_mib"]), (R.python_of(self.home), self.home, want, 7000), module.__name__)

    def test_gallery_job_params(self):
        class Ledger:
            def get_output(self, oid):
                return {"id": oid, "kind": oid}
        base = {"method": "relayvsr", "scale": 2, "width": 1536, "height": 1536, "fps": 24, "strength": 0.8}
        p = hu.normalize("upscale.output", {**base, "output_id": "video", "kind": "video"}, Ledger())
        self.assertEqual(p["strength"], 0.8)
        self.assertEqual(hu.record(p), {"output_id": "video", "method": "relayvsr", "scale": 2, "strength": 0.8})
        with self.assertRaisesRegex(ValueError, "RelayVSR は動画だけに使えます"):
            hu.normalize("upscale.output", {**base, "output_id": "image", "kind": "image"}, Ledger())


class SetupTest(Base):
    def setUp(self):
        super().setUp()
        self.cfg = Settings({"upscale": {"tools_dir": str(self.root / "up")}}, self.root)
        self.home = upscale.relayvsr_home(self.cfg)
        self.lines = []
        p = mock.patch.object(S, "say", side_effect=lambda m="": self.lines.append(str(m)))
        p.start()
        self.addCleanup(p.stop)

    def setup(self, fields=GOOD_GPU, free=100, step=None):
        ok = lambda *a, **k: types.SimpleNamespace(returncode=0)  # noqa: E731
        with mock.patch.object(S, "run_step", side_effect=step or (lambda s, d: True)) as run, mock.patch.object(S, "ensure_uv_on_path", return_value=True), \
                mock.patch.object(S.shutil, "disk_usage", return_value=types.SimpleNamespace(free=free * GIB)), \
                mock.patch.object(S.subprocess, "call", return_value=1):
            return S.setup_relayvsr(self.cfg, "linux", smi=lambda: fields, run=ok), [c.args[0] for c in run.call_args_list]

    def test_steps_check_the_gpu_before_the_large_download(self):
        steps = S.relayvsr_steps(self.home, "linux")
        kinds = [next((x for x in ("venv", "--index-url", "triton==3.6.0", "check", "fetch", "prepare") if x in s.argv), None) for s in steps]
        self.assertEqual(kinds, ["venv", "--index-url", "triton==3.6.0", "check", "fetch", "prepare"])
        self.assertEqual(steps[1].argv[-1], "torch==2.11.0")
        self.assertIn("triton-windows==3.6.0.post26", S.relayvsr_steps(self.home, "win32")[2].argv)
        self.assertEqual(steps[3].env["TRITON_CACHE_DIR"], str(self.home / "tc"))
        self.assertEqual(S.relayvsr_steps(self.home, "win32")[3].env["TEMP"], str(self.home / "tmp"))
        install(self.home, skip=("q8",))                                       # 環境が済んでいれば、確かめと重みだけ
        self.assertEqual([s.argv[2] for s in S.relayvsr_steps(self.home, "linux")], ["check", "fetch", "prepare"])

    def test_refuses_before_downloading(self):
        for kw, needle in (({"fields": ["RTX 2070", "580.1", "7.5", "8192"]}, "対応していません"), ({"fields": None}, "nvidia-smi"), ({"free": 20}, "ディスクの空きが足りません")):
            ok, steps = self.setup(**kw)
            self.assertEqual((ok, steps), (False, []), kw)
            self.assertTrue(any(needle in x for x in self.lines), self.lines)

    def test_install_marks_the_environment_and_skips_when_ready(self):
        def step(s, d):
            if "fetch" in s.argv:
                self.assertTrue(R.env_marker(self.home).is_file())            # 重みの前に、環境が済んだ印
                install(self.home, skip=("marker",))
            elif "venv" in s.argv:
                self.assertFalse(R.env_marker(self.home).exists())
            return True
        ok, steps = self.setup(step=step)
        self.assertTrue(ok, self.lines)
        self.assertEqual(len(steps), 6)
        self.assertTrue(any("約 13GB のダウンロード" in x for x in self.lines))
        self.assertEqual(self.setup(), (True, []))                             # 入っていれば何もしない
        self.assertIn("準備済みです", self.lines[-1])

    def test_an_undeletable_source_never_fails_the_install(self):
        """Windows は、開いているファイルを消せない(2026-12-26、実機で導入の最後に WinError 5)。消せなくても使えて、あとで片づく。"""
        source = R.weights_dir(self.home) / R.WAN
        install(self.home, skip=("q8",))
        sparse(source, 10)
        self.assertFalse(R.drop_source(self.home))                             # 8bit がまだなら、消さない(もう一度取ることになる)
        self.assertTrue(source.is_file())
        install(self.home)
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(5, "x")) as unlink, mock.patch.object(R.time, "sleep") as wait:
            self.assertFalse(R.drop_source(self.home))
            self.assertEqual((unlink.call_count, wait.call_count), (5, 4))
            self.assertFalse(R.drop_source(self.home, tries=1))
            self.assertEqual(wait.call_count, 4)                               # 拡大のときは待たない
            self.assertEqual(R.missing(self.home, "linux"), [])
            self.assertEqual(self.setup(), (True, []))                         # 導入は「準備済み」
        self.assertEqual(self.setup(), (True, []))                             # 消せるようになったら、次の導入か拡大で片づく
        self.assertFalse(source.exists())
        self.assertTrue(R.drop_source(self.home))

    def test_a_failed_step_stops(self):
        ok, steps = self.setup(step=lambda s, d: "check" not in s.argv)
        self.assertEqual((ok, "check" in steps[-1].argv, len(steps)), (False, True, 4))       # 動かない PC では、重みを取らない
        ok, _ = self.setup()                                                    # 手順は済んだのに、重みがそろっていない
        self.assertFalse(ok)
        self.assertTrue(any("重みがそろっていません(env, flash, q8)" in x for x in self.lines), self.lines)

    def test_only_name(self):
        self.assertEqual(S.split_upscale("upscale-relayvsr,h3"), (["relayvsr"], "h3"))
        with mock.patch.object(S, "setup_relayvsr", return_value=True) as f:
            self.assertTrue(S.setup_upscale(self.cfg, "relayvsr"))
        f.assert_called_once_with(self.cfg)


class ScriptTest(Base):
    """scripts/upscale_relayvsr.py を本物の Python で動かす(torch の要らない所だけ)と、同梱のコード。"""

    def run_script(self, *args):
        return subprocess.run([sys.executable, str(upscale.RELAYVSR_SCRIPT), *map(str, args)], capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "PYTHONUTF8": "1"}, timeout=60)

    def test_the_command_the_studio_builds_is_accepted(self):
        src = self.root / "a.mp4"
        src.write_bytes(b"x")
        argv = upscale.relayvsr_argv(sys.executable, self.home, src, self.root / "b.mp4", 0.6)
        r = self.run_script(*argv[2:])
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "error: RelayVSR の導入が終わっていません。拡大の欄の「入れる」でもう一度入れてください"))
        r = self.run_script(*upscale.relayvsr_argv("py", self.home, self.root / "none.mp4", self.root / "b.mp4", 0.6)[2:])
        self.assertIn("error: 入力の動画がありません", r.stderr)
        self.assertEqual(self.run_script("run", "--home", self.home).returncode, 2)

    def test_prepare_finishes_even_if_the_source_cannot_be_deleted(self):
        from scripts import upscale_relayvsr as U
        install(self.home)
        sparse(R.weights_dir(self.home) / R.WAN, 10)
        with mock.patch.object(R, "drop_source", return_value=False), mock.patch.object(U, "say") as say:
            U.prepare(types.SimpleNamespace(home=self.home))
        self.assertIn("元の重み(約 10GB)をまだ消せませんでした。次に拡大するときに消します", say.call_args.args[0])

    def test_the_bundled_code_keeps_its_license(self):
        d = config.REPO_ROOT / "scripts" / "relayvsr"
        self.assertIn("Apache License", (d / "LICENSE").read_text(encoding="utf-8"))
        self.assertRegex((d / "SOURCE.txt").read_text(encoding="utf-8"), r"commit [0-9a-f]{40}")
        self.assertIn("scripts/relayvsr/", (config.REPO_ROOT / "NOTICE").read_text(encoding="utf-8"))
        for f in d.rglob("*.py"):
            compile(f.read_text(encoding="utf-8"), str(f), "exec")

    def test_weights_are_pinned(self):
        self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", R.HF_REVISION))
        for size, digest in R.WEIGHTS.values():
            self.assertTrue(size > 0 and re.fullmatch(r"[0-9a-f]{64}", digest))


if __name__ == "__main__":
    unittest.main()
