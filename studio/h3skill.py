# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MiniMax-H3 の公式プロンプトスキル(h3-prompt-writing)の参照ファイル。

動画タブのプロンプト強化は、エンジン(MiniMax-H3)の h3-official モードに頼む。エンジンはそのとき、自分のフォルダの
skills_cache/h3-prompt-writing/ にある SKILL.md・base-en.txt・ref-en.txt を読む(公式リポジトリにライセンス表記が無いので、
エンジンは同梱せず、scripts/fetch_h3_skill.py で GitHub から取る方針)。skills_cache はエンジンの git 管理外なので、クローンしただけ
では無く、取っていない PC では強化が「公式スキルのリファレンスが見つかりません」で失敗する(2026-12-17 のライト版のラップトップ)。

管理役は、取得そのものはエンジンのスクリプトに任せ(取るファイルの一覧はエンジン側が持つ)、「無ければそれを流す」だけを行う:
setup の終わり、update の仕上げ、強化の直前(無ければ取ってから頼む)。ネットワークが無ければ、手で取るコマンドを添えて知らせる。
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

FILES = ("SKILL.md", "base-en.txt", "ref-en.txt")      # エンジンの scripts/fetch_h3_skill.py が skills_cache/h3-prompt-writing/ に置く 3 つ
SCRIPT = Path("scripts") / "fetch_h3_skill.py"
TIMEOUT_S = 180


def cache_dir(engine_dir) -> Path:
    return Path(engine_dir) / "skills_cache" / "h3-prompt-writing"


def missing(engine_dir) -> list:
    """無い(か空の)参照ファイルの名前。"""
    d = cache_dir(engine_dir)
    return [n for n in FILES if not (d / n).is_file() or (d / n).stat().st_size == 0]


def ready(engine_dir) -> bool:
    return not missing(engine_dir)


def python_for(engine_dir, plat: str = None) -> str:
    """スクリプトを動かす python。エンジンの venv(venv → .venv の順)、無ければ管理役自身の python(スクリプトは標準ライブラリだけで動く)。"""
    sub = "Scripts/python.exe" if (plat or sys.platform) == "win32" else "bin/python"
    for v in ("venv", ".venv"):
        p = Path(engine_dir) / v / sub
        if p.is_file():
            return str(p)
    return sys.executable


def fetch_argv(engine_dir, plat: str = None) -> Optional[list]:
    """取得のコマンド(エンジンのフォルダで実行する)。エンジンにスクリプトが無ければ None(2026 年 8 月より古いエンジン)。"""
    if not (Path(engine_dir) / SCRIPT).is_file():
        return None
    return [python_for(engine_dir, plat), str(SCRIPT)]


def manual_hint(engine_dir, plat: str = None) -> str:
    win = (plat or sys.platform) == "win32"
    py = fetch_argv(engine_dir, plat)
    py = py[0] if py else ("venv\\Scripts\\python" if win else "venv/bin/python")
    script = "scripts\\fetch_h3_skill.py" if win else "scripts/fetch_h3_skill.py"
    return f"cd {engine_dir} のあと {py} {script}"


def fetch(engine_dir, run: Optional[Callable] = None, plat: str = None, timeout: float = TIMEOUT_S) -> tuple:
    """参照ファイルを取る(エンジンの scripts/fetch_h3_skill.py を流す)。(取れたか, 知らせの文)。run は subprocess.run(検査で差し替える)。"""
    run = run or subprocess.run
    engine_dir = Path(engine_dir)
    argv = fetch_argv(engine_dir, plat)
    if argv is None:
        return False, (f"MiniMax-H3 に取得のスクリプト({SCRIPT})がありません。エンジンが古いので、エンジンを更新してください(update)")
    try:
        r = run(argv, cwd=str(engine_dir), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"公式スキルの参照を取れませんでした({type(e).__name__}: {e})。ネットワークを確かめて、手で取るには: {manual_hint(engine_dir, plat)}"
    if r.returncode != 0 or not ready(engine_dir):
        tail = "\n".join((r.stderr or r.stdout or "").strip().splitlines()[-3:])
        return False, (f"公式スキルの参照を取れませんでした(終了コード {r.returncode}{': ' + tail if tail else ''})。"
                       f"ネットワークを確かめて、手で取るには: {manual_hint(engine_dir, plat)}")
    return True, f"公式スキルの参照(h3-prompt-writing)を取りました: {cache_dir(engine_dir)}"


async def ensure(engine_dir) -> Optional[str]:
    """無ければ取る(別スレッド)。取れなければ、その理由の文。あれば・取れたら None。"""
    if engine_dir is None or ready(engine_dir):
        return None
    ok, msg = await asyncio.to_thread(fetch, engine_dir)
    return None if ok else msg
