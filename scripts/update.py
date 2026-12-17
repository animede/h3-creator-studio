#!/usr/bin/env python
# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""YUZU Creator Studio の更新(update.sh / update.bat から呼ばれる)。

スタジオ本体と、入っているエンジン(components/ などにある git のクローン)を、まとめて新しくする。スタジオのフォルダで git pull しても
エンジンは新しくならないので、これ 1 つで両方を済ませる。スタジオは止めてから実行する(動いていたら、何もせずに知らせて終わる)。

  python scripts/update.py              # スタジオ本体と入っているエンジンを更新する
  python scripts/update.py --check      # 更新があるかを確かめるだけ(取得元を見に行くだけで、何も変えない)
  python scripts/update.py --only h3    # 対象を絞る(studio,h3,h3image,ace をカンマ区切りで)

すること:
  1. スタジオ本体、エンジンの順に、取得元から「早送り」できる分だけを取り込む(git pull --ff-only と同じ)。手元の変更は消さない。
     早送りできない(手元の変更と重なる・手元と取得元が分かれている・ネットワークが無い など)ときは、理由と対処を出して、そのフォルダは飛ばす。
  2. スタジオ本体が新しくなったら、管理役の環境(.venv)に requirements.txt を入れる(setup.bat / setup.sh の [2/3] と同じ。足りないもの・
     版の合わないものだけ)。エンジンは、依存関係のファイル(requirements.txt など)が変わったときだけ、そのエンジンの install をやり直す。
     ただし、いまの版で使うエンジンで、その環境がすでにあるときだけ。更新は、環境を新しく作ったり、部品を足したりしない(それは setup の仕事。
     2026-12-16 の実機で、仕上げに setup を流したら、ライト版では使わないエンジンの環境を一から作って torch と llama.cpp を取得した)。
  3. 最後に、何がどの版からどの版になったかをまとめて出す。

2 は、取り込んだ新しいコードで行うために、新しいプロセス(--finish)で走らせる。途中で止まっても、残りは logs/update_pending.json に控えてあり、
もう一度実行すると続きから進む。経過は logs/update.log にも追記する。部品は studio/updater.py。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from studio import h3skill, updater  # noqa: E402

SUMMARY_SUBJECTS = 5          # まとめに出す件名の数
SUBJECT_CHARS = 56            # 件名を 1 行に収める長さ(日本語は 1 文字が 2 桁。120 桁の画面で折り返さない)
EXIT_RUNNING = 3              # スタジオが動いているので、何もしなかった

_log_file = None
_log_path: Optional[Path] = None


def say(msg: str = "") -> None:
    print(msg, flush=True)
    if _log_file is not None:
        try:
            _log_file.write(msg + "\n")
            _log_file.flush()
        except (OSError, ValueError):
            pass


def open_log(root: Path) -> Optional[Path]:
    """logs/update.log に追記する(画面を閉じても、何が起きたか後から分かるように)。開けなくても更新は続ける。"""
    global _log_file, _log_path
    try:
        (root / "logs").mkdir(exist_ok=True)
        _log_path = root / "logs" / "update.log"
        _log_file = open(_log_path, "a", encoding="utf-8")
    except OSError:
        _log_file, _log_path = None, None
    return _log_path


def close_log() -> None:
    global _log_file
    if _log_file is not None:
        try:
            _log_file.close()
        except OSError:
            pass
    _log_file = None


def is_win(plat: str = None) -> bool:
    return (plat or sys.platform) == "win32"


def launcher(name: str, plat: str = None) -> str:
    """利用者に見せるコマンドの名前(.\\update.bat / ./update.sh など)。"""
    return f".\\{name}.bat" if is_win(plat) else f"./{name}.sh"


def git_hint(plat: str = None) -> str:
    return ("winget install --id Git.Git -e --source winget(入れたら、この画面を閉じて開き直してください)" if is_win(plat)
            else "sudo apt install git")


def load_cfg(root: Path):
    from studio.config import load_settings
    return load_settings(root)


# ---- 取り込んだ後の仕上げ(--finish。新しいプロセス = 取り込んだ新しいコードで走る) ----

def shown(argv: list, plat: str = None) -> str:
    """画面に出すコマンドの書き方。"""
    return subprocess.list2cmdline(argv) if is_win(plat) else shlex.join(argv)


