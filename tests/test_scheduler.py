# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import asyncio
import types
import unittest
from unittest import mock

from studio import scheduler as S
from studio.components import ComponentSpec
from studio.scheduler import Busy, Scheduler


def spec(name, uses_gpu=True, can_unload=True, port=1):
    return ComponentSpec(
        name=name, label=name, dir=None, port=port, health_path="/h", health_ok=lambda j: True, uses_gpu=uses_gpu,
        can_unload=can_unload, unload_path="/unload" if can_unload else None,
        reload_path="/reload" if can_unload else None, startup_timeout_s=5,
        build_command=lambda d: ["x"])


class Fake:
    """HTTP と procman の代わり。呼ばれた順を calls に残す。"""

    def __init__(self, unload_code=200):
        self.calls = []
        self.unload_code = unload_code

    async def get(self, url, timeout=3.0):
        return 200, {}

    async def post(self, url, timeout=30.0):
        self.calls.append(("post", url.rsplit("/", 1)[-1], url.split(":")[2].split("/")[0]))
        return self.unload_code if url.endswith("/unload") else 200

    def start(self, sp):
        self.calls.append(("start", sp.name))
        return types.SimpleNamespace(spec=sp, popen=types.SimpleNamespace(poll=lambda: None, returncode=None),
                                     external=False, pid=1, job=None)

    def stop(self, proc, grace_s=20):
        self.calls.append(("stop", proc.spec.name))


