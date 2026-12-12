# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ショート動画側の H3 の構成・仕上がり(tests/test_h3config.py の DirectorTest / RequestTest のショート版)。
作る時点の大きさの確認、設定が記録と違うときの警告、retry_scene(finish=)、シーンの生成要求に reference_image_short_edge が入ること。"""
import os
from unittest import mock

from studio import config, mv, short
from studio.handlers import mv as mvh
from studio.handlers import short as sh
from tests.test_h3config import GIB, T5090, make_cfg
from tests.test_mv_handlers import HandlerBase as MvHandlerBase, scene_ctx_project
from tests.test_short import ShortBase
from tests.test_short_handlers import HandlerBase as ShortHandlerBase


class ShortDirectorTest(ShortBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in ("H3_TRANSFORMER_PREQUANT_DIR", "H3_TE_PREQUANT_DIR", "H3_PROFILE"):
            os.environ.pop(k, None)

    def use(self, cfg, total):
        p = mock.patch.object(mv.app_config, "settings", cfg)
        p.start()
        self.addCleanup(p.stop)
        self.start()
        self.runner.ctx.sched.total_mib = total

    async def test_create_records_config_look_and_finish(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        proj = self.create("free", finish="fast")
        p = self.ledger.get_mv_project(proj["id"])["params"]
        self.assertEqual((p["h3_config"], p["h3_look"], p["finish"]), ("standard", "crisp", "fast"))
        with self.assertRaises(ValueError):
            self.create("free", finish="draft")

    async def test_create_without_info_is_best_soft_standard(self):
        self.start()
        p = self.ledger.get_mv_project(self.create("free")["id"])["params"]
        self.assertEqual((p["h3_config"], p["h3_look"], p["finish"]), ("best", "soft", "standard"))

    async def test_create_refuses_too_big_scenes_up_front_in_32gb_standard(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        with self.assertRaises(ValueError) as cm:
            self.create("free", aspect="custom", width=1344, height=1344)         # 最長のシーン × 1344×1344 は 32GB 級の上限を超える
        self.assertIn("設定で最高画質に切り替えれば作れます", str(cm.exception))
        self.assertEqual(self.ledger.list_mv_projects(limit=10, kind="short"), [])
        self.create("free", aspect="16:9", quality="high")                          # 1344×768 は通る

    async def test_create_does_not_refuse_in_best_or_big_gpu(self):
        self.use(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)
        self.create("free", aspect="custom", width=1344, height=1344)
        self.use(make_cfg(self.root, cache="safetensors"), 48 * GIB)
        self.create("free", aspect="custom", width=1344, height=1344)

    async def test_retry_and_resume_warn_when_settings_differ_from_the_project(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        pid = self.create("free")["id"]
        await self.until(lambda: self.state(pid) == "completed", "完成")
        self.ledger.update_mv_project(pid, params_patch={"h3_config": None, "h3_look": None, "finish": None})      # 更新前の作品に戻す
        self.assertEqual(self.director.view(pid)["warnings"], [])            # 見るだけでは出さない
        view = self.director.retry_scene(pid, 1, render=False, finish="fast")
        self.assertEqual(len(view["warnings"]), 1)
        self.assertIn("最高画質・やわらか", view["warnings"][0])
        self.assertIn("標準の構成・くっきり", view["warnings"][0])
        self.assertEqual(self.ledger.get_mv_project(pid)["params"]["finish"], "fast")          # retry の finish は作品に残る
        self.ledger.update_mv_project(pid, params_patch={"h3_config": "standard", "h3_look": "crisp"})
        self.director.resume(pid)
        self.assertEqual(self.director.view(pid)["warnings"], [])

    async def test_retry_scene_rejects_a_bad_finish(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        pid = self.create("free")["id"]
        await self.until(lambda: self.state(pid) == "completed", "完成")
        with self.assertRaises(ValueError):
            self.director.retry_scene(pid, 1, render=False, finish="draft")


class ShortSceneRequestTest(ShortHandlerBase):
    """short の run_scene が、標準の構成 × 32GB 級のリクエストに reference_image_short_edge を入れる(handlers/short.py の reference_edge_field)。"""

    async def edge(self, cfg, finish=None):
        self.project("free", state="generating", finish=finish) if finish else self.project("free", state="generating")
        self.ledger.update_mv_project("proj1", scenes=self.scenes("free", refs={1: [0], 2: [0], 3: [0]}))
        self.ledger.update_mv_project("proj1", params_patch={"images": [{"id": self.girl["id"], "role": "scenery"}]})
        seen = []

        async def fake_clip(job, ctx, endpoint, data, files, **kw):
            seen.append(dict(data))
            raise sh.JobFailed("止める")

        ctx = self.ctx()
        ctx.sched.total_mib = T5090
        with mock.patch.object(config, "settings", cfg), mock.patch.object(mvh, "generate_clip", fake_clip):
            with self.assertRaises(sh.JobFailed):
                await sh.run_scene(self.job("short.scene", scene=1), ctx)
        return seen[0]

    async def test_standard_32gb_sends_the_edge(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual((await self.edge(std, "standard"))["reference_image_short_edge"], "2048")

    async def test_fast_sends_1024(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual((await self.edge(std, "fast"))["reference_image_short_edge"], "1024")

    async def test_best_sends_nothing(self):
        self.assertNotIn("reference_image_short_edge", await self.edge(make_cfg(self.root, {"config": "best"}, cache="safetensors"), "fast"))


class MvSceneRequestTest(MvHandlerBase):
    """mv の run_scene(handlers/mv.py の reference_edge_field)。歌わせない制作で、参照は画像だけ。"""

    async def edge(self, cfg, finish):
        scene_ctx_project(self, lipsync=False)
        self.ledger.update_mv_project("proj1", params_patch={"finish": finish})
        seen = []

        async def fake_clip(job, ctx, endpoint, data, files, **kw):
            seen.append(dict(data))
            raise mvh.JobFailed("止める")

        ctx = self.ctx()
        ctx.sched.total_mib = T5090
        with mock.patch.object(config, "settings", cfg), mock.patch.object(mvh, "generate_clip", fake_clip):
            with self.assertRaises(mvh.JobFailed):
                await mvh.run_scene(self.job("mv.scene", scene=1), ctx)
        return seen[0]

    async def test_standard_32gb_sends_the_edge_by_finish(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual((await self.edge(std, "standard"))["reference_image_short_edge"], "2048")

    async def test_fast_sends_1024(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual((await self.edge(std, "fast"))["reference_image_short_edge"], "1024")

    async def test_best_sends_nothing(self):
        self.assertNotIn("reference_image_short_edge", await self.edge(make_cfg(self.root, {"config": "best"}, cache="safetensors"), "fast"))