def uv_hint(plat: str = None) -> str:
    return ("winget install --id astral-sh.uv -e --source winget(入れたら、この画面を閉じて開き直してください)" if is_win(plat)
            else "curl -LsSf https://astral.sh/uv/install.sh | sh")


def find_uv(plat: str = None, which: Callable = shutil.which, home: Path = None, env: dict = None) -> Optional[str]:
    """uv の場所。PATH に無ければ、インストーラの置き場所を見る(setup.bat / setup.sh、setup.py の ensure_uv_on_path と同じ場所)。"""
    found = which("uv")
    if found:
        return found
    home = Path(home) if home else Path.home()
    env = os.environ if env is None else env
    exe = "uv.exe" if is_win(plat) else "uv"
    places = [home / ".local" / "bin", home / ".cargo" / "bin"]
    if env.get("LOCALAPPDATA"):
        places.append(Path(env["LOCALAPPDATA"]) / "Microsoft" / "WinGet" / "Links")
    for d in places:
        if (d / exe).is_file():
            return str(d / exe)
    return None


def studio_env_argv(root: Path, uv: str, plat: str = None) -> list:
    """管理役の環境(.venv)に、スタジオ本体の requirements.txt を入れるコマンド(setup.bat / setup.sh の [2/3] と同じ)。
    足りないもの・版の合わないものだけを入れる(揃っていれば、何も取得せずに終わる)。setup は流さない(setup は入っていない部品を
    足したり、環境を一から作ったりする。更新でそれが起きないように)。"""
    return [uv, "pip", "install", "--python", str(updater.venv_python(root / ".venv", plat)), "-r", str(root / "requirements.txt")]