class SchedulerTest(unittest.IsolatedAsyncioTestCase):
    def make(self, fake):
        specs = {"h3": spec("h3", port=11), "h3image": spec("h3image", port=12),
                 "ace": spec("ace", can_unload=False, port=13), "aivis": spec("aivis", uses_gpu=False, can_unload=False, port=14)}
        patches = [mock.patch.object(S, "http_get_json", fake.get), mock.patch.object(S, "http_post", fake.post),
                   mock.patch.object(S.procman, "start", fake.start), mock.patch.object(S.procman, "stop", fake.stop),
                   mock.patch.object(S.procman, "adopt_if_running", lambda sp: None),
                   mock.patch.object(S.procman, "is_alive", lambda p: p is not None),
                   mock.patch.object(S.procman, "log_tail", lambda n, k=20: "")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return Scheduler(specs, monitor=None, poll_s=0.01)

    async def test_unload_then_start(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3image")
        self.assertEqual(s.gpu_resident, "h3image")
        fake.calls.clear()
        await s.ensure("h3")
        self.assertEqual(fake.calls, [("post", "unload", "12"), ("start", "h3")])
        self.assertEqual((s.comps["h3image"].state, s.comps["h3"].state, s.gpu_resident), ("unloaded", "ready", "h3"))

    async def test_reload_when_unloaded(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3image")
        await s.ensure("h3")
        fake.calls.clear()
        await s.ensure("h3image")
        self.assertEqual(fake.calls, [("post", "unload", "11"), ("post", "reload", "12")])

    async def test_ace_resident_is_stopped(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("ace")
        fake.calls.clear()
        await s.ensure("h3")
        self.assertEqual(fake.calls, [("stop", "ace"), ("start", "h3")])
        self.assertEqual(s.comps["ace"].state, "stopped")

    async def test_unload_409_raises_busy(self):
        fake = Fake(unload_code=409)
        s = self.make(fake)
        await s.ensure("h3image")
        with self.assertRaises(Busy) as cm:
            await s.ensure("h3")
        self.assertEqual(cm.exception.message, "生成中のエンジンがあるので切り替えられません")
        self.assertEqual(s.gpu_resident, "h3image")

    async def test_low_ram_stops_the_engine_it_switches_away_from(self):
        # RAM の少ない PC: 降ろしただけのプロセスが RAM を持ったままで、次のエンジンが読み込みの途中で落ちた(2026-11-28)
        fake = Fake()
        s = self.make(fake)
        s.stop_on_switch = True
        await s.ensure("h3image")
        fake.calls.clear()
        op = s.new_operation("ensure", "h3")
        await s.ensure("h3", op)
        self.assertEqual(fake.calls, [("post", "unload", "12"), ("stop", "h3image"), ("start", "h3")])      # unload を通してから止める
        self.assertEqual((s.comps["h3image"].state, s.comps["h3"].state, s.gpu_resident), ("stopped", "ready", "h3"))
        self.assertIn("RAM が少ないので h3image を止めます(次に使うときに起動し直します)", [x["msg"] for x in op.steps])
        fake.calls.clear()
        await s.ensure("h3image")                                      # 次に使うときは起動し直す(reload ではない)
        self.assertEqual(fake.calls, [("post", "unload", "11"), ("stop", "h3"), ("start", "h3image")])

    async def test_low_ram_does_not_stop_a_busy_engine(self):
        fake = Fake(unload_code=409)                                   # 生成中: unload が断られる
        s = self.make(fake)
        s.stop_on_switch = True
        await s.ensure("h3image")
        with self.assertRaises(Busy):
            await s.ensure("h3")
        self.assertNotIn(("stop", "h3image"), fake.calls)
        self.assertEqual((s.comps["h3image"].state, s.gpu_resident), ("ready", "h3image"))

    async def test_low_ram_stops_engines_left_unloaded(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3image")
        await s.ensure("h3")                                           # まだ降ろすだけ(h3image は unloaded のまま残る)
        self.assertEqual(s.comps["h3image"].state, "unloaded")
        s.stop_on_switch = True
        fake.calls.clear()
        await s.ensure("ace")                                          # h3 を降ろして止め、残っていた h3image も止める
        self.assertEqual(fake.calls, [("post", "unload", "11"), ("stop", "h3"), ("stop", "h3image"), ("start", "ace")])
        self.assertEqual([s.comps[n].state for n in ("h3", "h3image", "ace")], ["stopped", "stopped", "ready"])

    async def test_aivis_never_touches_resident(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3")
        fake.calls.clear()
        await s.ensure("aivis")
        self.assertEqual(fake.calls, [("start", "aivis")])
        self.assertEqual(s.gpu_resident, "h3")

    async def test_ensure_resident_is_noop(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3")
        fake.calls.clear()
        await s.ensure("h3")
        self.assertEqual(fake.calls, [])

    async def test_launch_reports_error(self):
        fake = Fake(unload_code=409)
        s = self.make(fake)
        await s.ensure("h3image")
        op = s.launch("ensure", "h3")
        await asyncio.gather(*s._tasks)
        self.assertTrue(op.done)
        self.assertIn("切り替えられません", op.error)


class GpuHoldTest(unittest.IsolatedAsyncioTestCase):
    """AI 拡大の道具が GPU を押さえる口(hold_gpu / release_gpu)と、仕事中でないエンジンを GPU から降ろす口(vacate_gpu)。"""

    REASON = "AI 拡大(SeedVR2)が GPU を使っています"

    def make(self, fake, mode="exclusive", **kw):
        s = SchedulerTest.make(self, fake)
        s.mode = mode
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    async def test_hold_makes_plan_wait_with_the_reason_and_release_clears_it(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3")
        notified = []
        s.watch(lambda: notified.append(1))
        self.assertEqual(s.plan("h3").action, "ready")
        s.hold_gpu("job1", self.REASON)
        self.assertTrue(s.gpu_held())
        for name in ("h3", "h3image", "ace"):                       # 載っているエンジンでも、新しい仕事は始めない
            plan = s.plan(name)
            self.assertEqual((plan.action, plan.reason, plan.blockers, plan.needs), ("wait", self.REASON, [], set()), name)
        self.assertEqual(s.plan("aivis").action, "ready")            # GPU を使わないエンジンは関係ない
        self.assertEqual(s.plan("h3", admitting=True).action, "ready")   # 押さえる前に割り当てた仕事が載る直前の判定は待たせない(互いに待ち続けないように)
        self.assertEqual(s.hold_reason(), self.REASON)
        s.release_gpu("job1")
        self.assertFalse(s.gpu_held())
        self.assertEqual((s.plan("h3").action, s.hold_reason()), ("ready", ""))
        self.assertEqual(len(notified), 2)                            # 押さえた時と外した時に、JobRunner に見直させる
        s.release_gpu("job1")                                         # 二度外しても何も起きない
        self.assertEqual(len(notified), 2)

    async def test_share_plan_also_waits_while_held(self):
        s = self.make(Fake(), mode="share", total_mib=48 * 1024)
        s.hold_gpu("j", self.REASON)
        self.assertEqual((s.plan("h3").action, s.plan("h3").reason), ("wait", self.REASON))
        self.assertNotEqual(s.plan("h3", admitting=True).action, "wait")

    async def test_start_is_refused_while_held(self):
        fake = Fake()
        s = self.make(fake)
        s.hold_gpu("j", self.REASON)
        with self.assertRaises(S.SwitchError) as cm:
            await s.start("h3")
        self.assertEqual(cm.exception.message, f"h3 を起動できません({self.REASON})。終わってからもう一度押してください")
        await s.start("aivis")                                        # CPU のエンジンは起こせる
        self.assertEqual(fake.calls, [("start", "aivis")])

    async def test_vacate_releases_idle_residents_and_skips_busy_ones(self):
        fake = Fake()
        s = self.make(fake, mode="share", total_mib=96 * 1024)
        await s.ensure("h3")
        await s.ensure("h3image")
        self.assertEqual(set(s.residents), {"h3", "h3image"})
        s.mark_busy("h3")                                             # 生成中のエンジンは降ろさない
        fake.calls.clear()
        self.assertEqual(await s.vacate_gpu(), ["h3image"])
        self.assertEqual(fake.calls, [("post", "unload", "12")])
        self.assertEqual((set(s.residents), s.comps["h3image"].state, s.comps["h3"].state), ({"h3"}, "unloaded", "ready"))
        self.assertTrue(list(s.operations.values())[-1].done)
        s.mark_idle("h3")
        self.assertEqual(await s.vacate_gpu(), ["h3"])
        self.assertEqual(s.residents, {})
        self.assertEqual(await s.vacate_gpu(), [])                    # 何も載っていなければ何もしない

    async def test_vacate_in_exclusive_mode_stops_what_cannot_unload_and_respects_stop_on_switch(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("ace")                                         # unload できない: 止める
        fake.calls.clear()
        self.assertEqual(await s.vacate_gpu(), ["ace"])
        self.assertEqual((fake.calls, s.gpu_resident, s.comps["ace"].state), ([("stop", "ace")], None, "stopped"))
        await s.ensure("h3")
        s.stop_on_switch = True                                       # RAM の少ない PC: 降ろしたエンジンのプロセスも止める
        fake.calls.clear()
        op = s.new_operation("vacate", "gpu")
        self.assertEqual(await s.vacate_gpu(op), ["h3"])
        self.assertEqual(fake.calls, [("post", "unload", "11"), ("stop", "h3")])
        self.assertFalse(op.done)                                     # 渡された操作は、呼んだ側が閉じる

    async def test_vacate_skips_an_engine_that_refuses(self):
        fake = Fake(unload_code=409)                                  # 生成中で unload を断られた
        s = self.make(fake)
        await s.ensure("h3")
        op = s.new_operation("vacate", "gpu")
        self.assertEqual(await s.vacate_gpu(op), [])
        self.assertEqual(s.gpu_resident, "h3")
        self.assertIn("h3 は GPU から降ろせませんでした: 生成中のエンジンがあるので切り替えられません", [x["msg"] for x in op.steps])


if __name__ == "__main__":
    unittest.main()


class ExternalCoexistTest(unittest.IsolatedAsyncioTestCase):
    """止められない外部のエンジン(ACE)が GPU にいるとき: 空きがあれば同居、無ければ分かる言葉で断る。"""

    def make(self, fake, free_mib):
        specs = {"h3": spec("h3", port=11), "ace": spec("ace", can_unload=False, port=13)}
        specs["h3"].vram_need_mib = 12000
        patches = [mock.patch.object(S, "http_get_json", fake.get), mock.patch.object(S, "http_post", fake.post),
                   mock.patch.object(S.procman, "start", fake.start), mock.patch.object(S.procman, "stop", fake.stop),
                   mock.patch.object(S.procman, "adopt_if_running", lambda sp: None),
                   mock.patch.object(S.procman, "is_alive", lambda p: p is not None),
                   mock.patch.object(S.procman, "log_tail", lambda n, k=20: "")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        monitor = types.SimpleNamespace(snapshot=lambda: {"gpu": {"total_mib": 97887, "used_mib": 97887 - free_mib}})
        s = Scheduler(specs, monitor=monitor, poll_s=0.01)
        s.gpu_wait_s = 0
        ace = s.comps["ace"]
        ace.proc, ace.external = types.SimpleNamespace(spec=specs["ace"], popen=None, external=True, pid=None, job=None), True
        ace.state, s.gpu_resident = "ready", "ace"
        return s

    async def test_coexists_when_gpu_has_room(self):
        fake = Fake()
        s = self.make(fake, free_mib=60000)
        await s.ensure("h3")
        self.assertEqual(fake.calls, [("start", "h3")])          # ACE は止めない
        self.assertEqual((s.comps["ace"].state, s.comps["h3"].state, s.gpu_resident), ("ready", "ready", "h3"))

    async def test_refuses_with_hint_when_no_room(self):
        fake = Fake()
        s = self.make(fake, free_mib=4000)
        with self.assertRaises(S.SwitchError) as ctx:
            await s.ensure("h3")
        self.assertIn("同居できません", ctx.exception.message)
        self.assertIn("port", ctx.exception.message)
        self.assertEqual(fake.calls, [])

    async def test_a_closed_external_ace_is_forgotten_instead_of_refused(self):
        fake = DeadPorts({"13"})                                   # 外部の ACE は閉じられた(準備確認が応答しない)
        s = self.make(fake, free_mib=4000)
        await s.ensure("h3")
        self.assertEqual(fake.calls, [("start", "h3")])
        ace = s.comps["ace"]
        self.assertEqual((ace.state, ace.external, ace.proc, s.gpu_resident), ("stopped", False, None, "h3"))


class DeadPorts(Fake):
    """指定したポートのエンジンは、もう動いていない(接続できない)。"""

    def __init__(self, dead: set, unload_code=200):
        super().__init__(unload_code)
        self.dead = dead

    async def get(self, url, timeout=3.0):
        return (None, None) if url.split(":")[2].split("/")[0] in self.dead else (200, {})

    async def post(self, url, timeout=30.0):
        code = await super().post(url, timeout)
        return None if url.split(":")[2].split("/")[0] in self.dead else code


class ClosedThenStarted(DeadPorts):
    """閉じられていたエンジンは、管理役が起動し直すと応答するようになる。"""

    def start(self, sp):
        self.dead.discard(str(sp.port))
        return super().start(sp)


class ClosedExternalTest(unittest.IsolatedAsyncioTestCase):
    """外部で動いていたエンジン(取り込んで常駐の記録にあるもの)が閉じられたとき、unload が届かないまま他のエンジンの仕事を失敗させ続けない。"""

    def make(self, fake, mode="exclusive"):
        specs = {"h3": spec("h3", port=11), "h3image": spec("h3image", port=12)}
        patches = [mock.patch.object(S, "http_get_json", fake.get), mock.patch.object(S, "http_post", fake.post),
                   mock.patch.object(S.procman, "start", fake.start), mock.patch.object(S.procman, "stop", fake.stop),
                   mock.patch.object(S.procman, "adopt_if_running", lambda sp: None),
                   mock.patch.object(S.procman, "is_alive", lambda p: p is not None),
                   mock.patch.object(S.procman, "log_tail", lambda n, k=20: "")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        s = Scheduler(specs, monitor=None, poll_s=0.01, mode=mode)
        h3 = s.comps["h3"]
        h3.proc, h3.external, h3.state = types.SimpleNamespace(spec=specs["h3"], popen=None, external=True, pid=None, job=None), True, "ready"
        s.gpu_resident = "h3"
        return s

    async def test_a_closed_external_resident_is_forgotten_and_the_next_component_loads(self):
        fake = DeadPorts({"11"})
        s = self.make(fake)
        await s.ensure("h3image")
        self.assertEqual(fake.calls, [("post", "unload", "11"), ("start", "h3image")])
        h3 = s.comps["h3"]
        self.assertEqual((h3.state, h3.external, h3.proc, s.gpu_resident), ("stopped", False, None, "h3image"))

    async def test_a_closed_external_engine_is_started_again_when_it_is_needed(self):
        # 外で動かしていたエンジンを取り込んだあと、そのエンジンが閉じられた。次にそのエンジンを使うとき、ready の記録を信じて
        # 「通信できません」で失敗させず、管理役が起動し直す(exclusive / share の両方)
        for mode in ("exclusive", "share"):
            with self.subTest(mode=mode):
                fake = ClosedThenStarted({"11"})
                s = self.make(fake, mode=mode)
                if mode == "share":
                    s.residents["h3"] = S.Resident(budget_mib=1)
                await s.ensure("h3")
                self.assertEqual([c for c in fake.calls if c[0] == "start"], [("start", "h3")])
                h3 = s.comps["h3"]
                self.assertEqual((h3.state, h3.external), ("ready", False))

    async def test_a_live_external_engine_is_used_as_it_is(self):
        fake = Fake()
        s = self.make(fake)
        await s.ensure("h3")
        self.assertEqual([c for c in fake.calls if c[0] == "start"], [])
        self.assertEqual((s.comps["h3"].state, s.comps["h3"].external), ("ready", True))

    async def test_a_live_external_that_does_not_unload_still_fails(self):
        fake = Fake(unload_code=500)                               # 応答はある(動いている)が unload に失敗: 今までどおり失敗にする
        s = self.make(fake)
        with self.assertRaisesRegex(S.SwitchError, "unload に失敗しました"):
            await s.ensure("h3image")
        self.assertEqual((s.comps["h3"].state, s.comps["h3"].external, s.gpu_resident), ("ready", True, "h3"))

    async def test_share_mode_victim_that_was_closed_is_forgotten(self):
        fake = DeadPorts({"11"})
        s = self.make(fake, mode="share")
        s.total_mib = 20 * 1024
        s.residents = {"h3": S.Resident(budget_mib=16 * 1024)}
        s.comps["h3image"].spec.vram_budget_gb = 10                # 2 つは収まらない: h3 を降ろす
        await s.ensure("h3image")
        self.assertEqual(set(s.residents), {"h3image"})
        self.assertEqual(s.comps["h3"].state, "stopped")


class ResidentLlmTest(unittest.IsolatedAsyncioTestCase):
    """同梱 LLM を GPU に置いたまま([llm] resident)の exclusive: 載せるエンジンに、残りの VRAM を利用枠として渡す。"""

    class FakeEnv(Fake):
        def start(self, sp, extra_env=None):
            self.calls.append(("start", sp.name, dict(extra_env or {})))
            return super().start(sp)

    def make(self, used_mib: int, resident: bool):
        fake = self.FakeEnv()
        h3 = spec("h3", port=11)
        h3.budget_env = lambda mib: {"BUDGET": str(mib)}
        specs = {"h3": h3, "aivis": spec("aivis", uses_gpu=False, can_unload=False, port=14)}
        patches = [mock.patch.object(S, "http_get_json", fake.get), mock.patch.object(S, "http_post", fake.post),
                   mock.patch.object(S.procman, "start", fake.start), mock.patch.object(S.procman, "stop", fake.stop),
                   mock.patch.object(S.procman, "adopt_if_running", lambda sp: None),
                   mock.patch.object(S.procman, "is_alive", lambda p: p is not None),
                   mock.patch.object(S.procman, "log_tail", lambda n, k=20: "")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        monitor = types.SimpleNamespace(snapshot=lambda: {"gpu": {"used_mib": used_mib, "total_mib": 16380}})
        s = Scheduler(specs, monitor=monitor, poll_s=0.01, mode="exclusive", total_mib=16380)
        s.llm_resident = resident
        return s, fake

    async def test_the_engine_gets_the_remaining_vram_as_its_budget(self):
        s, fake = self.make(used_mib=7400, resident=True)          # LLM 約 6.8GB + 画面表示 0.6GB が載っている
        await s.ensure("h3")
        start = next(c for c in fake.calls if c[0] == "start")
        self.assertEqual(start, ("start", "h3", {"BUDGET": str(16380 - 7400 - S.RESIDENT_LLM_MARGIN_MIB)}))
        self.assertEqual(s.comps["h3"].budget_mib, 16380 - 7400 - S.RESIDENT_LLM_MARGIN_MIB)
        self.assertEqual(s.gpu_resident, "h3")                      # exclusive の常駐の扱いは今までどおり

    async def test_without_a_resident_llm_nothing_changes(self):
        s, fake = self.make(used_mib=7400, resident=False)
        await s.ensure("h3")
        self.assertEqual(next(c for c in fake.calls if c[0] == "start"), ("start", "h3", {}))
        self.assertIsNone(s.comps["h3"].budget_mib)

    async def test_cpu_engines_get_no_budget(self):
        s, fake = self.make(used_mib=7400, resident=True)
        await s.ensure("aivis")
        self.assertEqual(next(c for c in fake.calls if c[0] == "start"), ("start", "aivis", {}))
