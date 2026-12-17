# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MiniMax-H3 の公式プロンプトスキルの参照(skills_cache/h3-prompt-writing)。無ければエンジンの scripts/fetch_h3_skill.py を流す(studio/h3skill.py)。
setup の終わりと update の終わりにも、無ければ取る。"""
import importlib.util
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from studio import h3skill
from studio.config import Settings

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _engine(root: Path, script: bool = True, venv: bool = False) -> Path:
    d = root / "minimax-h3"
    (d / "scripts").mkdir(parents=True)
    if script:
        (d / "scripts" / "fetch_h3_skill.py").write_text("# stub\n")
    if venv:
        (d / "venv" / "bin").mkdir(parents=True)
        (d / "venv" / "bin" / "python").write_text("")
    return d


def _writer(engine: Path, names=h3skill.FILES, rc: int = 0):
    """取得のスクリプトの代わり: 呼ばれたら参照ファイルを置く(引数とフォルダを記録)。"""
    calls = []

    def run(argv, cwd=None, **kw):
        calls.append((argv, cwd))
        h3skill.cache_dir(engine).mkdir(parents=True, exist_ok=True)
        for n in names:
            (h3skill.cache_dir(engine) / n).write_text("x")
        return subprocess.CompletedProcess(argv, rc, stdout="[OK]\n", stderr="" if rc == 0 else "[FAIL] https://raw... -> URLError\n")
    return run, calls


class H3SkillTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)

    def tearDown(self):
        self._t.cleanup()

    def test_missing_and_ready(self):
        d = _engine(self.root)
        self.assertEqual(h3skill.missing(d), ["SKILL.md", "base-en.txt", "ref-en.txt"])
        self.assertFalse(h3skill.ready(d))
        h3skill.cache_dir(d).mkdir(parents=True)
        for n in h3skill.FILES:
            (h3skill.cache_dir(d) / n).write_text("x")
        (h3skill.cache_dir(d) / "ref-en.txt").write_text("")                  # 空のファイルは無いのと同じ(取得が途中で切れた)
        self.assertEqual(h3skill.missing(d), ["ref-en.txt"])

    def test_fetch_uses_the_engine_script_and_its_venv(self):
        d = _engine(self.root, venv=True)
        self.assertEqual(h3skill.fetch_argv(d, plat="linux"), [str(d / "venv" / "bin" / "python"), "scripts/fetch_h3_skill.py"])
        self.assertEqual(h3skill.python_for(_engine(self.root / "other"), plat="linux"), sys.executable)   # venv が無ければ管理役の python
        run, calls = _writer(d)
        ok, msg = h3skill.fetch(d, run=run, plat="linux")
        self.assertTrue(ok)
        self.assertIn("取りました", msg)
        self.assertEqual(calls[0][1], str(d))                                   # エンジンのフォルダで流す(スクリプトは相対パス)
        self.assertTrue(h3skill.ready(d))

    def test_fetch_failures_tell_how_to_do_it_by_hand(self):
        d = _engine(self.root, script=False)
        ok, msg = h3skill.fetch(d, run=lambda *a, **k: self.fail("スクリプトが無いのに流した"))
        self.assertFalse(ok)
        self.assertIn("スクリプト", msg)
        d = _engine(self.root / "b")
        run, _ = _writer(d, names=("SKILL.md",), rc=1)                          # 一部しか取れなかった
        ok, msg = h3skill.fetch(d, run=run, plat="win32")
        self.assertFalse(ok)
        self.assertIn("終了コード 1", msg)
        self.assertIn("URLError", msg)
        self.assertIn("scripts\\fetch_h3_skill.py", msg)                      # 手で取るコマンド(Windows の書き方)

        def boom(*a, **k):
            raise OSError("no python")
        ok, msg = h3skill.fetch(_engine(self.root / "c"), run=boom)
        self.assertFalse(ok)
        self.assertIn("no python", msg)

    def test_ensure_is_quiet_when_present_or_unknown(self):
        import asyncio
        self.assertIsNone(asyncio.run(h3skill.ensure(None)))
        d = _engine(self.root)
        h3skill.cache_dir(d).mkdir(parents=True)
        for n in h3skill.FILES:
            (h3skill.cache_dir(d) / n).write_text("x")
        self.assertIsNone(asyncio.run(h3skill.ensure(d)))

    def test_update_fetches_at_the_end_when_missing(self):
        U = _load("studio_update_script", ROOT / "scripts" / "update.py")
        d = _engine(self.root)
        cfg = Settings({"components": {"h3": {"dir": str(d)}}}, self.root)
        run, calls = _writer(d)
        self.assertTrue(U.ensure_h3_skill(cfg, plat="linux", run=run))
        self.assertEqual(len(calls), 1)
        self.assertIsNone(U.ensure_h3_skill(cfg, plat="linux", run=run))       # そろっていれば何もしない
        self.assertEqual(len(calls), 1)
        none = Settings({"components": {"h3": {"dir": str(self.root / "nowhere")}}}, self.root)
        self.assertIsNone(U.ensure_h3_skill(none, plat="linux", run=run))     # エンジンのフォルダが無ければ何もしない

    def test_setup_fetches_when_missing(self):
        S = _load("studio_setup_script", ROOT / "scripts" / "setup.py")
        d = _engine(self.root)
        run, calls = _writer(d)
        from unittest import mock
        with mock.patch.object(h3skill.subprocess, "run", run):
            self.assertTrue(S.ensure_h3_skill(d))
            self.assertTrue(S.ensure_h3_skill(d))                               # 2 回目は取らない
        self.assertEqual(len(calls), 1)