def load_setup(root: Path):
    """scripts/setup.py を読み込む(エンジンごとの install のコマンドは、そこが唯一の出どころ)。"""
    spec = importlib.util.spec_from_file_location("studio_setup_script", root / "scripts" / "setup.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["studio_setup_script"] = mod
    spec.loader.exec_module(mod)
    return mod


def install_engine(cfg, name: str, setup, call: Callable = subprocess.call) -> bool:
    """エンジン 1 つの install をやり直す(setup が環境を作るときと同じコマンド。済んでいる所は、エンジンのスクリプトが飛ばす)。"""
    d = cfg.component_dir(name)
    if name in ("h3image", "ace") and not setup.ensure_uv_on_path():
        say(f"  uv が見つかりません。{launcher('setup')} --no-models --only {name} を実行してください(uv を入れます)")
        return False
    have_venv = (d / ".venv" / ("Scripts/python.exe" if setup.is_win() else "bin/python")).exists()
    extra = setup.python312_env() if name == "h3" else {}
    for step in setup.component_steps(name, models=False, have_venv=have_venv):
        cwd = (d / step.cwd).resolve()
        argv = setup.resolve_argv(step.argv, cwd)
        say(f"\n>>> {step.label}\n    ({cwd} で {setup.format_command(step.argv)})")
        try:
            rc = call(argv, cwd=str(cwd), env={**os.environ, "PYTHONUNBUFFERED": "1", **step.env, **extra}, stdin=subprocess.DEVNULL)
        except OSError as e:
            say(f"  実行できませんでした: {e}")
            rc = 127
        if rc != 0:
            say(f"  失敗しました: {step.label}(終了コード {rc})。上の出力に原因が出ています")
            return False
    return True


def ensure_h3_skill(cfg, plat: str = None, run: Callable = subprocess.run) -> Optional[bool]:
    """動画のプロンプト強化に要る公式スキルの参照(MiniMax-H3 の skills_cache)が無ければ取る。古い setup はこれを取っていなかった
    (2026-12-17)。h3 が無い・そろっている → None。取れなくても更新の結果には数えない(次の強化のときにもう一度取る)。"""
    try:
        d = cfg.component_dir("h3")
    except Exception:  # noqa: BLE001  h3 が設定に無い
        return None
    if not d or not Path(d).is_dir() or h3skill.ready(d):
        return None
    say("\n== 動画のプロンプト強化に要る公式スキルの参照(MiniMax-H3 の skills_cache)を取ります ==")
    ok, msg = h3skill.fetch(d, run=run, plat=plat)
    say("  " + msg)
    return ok


def finish(root: Path, call: Callable = subprocess.call, plat: str = None) -> int:
    """控え(logs/update_pending.json)に残っている仕上げを行い、済んだものを控えから消す。全部済めば 0。"""
    state = updater.load_pending(root)
    if not updater.has_pending(state):
        return 0
    try:
        cfg = load_cfg(root)
    except Exception as e:  # noqa: BLE001  設定が読めない
        say(f"設定(studio.toml / studio.local.toml)を読めません: {e}")
        return 1
    ok = True
    if state["studio"]:
        say("\n== 管理役の環境(.venv)の更新 ==")
        py, uv = updater.venv_python(root / ".venv", plat), find_uv(plat)
        if not py.is_file():
            ok = False
            say(f"  管理役の環境がありません({py})。{launcher('setup', plat)} を実行してください(環境を作ります)")
        elif uv is None:
            ok = False
            say(f"  uv が見つかりません(管理役の環境を新しくするのに使います)。入れてから、もう一度 {launcher('update', plat)} を"
                f"実行してください(続きから進みます) → {uv_hint(plat)}")
        else:
            argv = studio_env_argv(root, uv, plat)
            say("  スタジオ本体の requirements.txt を、管理役の環境に入れます(足りないもの・版の合わないものだけ)。")
            say("  エンジンや道具の環境は作りません。モデルも取得しません。")
            say(f"  ({root} で {shown(argv, plat)})\n")
            try:
                # 入力はつながない(更新の途中で、何かを聞いて止まらないように)
                rc = call(argv, cwd=str(root), stdin=subprocess.DEVNULL)
            except OSError as e:
                say(f"  実行できませんでした: {e}")
                rc = 127
            if rc == 0:
                state["studio"] = None
                updater.save_pending(root, state)
            else:
                ok = False
                say(f"\n  管理役の環境を新しくできませんでした(終了コード {rc})。上の出力に原因が出ています"
                    f"(ネットワークを確かめて、もう一度 {launcher('update', plat)} を実行すると、続きから進みます)")
    if state["engines"]:
        say("\n== エンジンの install のやり直し(依存関係のファイルが変わったもの) ==")
        setup = None
        for name in list(state["engines"]):
            label = next((e.label for e in updater.ENGINES if e.name == name), name)
            say(f"\n[{label}] {cfg.component_dir(name)}")
            blocked = updater.reinstall_blocker(cfg, name, plat)
            if blocked:                                   # 控えた後に環境が無くなった、前の版の update が控えた など
                say(f"  install はやり直しません: {blocked}")
                del state["engines"][name]
                updater.save_pending(root, state)
                continue
            if setup is None:
                try:
                    setup = load_setup(root)
                except Exception as e:  # noqa: BLE001  setup.py を読めない
                    say(f"  scripts/setup.py を読み込めません: {e}")
                    return 1
            if install_engine(cfg, name, setup, call):
                del state["engines"][name]
                updater.save_pending(root, state)
            else:
                ok = False
    return 0 if ok else 1


# ---- 表示 ----

def where(o) -> str:
    """いまの版(スタジオ本体は版の番号も)。"""
    return "、".join(x for x in (f"v{o.new_version}" if o.new_version else "", updater.short(o.new), o.new_date) if x)


def span(o) -> str:
    """どの版からどの版へ。スタジオ本体は、版の番号が変わったらそれを先に出す。"""
    if o.old_version and o.new_version and o.old_version != o.new_version:
        return f"v{o.old_version} → v{o.new_version}({updater.short(o.old)} → {updater.short(o.new)})"
    text = f"{updater.short(o.old)}({o.old_date})→ {updater.short(o.new)}({o.new_date})"
    return text + (f"、版は v{o.new_version} のまま" if o.new_version else "")


def headline(o, check: bool = False) -> str:
    """結果の 1 行。"""
    if o.status == updater.UPDATED:
        return f"更新しました: {span(o)}、{o.commits} 件の変更"
    if o.status == updater.AVAILABLE:
        return f"更新があります: {span(o)}、{o.commits} 件の変更" + ("(ただし、このままでは取り込めません)" if o.reason else "")
    if o.status == updater.CURRENT:
        return f"更新はありません({where(o)})"
    if o.status == updater.AHEAD:
        return f"更新はありません(手元の方が {o.ahead} コミット進んでいます。{where(o)})"
    if o.status == updater.SKIPPED:
        return f"飛ばしました: {o.reason}"
    if o.status == updater.NOT_GIT:
        return f"更新できません: {o.reason}"
    if o.status == updater.MISSING:
        return f"飛ばしました: {o.reason}"
    if o.status == updater.UNREACHABLE:
        return f"確かめられませんでした: {o.reason}"
    return f"失敗しました: {o.reason}"


def clip(text: str, limit: int = SUBJECT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def branch_note(o) -> str:
    """既定の枝(origin の main)でないものを追いかけているときの知らせ。"""
    if not o.branch or not o.upstream:
        return ""
    if o.branch in ("main", "master") and o.upstream.startswith("origin/"):
        return ""
    return f"枝 {o.branch}(取得元 {o.upstream})を追いかけています。公開の最新版(main)とは別の枝です"


def print_summary(outcomes: list, before: dict, after: dict, check: bool, plat: str = None, not_done: dict = None) -> None:
    """何がどうなったかのまとめ。before / after は、仕上げの前後の控え(残っていれば、仕上げが終わっていない)。
    not_done は、控えから消えたが install をやり直さなかったエンジンと、その理由(仕上げが reinstall_blocker で飛ばしたもの)。"""
    not_done = not_done or {}
    say("\n== 更新の結果 ==" if not check else "\n== 確かめた結果(何も変えていません) ==")
    for o in outcomes:
        say(f"[{o.label}] {headline(o, check)}")
        if o.status in (updater.UPDATED, updater.AVAILABLE):
            for s in o.subjects[:SUMMARY_SUBJECTS]:
                say(f"    ・{clip(s)}")
            if o.commits > min(len(o.subjects), SUMMARY_SUBJECTS):
                say(f"    ・ほか {o.commits - min(len(o.subjects), SUMMARY_SUBJECTS)} 件")
        if o.status == updater.AVAILABLE and o.reason:
            say(f"    取り込めない理由: {o.reason}")
        for line in o.detail:
            say(f"    {line}")
        for line in o.advice:
            say(f"    対処: {line}")
        if (o.problem or (o.status == updater.AVAILABLE and o.reason)) and not any(str(o.path) in a for a in o.advice):
            say(f"    場所: {o.path}")              # 対処のコマンドに場所が入っていれば、重ねて出さない
        if o.status == updater.UPDATED and o.kept_changes:
            say(f"    手元の変更({o.kept_changes} 個のファイル)は、そのまま残しています")
        note = branch_note(o)
        if note:
            say(f"    {note}")
        if check:
            continue
        # 仕上げ(スタジオ本体: 管理役の環境 .venv の更新、エンジン: install のやり直し)がどうなったか
        if o.name == updater.STUDIO:
            owed, left = bool(before.get("studio")), bool(after.get("studio"))
            what = "管理役の環境(.venv)の更新"
        else:
            owed, left = o.name in before.get("engines", {}), o.name in after.get("engines", {})
            what = "install のやり直し"
        if left:
            say(f"    {what}: まだ終わっていません(もう一度 {launcher('update', plat)} を実行すると、続きから進みます)")
        elif owed and o.name in not_done:
            say(f"    {what}: 行いませんでした({not_done[o.name]})")
        elif owed:
            say(f"    {what}: 済みました" + ("" if o.changed else "(前回の更新の続き)"))
        elif o.changed and o.name != updater.STUDIO and not o.deps_changed:
            say(f"    {what}: 要りません(依存関係のファイルは変わっていません)")
    # 控えに残っているのに、今回の対象に入っていないもの(--only で絞ったとき)
    shown = {o.name for o in outcomes}
    for name in ([updater.STUDIO] if after.get("studio") else []) + list(after.get("engines", {})):
        if name not in shown and not check:
            label = updater.STUDIO_LABEL if name == updater.STUDIO else next((e.label for e in updater.ENGINES if e.name == name), name)
            say(f"[{label}] 前回の更新の仕上げが、まだ終わっていません(もう一度 {launcher('update', plat)} を実行すると、続きから進みます)")

    say()
    updated = [o.label for o in outcomes if o.changed]
    available = [o.label for o in outcomes if o.status == updater.AVAILABLE]
    problems = [o.label for o in outcomes if o.problem]
    if check:
        if available:
            say(f"更新があります: {'、'.join(available)}。取り込むには、スタジオを止めて {launcher('update', plat)} を実行してください")
        elif not problems:
            say("すべて最新です。更新はありません。")
        if updater.has_pending(after):
            say(f"前回の更新の仕上げが残っています。スタジオを止めて {launcher('update', plat)} を実行すると、続きから進みます")
    else:
        if updated:
            say(f"更新が入りました: {'、'.join(updated)}")
        elif not problems and not updater.has_pending(after):
            say("すべて最新です。更新はありませんでした。")
        if updater.has_pending(after):
            say(f"仕上げ(環境の更新)が終わっていないものがあります。上の出力を確かめて、もう一度 {launcher('update', plat)} を実行してください(続きから進みます)")
    if problems and all(o.status == updater.UNREACHABLE for o in outcomes):
        say("どの取得元にも届きませんでした。ネットワークにつながっているかを確かめて、もう一度実行してください。何も変えていません。")
    elif problems:
        say(f"確かめられなかった・取り込めなかったものがあります: {'、'.join(problems)}(上の「対処」を見てください。ほかは上のとおりです)")
    if not check and not updater.has_pending(after):
        say(f"スタジオの起動: {launcher('run', plat)}")
    if _log_path is not None:
        say(f"経過の記録: {_log_path}")


# ---- 本体 ----

def parse_args(argv: list = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="YUZU Creator Studio の更新: スタジオ本体と入っているエンジンを、早送りだけで新しくする(手元の変更は消さない)")
    p.add_argument("--check", action="store_true", help="更新があるかを確かめるだけ(取得元を見に行くだけで、何も変えない。スタジオが動いていてもよい)")
    p.add_argument("--only", default="", help="対象をカンマ区切りで(studio,h3,h3image,ace)。書かなければ、スタジオ本体と入っているエンジンの全部")
    p.add_argument("--no-pause", action="store_true", help="終わりにキーを待たない(待つのは update.bat。ここでは何もしない)")
    p.add_argument("--finish", action="store_true", help=argparse.SUPPRESS)      # 内部用: 取り込んだ後の仕上げだけを行う
    return p.parse_args(argv)


def spawn_finish(root: Path) -> int:
    """仕上げを新しいプロセスで走らせる(スタジオ本体を取り込んだ後は、ディスクのコードが新しい。このプロセスは古いコードのまま)。"""
    script = root / "scripts" / "update.py"
    if not script.is_file():
        say(f"\n仕上げの道具({script})が見つかりません。{launcher('setup')} --no-models を実行してください")
        return 1
    return subprocess.call([sys.executable, str(script), "--finish"], cwd=str(root))


def main(argv: list = None, root: Path = None, probe: Callable = None, spawn: Callable = None, which: Callable = shutil.which,
         plat: str = None) -> int:
    """probe / spawn / which はテストで差し替える(動いているかの確かめ・仕上げの起動・git の有無)。"""
    args = parse_args(argv)
    root = Path(root or REPO_ROOT)
    probe = probe or updater.http_probe
    if args.finish:
        try:
            return finish(root, plat=plat)
        except KeyboardInterrupt:
            say("\n中断しました。")
            return 130

    say("== YUZU Creator Studio の更新" + ("(確かめるだけ。何も変えません)" if args.check else "") + " ==")
    say(f"  スタジオのフォルダ: {root}")
    if which("git") is None:
        say(f"\ngit が見つかりません。更新には git が要ります → {git_hint(plat)}")
        say("何も変えていません。")
        return 1
    try:
        cfg = load_cfg(root)
    except Exception as e:  # noqa: BLE001  studio.local.toml の書き間違いなど
        say(f"\n設定(studio.toml / studio.local.toml)を読めません: {e}")
        say("書き間違いを直してから、もう一度実行してください。何も変えていません。")
        return 1
    tgts, bad = updater.select(updater.targets(cfg), args.only)
    if bad:
        say(f"\n--only に使えない名前があります: {', '.join(bad)}(使えるのは {', '.join([updater.STUDIO] + [e.name for e in updater.ENGINES])})")
        return 2
    if not tgts:                      # --only に、入っていないエンジンだけを書いた
        say(f"\n更新の対象がありません(--only {args.only}: 指定したものは、この PC に入っていません)。何も変えていません。")
        return 0

    running = set()
    if not args.check:
        say("  スタジオが止まっているかを確かめています …")       # Windows は、閉じたポートへの問い合わせが返るまで 2 秒ほどかかる
        url, state = updater.studio_state(cfg, probe)
        if state:
            say(f"\nスタジオが動いています({url})。" if state == "running" else
                f"\nスタジオのポートが使われていて、待っても応えがありません({url})。スタジオが動いたまま、固まっているのかもしれません。")
            say(f"止めてから(起動した黒い画面で Ctrl+C を押すか、その画面を閉じる)、もう一度 {launcher('update', plat)} を実行してください。")
            say("何も変えていません。")
            return EXIT_RUNNING
        running = updater.engines_running(tgts, probe)
        say("  取得元から早送りできる分だけを取り込みます。手元の変更は消しません。")

    outcomes = []
    state = updater.load_pending(root)
    try:
        for t in tgts:
            if t.name in running:
                say(f"\n[{t.label}] {t.path}")
                o = updater.running_outcome(t)
            else:
                say(f"\n[{t.label}] 取得元を確かめています … {t.path}")
                o = updater.update_repo(t, apply=not args.check)
            outcomes.append(o)
            say(f"  → {headline(o, args.check)}")
            # 依存関係のファイルが変わっても、使っていないエンジンや、環境がまだ無いエンジンの install はやり直さない(環境を作らない)
            blocked = (updater.reinstall_blocker(cfg, o.name, plat)
                       if o.changed and o.deps_changed and o.name != updater.STUDIO else "")
            if blocked:
                o.detail.append(f"依存関係のファイルが変わりましたが、install はやり直しません: {blocked}")
            elif updater.note_pulled(state, o):
                updater.save_pending(root, state)       # 仕上げが残っていることを、すぐ控える(この後で止まっても、次の実行が続きを行う)
        before = updater.load_pending(root)
        if not args.check and updater.has_pending(before):
            rc = (spawn or spawn_finish)(root)
            if rc == 130:
                raise KeyboardInterrupt
        after = updater.load_pending(root)
    except KeyboardInterrupt:
        say(f"\n中断しました。もう一度 {launcher('update', plat)} を実行すると、続きから進みます。")
        return 130
    # 仕上げが控えから消したのに、やり直さなかったエンジン(控えた後で環境が無くなった など)。「済みました」と出さないように
    not_done = {n: why for n in before.get("engines", {}) if n not in after.get("engines", {})
                for why in [updater.reinstall_blocker(cfg, n, plat)] if why}
    print_summary(outcomes, before, after, args.check, plat, not_done)
    if args.check:
        return 1 if any(o.problem for o in outcomes) else 0
    ensure_h3_skill(cfg, plat)
    return 1 if any(o.problem for o in outcomes) or updater.has_pending(after) else 0


def run_logged(argv: list = None, root: Path = REPO_ROOT) -> int:
    """main を記録つきで走らせる(始まり・終わりの時刻と終了コード、落ちたときはトレースバックも残す)。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    open_log(root)
    shown = sys.argv[1:] if argv is None else argv
    if _log_file is not None:
        _log_file.write(f"\n===== update {time.strftime('%Y-%m-%d %H:%M:%S')}  args: {' '.join(shown)}  ({sys.platform}, Python {sys.version.split()[0]}) =====\n")
    rc = 1
    try:
        rc = main(argv, root)
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
        raise
    except BaseException:
        if _log_file is not None:
            _log_file.write(traceback.format_exc().rstrip() + "\n")
        raise
    finally:
        if _log_file is not None:
            _log_file.write(f"===== 終わり {time.strftime('%H:%M:%S')}  終了コード {rc} =====\n")
        close_log()
    return rc


if __name__ == "__main__":
    sys.exit(run_logged())
