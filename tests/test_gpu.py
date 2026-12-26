# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import time
import unittest
from unittest import mock

from studio import gpu
from studio.gpu import localized_counter_path, parse_perflib, parse_smi

SAMPLE = "0, NVIDIA GeForce RTX 3090, 1234, 24576, 7\n1, NVIDIA GeForce RTX 3060, 100, 12288, 0\n"


class GpuTest(unittest.TestCase):
    def test_parse_picks_index(self):
        self.assertEqual(parse_smi(SAMPLE, 1)["total_mib"], 12288)
        self.assertEqual(parse_smi(SAMPLE, 0), {"index": 0, "count": 2, "name": "NVIDIA GeForce RTX 3090", "used_mib": 1234, "total_mib": 24576, "util": 7})

    def test_parse_garbage(self):
        self.assertIsNone(parse_smi("No devices were found"))

    def test_perflib_parse(self):
        self.assertEqual(parse_perflib("1\r\n1847\r\n2\r\nSystem\r\n\r\n"), {1: "1847", 2: "System"})
        self.assertEqual(parse_perflib(""), {})

    def test_perflib_localized_path(self):
        en = "2\nSystem\n1500\nGPU Process Memory\n1502\nShared Usage\n1504\nDedicated Usage\n"
        ja = "2\nシステム\n1500\nGPU プロセス メモリ\n1502\n共有使用量\n1504\n専用使用量\n"
        self.assertEqual(localized_counter_path(en, ja), "\\GPU プロセス メモリ(*)\\共有使用量")
        self.assertEqual(localized_counter_path(en, en), "\\GPU Process Memory(*)\\Shared Usage")

    def test_perflib_missing(self):
        self.assertIsNone(localized_counter_path("2\nSystem\n", "2\nシステム\n"))
        # 現地語側に番号が無いときも None(呼び出し側が英語のパスに戻す)
        self.assertIsNone(localized_counter_path("1500\nGPU Process Memory\n1502\nShared Usage\n", "1500\nGPU\n"))

    def test_shared_read_throttled(self):
        m, t0 = gpu.GpuMonitor(), time.time()
        with mock.patch.object(gpu.sys, "platform", "win32"), mock.patch.object(gpu, "read_shared_mib", return_value=100) as rd:
            m._update_shared(None, t0)
            m._update_shared(None, t0 + 2)      # 10 秒未満は前の値を使う
            self.assertEqual(rd.call_count, 1)
            m._update_shared(None, t0 + gpu.SHARED_CACHE_S + 1)
            self.assertEqual(rd.call_count, 2)

    def test_shared_total_is_half_of_ram_on_windows_only(self):
        self.assertEqual(gpu.shared_total_mib(32 * 1024 ** 3, "win32"), 16 * 1024)
        self.assertIsNone(gpu.shared_total_mib(32 * 1024 ** 3, "linux"))
        self.assertIsNone(gpu.shared_total_mib(0, "win32"))
        m = gpu.GpuMonitor()
        with mock.patch.object(gpu.sys, "platform", "win32"), mock.patch.object(gpu, "read_shared_mib", return_value=512), \
                mock.patch.object(m, "_read_gpu", return_value=None):
            m.poll()
        snap = m.snapshot()
        self.assertEqual((snap["shared_gpu_mib"], snap["shared_gpu_total_mib"]), (512, int(gpu.psutil.virtual_memory().total / 2 / 1048576)))
        with mock.patch.object(m, "_read_gpu", return_value=None):
            m.poll()                                                           # Linux(このテストの外の platform)では null
        if gpu.sys.platform != "win32":
            self.assertIsNone(m.snapshot()["shared_gpu_total_mib"])

    def _spill(self, gpu_now, grow=1500):
        """生成中に共有 GPU メモリが grow MiB 増えたとき、警告が出るか。"""
        m, t0 = gpu.GpuMonitor(generating=lambda: True), time.time()
        with mock.patch.object(gpu.sys, "platform", "win32"), \
                mock.patch.object(gpu, "read_shared_mib", side_effect=[186, 186 + grow]):
            for dt in (0, 2, 4, 6, 8):                          # 2 秒おきの監視(共有 GPU メモリは前の値を使う)
                m._update_shared(gpu_now, t0 + dt)
            return m._update_shared(gpu_now, t0 + gpu.SHARED_CACHE_S + 0.5)

    def test_pinned_buffer_with_free_vram_is_not_spill(self):
        # 8GB の実機: 専用 5.3 GB のまま、エンジンの作業用バッファで共有 GPU メモリが 186 -> 1689 MiB
        self.assertIsNone(self._spill({"used_mib": 5300, "total_mib": 8188}))

    def test_shared_growth_with_full_vram_is_spill(self):
        self.assertEqual(self._spill({"used_mib": 7900, "total_mib": 8188}), gpu.WARN_SPILL)
        self.assertIsNone(self._spill({"used_mib": 7900, "total_mib": 8188}, grow=500))   # 増え方が小さければ出さない

    def test_spill_without_gpu_reading_keeps_old_rule(self):
        self.assertEqual(self._spill(None), gpu.WARN_SPILL)

    def _watch(self, series, used, total, staging):
        """10 秒おきに読んだ共有 GPU メモリ series を 2 秒おきの監視に流し、警告の条件を満たした読み取りの番号を返す。"""
        m, clock, hits = gpu.GpuMonitor(generating=lambda: True, staging=lambda: staging), [0.0], []
        with mock.patch.object(gpu.sys, "platform", "win32"), mock.patch.object(gpu, "read_shared_mib", side_effect=series), \
                mock.patch.object(gpu.time, "time", side_effect=lambda: clock[0]):
            for i in range(len(series)):
                for dt in range(0, int(gpu.SHARED_CACHE_S), int(gpu.POLL_S)):
                    clock[0] = 1000.0 + i * gpu.SHARED_CACHE_S + dt
                    m._warn_until = 0.0                          # 30 秒の出し続けを除いて、その回の判定だけを見る
                    if m._update_shared({"used_mib": used, "total_mib": total}, clock[0]) and i not in hits:
                        hits.append(i)
        return hits

    def test_h3_staging_buffer_on_a_full_6gb_card_is_not_spill(self):
        # RTX 3050 6GB の実機: 専用 5430 MiB + ブラウザなど 200 MiB(92%)、作業用バッファで共有 GPU メモリが 102 -> 1758 MiB(2026-12-26)
        series = [102, 104, 1758, 1758, 1742, 197]
        self.assertEqual(self._watch(series, 5630, 6144, gpu.H3_STAGING_MIB), [])
        self.assertEqual(self._watch(series, 5630, 6144, 0), [2])          # 差し引かなければ、従来どおり誤って出る

    def test_h3_real_spill_still_warns(self):
        full = (5900, 6144, gpu.H3_STAGING_MIB)
        self.assertEqual(self._watch([102, 4200], *full), [1])                        # いちどに増えた
        self.assertEqual(self._watch([102, 1758, 2500, 3300, 4100], *full), [3, 4])   # バッファのあとで、少しずつ増えた
        self.assertEqual(self._watch([102, 4200], 5000, 6144, gpu.H3_STAGING_MIB), [])   # 専用 VRAM に余裕があれば出さない

    def test_staging_only_for_h3(self):
        self.assertEqual([gpu.staging_mib(c) for c in (set(), {"ace"}, {"h3"}, {"ace", "h3"})],
                         [0, 0, gpu.H3_STAGING_MIB, gpu.H3_STAGING_MIB])

    def test_shared_gives_up_after_failures(self):
        m, t0 = gpu.GpuMonitor(), time.time()
        with mock.patch.object(gpu.sys, "platform", "win32"), mock.patch.object(gpu, "read_shared_mib", return_value=None) as rd:
            for i in range(6):
                m._update_shared(None, t0 + i * 100)
            self.assertEqual(rd.call_count, gpu.SHARED_MAX_FAILS)


if __name__ == "__main__":
    unittest.main()
