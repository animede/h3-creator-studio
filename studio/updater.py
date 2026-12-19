# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""スタジオ本体とエンジンの更新の部品(update.bat / update.sh → scripts/update.py が使う)。

各エンジンは components/ の中の普通の git のクローンなので、スタジオのフォルダで git pull してもエンジンは新しくならない
(2026-12-16: ノートでスタジオだけ pull して "Already up to date" と出て、動画のエンジンが古いままだと気づけなかった)。
ここは、スタジオ本体と入っているエンジンを 1 つずつ「早送りだけ」で更新する:

  - 取得元を取りに行き(git fetch)、いまの枝が取得元より遅れているだけなら進める(git merge --ff-only。git pull --ff-only と同じ結果)。
  - 手元の変更は消さない。stash も reset もしない。更新で変わるファイルと重なるときは、そのフォルダを飛ばして理由と対処を返す。
  - 取得元に届かない(ネットワークが無い)・git のクローンでない・特定の版に固定している、なども飛ばすだけで、何も変えない。

このファイルは標準ライブラリと studio.config・studio.edition(どちらも標準ライブラリだけの小さな部品)だけで動かし、どれも最初に読む
(ほかの studio の部品は読まない)。更新の道具が、ほかの部品の不具合や、スタジオ本体を取り込んだ直後の「メモリの中は古いコード、
ディスクは新しいコード」という混ざりに巻き込まれないように(取り込んだ後の仕上げは scripts/update.py が新しいプロセスで行う)。画面に「更新があります」と出すときも、ここの update_repo(apply=False)を使える。
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import edition
from .config import Settings


@dataclass(frozen=True)
class Engine:
    name: str
    label: str
    port: int          # 既定のポート(studio.toml と同じ。[components.<名前>] port があればそちら)
    health: str        # 動いているかを確かめる URL のパス(studio/components.py の health_path と同じ)
    env: str           # エンジン自身の install が作って保つ環境のフォルダ(scripts/setup.py の component_steps と同じ)
    kind: str = ""     # 版で部品を選ぶ種類(studio/edition.py の image / music)。空 = どちらの版でも使う


# 更新の対象にするエンジン: git で取り込む、作者のリポジトリの 3 つ(scripts/setup.py の COMPS で url のあるもの。tests/test_update.py が一致を確かめる)。
# AivisSpeech は配布版。ライト版の画像・音楽(sdcpp / acecpp。Windows はビルド済みの配布、Linux は取り込んでその場でビルドする)と
# 拡大の道具は、setup が入れた版のまま使う(取り込み直すとビルドのやり直しが要る)。どれも、ここでは更新しない。
ENGINES = (Engine("h3", "MiniMax-H3(動画・静止画)", 8611, "/api/status", "venv"),
           Engine("h3image", "MiniMax-H3-Image(画像)", 8633, "/api/health", ".venv", "image"),
           Engine("ace", "ACE-Step(音楽)", 8001, "/health", ".venv", "music"))
STUDIO = "studio"
STUDIO_LABEL = "スタジオ本体"

# 結果の種類(Outcome.status)
UPDATED = "updated"          # 早送りで新しくした
CURRENT = "current"          # 取得元と同じ(更新は無い)
AHEAD = "ahead"              # 手元の方が進んでいる(取得元に新しいものは無い)
AVAILABLE = "available"      # 更新がある(apply=False のとき。取り込める状態)
SKIPPED = "skipped"          # 取り込めないので飛ばした(何も変えていない)
UNREACHABLE = "unreachable"  # 取得元に届かなかった(ネットワークが無いなど。何も変えていない)
FAILED = "failed"            # 確かめられなかった・取り込みに失敗した
NOT_GIT = "not-git"          # git のクローンではない(zip で入れたスタジオなど)
MISSING = "missing"          # フォルダが無い

GIT_TIMEOUT_S = 120          # ふつうの git の操作(読むだけのもの)
FETCH_TIMEOUT_S = 600        # 取得(回線が細くても待つ。止まったままなら下の lowSpeed で先に切れる)
MERGE_TIMEOUT_S = 3600       # 取り込み(ファイルを書き換えている途中の git を止めると、半端な状態が残る。遅いディスクでも待つ)
SUBJECTS_MAX = 30            # 件名を控える数
# 取得が 30 秒のあいだ 1KB/s に満たなければ、つながっていないとみなして切る(https の取得元だけに効く)
FETCH_CONFIG = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30")

# これが変わったら、エンジンの install をやり直す(Python の依存関係と、install の手順そのもの)。名前だけで見て、フォルダの深さは問わない
# (やり直しは済んでいる所を飛ばすので、余分に 1 回流れても害は無い。足りないと、新しいコードが古い環境で動かなくなる)
DEP_PATTERNS = ("requirements*.txt", "constraints*.txt", "pyproject.toml", "uv.lock", "setup.py", "setup.cfg",
                "setup.sh", "setup.bat", "install*.sh", "install*.bat", "install*.ps1")


def is_dep_file(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(name, pat) for pat in DEP_PATTERNS)


def short(sha: str) -> str:
    return (sha or "")[:7]


# ---- 対象 ----

@dataclass
class Target:
    name: str                    # studio / h3 / h3image / ace
    label: str
    path: Path
    port: Optional[int] = None   # エンジンのポート(動いているかの確かめ。スタジオ本体は別に確かめるので None)
    health: str = ""
    custom_dir: bool = False     # studio.local.toml の dir で指した場所(components/ の外)


def targets(cfg: Settings) -> list:
    """更新の対象: スタジオ本体と、使う設定になっていて入っているエンジン。入れていないエンジン(フォルダが無い)は数えない。
    dir で場所を指しているエンジンは、フォルダが無くても対象に入れる(更新のとき「フォルダがありません」と知らせる)。"""
    out = [Target(STUDIO, STUDIO_LABEL, Path(cfg.root))]
    enabled = cfg.component_names()
    for e in ENGINES:
        if e.name not in enabled:
            continue
        custom = bool(cfg.components.get(e.name, {}).get("dir"))
        d = cfg.component_dir(e.name)
        if custom or d.is_dir():
            out.append(Target(e.name, e.label, d, cfg.component_port(e.name, e.port), e.health, custom))
    return out


def select(all_targets: list, only: str) -> tuple:
    """--only の値(カンマ区切り)で絞る → (対象, 使えない名前)。空なら全部。"""
    want = [x.strip().lower() for x in (only or "").split(",") if x.strip()]
    if not want:
        return list(all_targets), []
    known = [STUDIO] + [e.name for e in ENGINES]
    bad = [x for x in want if x not in known]
    return [t for t in all_targets if t.name in want], bad


# ---- 動いているかの確かめ ----

SILENT = 0                   # http_probe の状態: ポートは開いているのに、待っても HTTP の応えが無い
ANSWER_TIMEOUT_S = 10.0      # ポートが開いているときに、応えを待つ長さ


def http_probe(url: str, timeout: float = 2.0, patient: float = ANSWER_TIMEOUT_S) -> tuple:
    """(HTTP の状態コード or None, JSON の中身 or None)。プロキシは通さない(127.0.0.1 への問い合わせが外へ出ないように)。
    先にポートへつなぐ(timeout 秒)。つながらなければ、何も動いていない → (None, None)。
    つながったら、応えを patient 秒まで待つ(作っている最中のスタジオやエンジンは、応えが遅いことがある。短く切って「動いていない」と
    見誤ると、動いたまま取り込んでしまう)。それでも応えが無ければ (SILENT, None)。HTTP を話さない別のアプリは (None, None)。"""
    parts = urllib.parse.urlsplit(url)
    try:
        socket.create_connection((parts.hostname or "127.0.0.1", parts.port or 80), timeout=timeout).close()
    except (OSError, ValueError):
        return None, None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=patient) as r:
            status, body = r.status, r.read(1 << 20)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # noqa: BLE001  応えが無い・HTTP でない
        late = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
        return (SILENT if late else None), None
    try:
        return status, json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return status, None


def studio_url(cfg: Settings) -> str:
    """管理役の URL(studio.main.studio_url と同じ: すべてのアドレスで待ち受ける設定のときは 127.0.0.1)。"""
    host = "127.0.0.1" if cfg.host in ("", "0.0.0.0", "::") else cfg.host
    return f"http://{f'[{host}]' if ':' in host else host}:{cfg.port}/"


def studio_state(cfg: Settings, probe: Callable = http_probe) -> tuple:
    """(管理役の URL, 状態)。状態は "running" = スタジオが応えた / "silent" = ポートは開いているが、待っても応えが無い
    (固まったスタジオかもしれないので、動いているものとして扱う)/ "" = 動いていない。同じポートで応える別のアプリは数えない
    (/api/status がエンジンの一覧を返すものだけ。studio.main.running_studio と同じ見方)。"""
    url = studio_url(cfg)
    status, data = probe(url + "api/status")
    if status == 200 and isinstance(data, dict) and isinstance(data.get("components"), dict):
        return url, "running"
    return url, ("silent" if status == SILENT else "")


def studio_running(cfg: Settings, probe: Callable = http_probe) -> Optional[str]:
    """スタジオ(管理役)が動いていれば(応えが無いだけのときも)、その URL。動いていなければ None。"""
    url, state = studio_state(cfg, probe)
    return url if state else None


def engines_running(tgts: list, probe: Callable = http_probe) -> set:
    """動いているエンジンの名前(スタジオを止めても、自分で起動したエンジンは動いたままのことがある)。
    動いたまま取り込むと、Windows では install が使用中のファイルを書き換えられず、Linux でも起動し直すまで古いコードのまま動く。"""
    todo = [t for t in tgts if t.port]
    if not todo:
        return set()
    with ThreadPoolExecutor(max_workers=len(todo)) as pool:      # Windows は閉じたポートへの接続が返るまで 2 秒ほどかかるので、まとめて確かめる
        answers = list(pool.map(lambda t: probe(f"http://127.0.0.1:{t.port}{t.health}")[0], todo))
    return {t.name for t, status in zip(todo, answers) if status in (200, SILENT)}      # 応えが無いだけのもの(作っている最中など)も数える


# ---- git ----

@dataclass
class GitResult:
    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.rc == 0

    @property
    def text(self) -> str:
        return self.out.strip()

    def lines(self, limit: int = 6) -> list:
        """失敗の説明に出す行(エラー出力、無ければ標準出力の、空でない行を limit まで)。"""
        rows = [ln.rstrip() for ln in (self.err.strip() or self.out.strip()).splitlines() if ln.strip()]
        return rows[:limit] + ([f"…(ほか {len(rows) - limit} 行)"] if len(rows) > limit else [])


def run_git(repo: Path, args: list, timeout: float = GIT_TIMEOUT_S, run: Callable = subprocess.run) -> GitResult:
    """repo で git を 1 回走らせる。入力はつながず、端末での問い合わせ(https の名前とパスワード)もさせない(見えない所で待ち続けないように)。"""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return GitResult(127, "", "git が見つかりません")
    except subprocess.TimeoutExpired:
        return GitResult(124, "", f"{timeout:.0f} 秒たっても終わらないので、止めました")
    except OSError as e:
        return GitResult(126, "", str(e))
    return GitResult(r.returncode, r.stdout or "", r.stderr or "")


def git_cmd(path: Path, *args: str) -> str:
    """利用者に打ってもらう git のコマンド(1 行)。-C で場所を付けるので、どのフォルダで打っても同じに働き、そのまま貼り付けられる。"""
    def q(a: str) -> str:
        return f'"{a}"' if not a or re.search(r"[\s()&|;<>^!'`*?]", a) else a
    return " ".join(["git", "-C", f'"{path}"', *(q(a) for a in args)])


def _names(res: GitResult) -> list:
    """-z で出した名前の並び(日本語や空白を含む名前も、そのまま)。"""
    return [n for n in res.out.split("\0") if n] if res.ok else []


def _in_the_way(root: Path, added: list, incoming: set) -> list:
    """更新で新しく入るファイル(added)の場所をふさいでいる、手元のファイル。git は管理外のファイルを上書きせずに断るが、.gitignore で
    無視しているファイルは、既定では黙って上書きする(git pull も同じ)。それも手元のものなので、先に見つけて取り込みをやめる。
      - 同じ名前のファイルが手元にある
      - 途中のフォルダと同じ名前のファイルが手元にある(更新がそのファイルを消すとき = incoming にあるときは、git が置き換えるので数えない)
    同じ名前のフォルダが手元にあるときは、ここでは見ない(中に手元のファイルが残るかどうかは git が見て、残るなら断る)。"""
    out = []
    for f in added:
        if os.path.lexists(root / f):
            if (root / f).is_symlink() or not (root / f).is_dir():
                out.append(f)
            continue
        parts = f.split("/")
        for i in range(1, len(parts)):
            name = "/".join(parts[:i])
            if not os.path.lexists(root / name):
                break                                  # ここから先は、手元に無い
            if (root / name).is_symlink() or not (root / name).is_dir():
                if name not in incoming and name not in out:
                    out.append(name)
                break
    return out


def _absent(root: Path, added: list) -> set:
    """更新で新しく入るファイル(added)と、その途中のフォルダのうち、いま手元に無い名前(= 取り込みが作ることになるもの)。"""
    out = set()
    for f in added:
        parts = f.split("/")
        for i in range(len(parts), 0, -1):
            name = "/".join(parts[:i])
            if name in out or os.path.lexists(root / name):
                break                              # ここから上は、もう見たか、手元にある
            out.add(name)
    return out


def _undo_partial(root: Path, git: Callable, local: list, added: list, absent: set) -> Optional[bool]:
    """早送りが失敗して HEAD が進んでいないときに、git が途中まで書き換えた分を元に戻す。
    git は、書き換えられないファイルがあっても(Windows でほかのアプリが開いている・書き込み禁止 など)、ほかのファイルは新しい版に
    書き換えてから失敗を返す。そのままだと古い版と新しい版が混ざり、次の update には「手元で変えたファイル」に見えてしまう。
    戻すのは、取り込みの前には手元の変更が無かったファイル(= git が書き換えた・消したもの)と、取り込みが新しく作ったファイル・フォルダだけ
    (local = 前からあった手元の変更、added = 更新で新しく入るファイル、absent = 取り込みの前には手元に無かった名前。_absent)。
    → None: 何も書き換わっていなかった / True: 元に戻した(更新の前と同じ)/ False: 戻しきれなかった・確かめられなかった"""
    mine = set(local)

    def left() -> Optional[tuple]:
        res = git("diff", "--name-only", "--no-renames", "-z", "HEAD")
        if not res.ok:
            return None
        return ([f for f in _names(res) if f not in mine],
                [f for f in added if f in absent and os.path.lexists(root / f)])

    state = left()
    if state is None:
        return False
    touched, made = state
    if not touched and not made:
        return None
    for f in made:                         # 先に、新しく作られたファイルを消す(ファイルとフォルダが入れ替わる更新でも、下の書き戻しが通るように)
        try:
            if (root / f).is_symlink() or not (root / f).is_dir():
                (root / f).unlink()
        except OSError:
            pass
    for d in sorted(absent.difference(added), key=lambda name: -name.count("/")):      # そのために作られたフォルダも、空なら深い方から消す
        try:
            (root / d).rmdir()
        except OSError:
            pass
    for i in range(0, len(touched), 40):   # コマンドの長さには限りがあるので、分けて書き戻す
        git("checkout", "HEAD", "--", *touched[i:i + 40])
    state = left()
    return state is not None and not state[0] and not state[1]


def default_branch(repo: Path, remote: str = "origin", run: Callable = subprocess.run) -> str:
    """取得元の既定の枝の名前(分からなければ main)。案内の文に使うだけ。"""
    head = run_git(repo, ["symbolic-ref", "-q", "--short", f"refs/remotes/{remote}/HEAD"], run=run)
    if head.ok and "/" in head.text:
        return head.text.split("/", 1)[1]
    for name in ("main", "master"):
        if run_git(repo, ["rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{name}"], run=run).ok:
            return name
    return "main"


def commit_date(repo: Path, sha: str, run: Callable = subprocess.run) -> str:
    res = run_git(repo, ["log", "-1", "--date=short", "--format=%cd", sha], run=run)
    return res.text if res.ok else ""


def studio_version(repo: Path, sha: str, run: Callable = subprocess.run) -> str:
    """そのコミットのスタジオの版(studio/__init__.py の __version__)。読めなければ空。"""
    res = run_git(repo, ["show", f"{sha}:studio/__init__.py"], run=run)
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', res.out, re.M) if res.ok else None
    return m.group(1) if m else ""


# ---- 1 つのフォルダの更新 ----

@dataclass
class Outcome:
    name: str
    label: str
    path: Path
    status: str
    reason: str = ""                               # 飛ばした・失敗した理由(1 行)
    detail: list = field(default_factory=list)     # 重なるファイルや git の出力(行)
    advice: list = field(default_factory=list)     # 対処(行)
    branch: str = ""
    upstream: str = ""                             # 追いかけている枝(origin/main など)
    old: str = ""                                  # 更新の前のコミット(40 桁)
    new: str = ""                                  # 更新の後(apply=False なら取得元)のコミット
    old_date: str = ""
    new_date: str = ""
    old_version: str = ""                          # スタジオ本体だけ(__version__)
    new_version: str = ""
    commits: int = 0                               # 取り込んだ(取り込める)コミットの数
    subjects: list = field(default_factory=list)   # その件名(新しい順、SUBJECTS_MAX まで)
    files: list = field(default_factory=list)      # 変わった(変わる)ファイル
    deps_changed: bool = False                     # 依存関係のファイルが変わった(install のやり直しが要る)
    ahead: int = 0                                 # 手元にだけあるコミットの数
    kept_changes: int = 0                          # 残した手元の変更(管理下のファイル)の数

    @property
    def changed(self) -> bool:
        return self.status == UPDATED

    @property
    def problem(self) -> bool:
        """利用者が何かする必要があるか(飛ばした・失敗した)。"""
        return self.status in (SKIPPED, UNREACHABLE, FAILED, NOT_GIT, MISSING)


def running_outcome(t: Target) -> Outcome:
    return Outcome(t.name, t.label, t.path, SKIPPED, reason=f"このエンジンが動いています(ポート {t.port})",
                   advice=["エンジンを止めてから、もう一度 update を実行してください(動いたまま取り込むと、環境の更新が失敗したり、古いコードのまま動き続けたりします)"])


def update_repo(t: Target, apply: bool = True, run: Callable = subprocess.run, fetch_timeout: float = FETCH_TIMEOUT_S) -> Outcome:
    """t のフォルダを早送りだけで更新する(apply=False なら、取得元を取りに行って比べるだけで、作業ツリーは変えない)。
    取り込めないときは何も変えずに、理由(reason)と対処(advice)を入れて返す。例外は出さない。"""
    o = Outcome(t.name, t.label, t.path, FAILED)
    is_studio = t.name == STUDIO

    def git(*args, timeout=GIT_TIMEOUT_S) -> GitResult:
        return run_git(t.path, list(args), timeout=timeout, run=run)

    if not t.path.is_dir():
        o.status = MISSING
        o.reason = f"フォルダがありません: {t.path}" + (f"(studio.local.toml の [components.{t.name}] dir)" if t.custom_dir else "")
        o.advice = ["studio.local.toml の dir を直すか、その行を消して setup を実行してください"] if t.custom_dir else []
        return o
    if not (t.path / ".git").exists():
        o.status = NOT_GIT
        o.reason = "git のクローンではありません(.git がありません)"
        o.advice = (["zip で入れたスタジオは、ここからは更新できません。新しい版の zip を展開し直すか、README の「インストール」の git clone で入れ直してください"]
                    if is_studio else ["このエンジンは git で取り込んだものではないので、ここからは更新できません(README の「更新(スタジオとエンジン)」の「手で更新する」を見てください)"])
        return o

    head = git("rev-parse", "--verify", "-q", "HEAD^{commit}")
    if not head.ok or not head.text:
        o.reason = "git がこのフォルダを読めません"
        o.detail = head.lines()
        o.advice = [f"状態を確かめる: {git_cmd(t.path, 'status')}"]
        return o
    o.old = o.new = head.text
    o.old_date = o.new_date = commit_date(t.path, o.old, run)
    if is_studio:
        o.old_version = o.new_version = studio_version(t.path, o.old, run)

    branch = git("symbolic-ref", "-q", "--short", "HEAD")
    if not branch.ok or not branch.text:
        main = default_branch(t.path, run=run)
        o.status = SKIPPED
        o.reason = f"特定の版({short(o.old)})に固定されています(枝に乗っていない状態です)"
        o.advice = [f"最新に戻すなら、次を実行してから、もう一度 update を実行してください: {git_cmd(t.path, 'checkout', main)}"]
        return o
    o.branch = branch.text

    # 取得元は枝の設定から読む(branch.<枝>.remote と .merge)。@{upstream} は、まだ一度も取りに行っていない枝では引けないので、取得の後で引く
    remote = git("config", "--get", f"branch.{o.branch}.remote").text
    merge_ref = git("config", "--get", f"branch.{o.branch}.merge").text
    if not remote or remote == "." or not merge_ref:
        main = default_branch(t.path, run=run)
        o.status = SKIPPED
        o.reason = f"いまの枝({o.branch})に、更新の取得元(追いかける枝)が決まっていません"
        o.advice = [f"公開の最新版を使うなら、次を実行してから、もう一度 update を実行してください: {git_cmd(t.path, 'checkout', main)}",
                    f"この枝のまま取得元を決めるなら: {git_cmd(t.path, 'branch', f'--set-upstream-to=origin/{main}')}"]
        return o
    o.upstream = f"{remote}/{merge_ref.split('refs/heads/', 1)[-1]}"

    fetched = git(*FETCH_CONFIG, "fetch", "--no-progress", remote, timeout=fetch_timeout)
    if not fetched.ok:
        o.status = UNREACHABLE
        o.reason = f"取得元({remote})に届きませんでした(ネットワークにつながっていないか、取得元が応えません)"
        o.detail = fetched.lines()
        o.advice = ["ネットワークを確かめて、もう一度 update を実行してください(このフォルダは何も変えていません)"]
        return o

    upstream = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    tip = git("rev-parse", "--verify", "-q", "@{upstream}^{commit}")
    if not upstream.ok or not tip.ok or not tip.text:
        o.reason = f"取得元の枝({o.upstream})が見つかりません(取得元で消されたか、名前が変わったのかもしれません)"
        o.detail = (tip if upstream.ok else upstream).lines()
        o.advice = ["公開の最新版を使うなら、次を実行してから、もう一度 update を実行してください: "
                    + git_cmd(t.path, "checkout", default_branch(t.path, remote, run))]
        return o
    o.upstream = upstream.text or o.upstream
    counts = git("rev-list", "--left-right", "--count", f"HEAD...{tip.text}")
    try:
        ahead, behind = (int(x) for x in counts.text.split())
    except ValueError:
        o.reason = f"取得元の枝({o.upstream})と比べられません"
        o.detail = counts.lines()
        return o
    o.ahead = ahead
    if behind == 0:
        o.status = AHEAD if ahead else CURRENT
        return o

    o.new = tip.text
    o.new_date = commit_date(t.path, o.new, run)
    if is_studio:
        o.new_version = studio_version(t.path, o.new, run)
    o.commits = behind
    o.subjects = [s for s in git("log", "--format=%s", "-n", str(SUBJECTS_MAX), f"HEAD..{o.new}").out.splitlines() if s.strip()]
    if ahead:
        o.status, o.new, o.new_date, o.new_version = SKIPPED, o.old, o.old_date, o.old_version
        o.reason = (f"手元に、取得元に無いコミットが {ahead} 個あり、取得元にも新しいコミットが {behind} 個あるので、早送りできません"
                    "(手元と取得元が分かれています)")
        o.advice = [f"手元のコミットを見る: {git_cmd(t.path, 'log', '--oneline', f'{o.upstream}..HEAD')}",
                    f"手元のコミットを残して取り込むなら: {git_cmd(t.path, 'pull', '--rebase')}",
                    f"手元のコミットが要らなければ(手元のコミットと、コミットしていない変更が消えます): {git_cmd(t.path, 'reset', '--hard', o.upstream)}"]
        return o

    # 変わるファイル / 手元で変えた、管理下のファイル(ステージ済みも)/ 更新で新しく入るファイル
    diffs = [git("diff", "--name-only", "--no-renames", "-z", *args) for args in (("HEAD", o.new), ("HEAD",), ("--diff-filter=A", "HEAD", o.new))]
    unread = next((d for d in diffs if not d.ok), None)
    if unread is not None:
        # 読めないまま進めない: 手元の変更を知らずに取り込むと、失敗したときに元へ戻す所(_undo_partial)が、手元の変更まで戻してしまう。
        # 変わるファイルを知らなければ、install のやり直しが要るかも分からない
        o.new, o.new_date, o.new_version = o.old, o.old_date, o.old_version
        o.reason = "手元の変更や、更新で変わるファイルを確かめられないので、取り込みませんでした"
        o.detail = unread.lines()
        o.advice = [f"状態を確かめる: {git_cmd(t.path, 'status')}"]
        return o
    o.files, local, added = (_names(d) for d in diffs)
    o.deps_changed = any(is_dep_file(f) for f in o.files)
    incoming = set(o.files)
    blocked = [f for f in local if f in incoming]
    # 改行(CR)だけの差: Windows では、取り出し方や git の改行の設定によって、中身が同じで改行だけ CRLF になったファイルが
    # 「手元で変えた」に見える(2026-12-19、minimax-h3 の scripts/install.bat がこれでエンジンの更新を止めた)。手元の変更では
    # ないので重なりとは数えず、取り込む前に HEAD の内容へ戻す(失うものは改行の違いだけ。戻さないと git の早送りが断る)
    eol_only = [f for f in blocked if git("diff", "--quiet", "--ignore-cr-at-eol", "HEAD", "--", f).ok]
    if eol_only:
        if apply and not git("checkout", "HEAD", "--", *eol_only).ok:
            eol_only = []                          # 戻せなければ、今までどおり重なりとして断る
        blocked = [f for f in blocked if f not in eol_only]
        local = [f for f in local if f not in eol_only]
    collide = _in_the_way(t.path, [f for f in added if f not in local], incoming)     # 更新で新しく入るファイルの場所にある、管理外のファイル
    o.kept_changes = len(local)
    if blocked or collide:
        # 取り込むと git が断る(または手元のファイルを上書きする)場合。確かめるだけ(apply=False)のときは「更新がある」ことと、取り込めない理由の両方を返す
        if blocked:
            o.reason = "手元で変えたファイルが、更新で変わるファイルと重なるので、取り込めません(手元の変更は消していません)"
            o.detail = [f"手元で変えたファイル: {f}" for f in blocked[:10]] + ([f"…(ほか {len(blocked) - 10} 個)"] if len(blocked) > 10 else [])
            files = blocked if len(blocked) <= 5 else ["<ファイル>"]
            o.advice = [f"変えた所を見る: {git_cmd(t.path, 'diff')}",
                        f"変更が要らなければ(そのファイルの手元の変更が消えます): {git_cmd(t.path, 'checkout', '--', *files)}".replace('"<ファイル>"', "<ファイル>"),
                        f"変更を残すなら: {git_cmd(t.path, 'stash')} → もう一度 update → {git_cmd(t.path, 'stash', 'pop')}"]
        else:
            o.reason = "更新で新しく入るファイルと同じ名前のファイルが、手元にあるので、取り込めません(手元のファイルは消していません)"
            o.detail = [f"手元のファイル: {f}" for f in collide[:10]] + ([f"…(ほか {len(collide) - 10} 個)"] if len(collide) > 10 else [])
            o.advice = ["そのファイルを別の場所へ移すか名前を変えてから、もう一度 update を実行してください"]
        if apply:
            o.status, o.new, o.new_date, o.new_version = SKIPPED, o.old, o.old_date, o.old_version
        else:
            o.status = AVAILABLE
        return o
    if not apply:
        o.status = AVAILABLE
        return o

    absent = _absent(t.path, added)                # 取り込みが作ることになる名前。途中で止まったときに、消してよいものを見分ける
    # --no-overwrite-ignore: 無視しているファイルも上書きさせない(上の確かめをすり抜けた分は、git が断る。既定では黙って上書きする)
    merged = git("merge", "--ff-only", "--no-overwrite-ignore", o.new, timeout=MERGE_TIMEOUT_S)
    now = git("rev-parse", "--verify", "-q", "HEAD^{commit}").text
    if not merged.ok or now != o.new:
        o.detail = merged.lines(8)
        o.new, o.new_date, o.new_version = o.old, o.old_date, o.old_version
        status = f"状態を確かめる: {git_cmd(t.path, 'status')}"
        if now != o.old:                           # まず起きない(git は失敗を返したのに、HEAD が動いた・読めない)。進んでいたら進んだ所を正直に返す
            o.reason = "早送りの取り込みに失敗しました"
            o.advice = [status + "(途中まで取り込まれているかもしれません)"]
            if now:
                o.new, o.new_date = now, commit_date(t.path, now, run)
            return o
        undone = _undo_partial(t.path, git, local, added, absent)
        if undone is None:
            o.reason = "早送りの取り込みに失敗しました(git が断りました)"
            o.advice = [status]
        elif undone:
            o.reason = "書き換えられないファイルがあり、取り込めませんでした(途中まで書き換えた分は元に戻したので、このフォルダは更新の前のままです)"
            o.advice = ["そのファイルを開いているアプリ(エディタなど)を閉じてから、もう一度 update を実行してください"
                        "(フォルダやファイルが書き込み禁止になっていないか、ディスクに空きがあるかも確かめてください)"]
        else:
            o.reason = "早送りの取り込みが途中で止まりました(古い版と新しい版のファイルが混ざっているかもしれません)"
            o.advice = [status]
        return o
    o.status = UPDATED
    return o


# ---- 取り込んだ後の仕上げの控え(logs/update_pending.json) ----
# 取り込み(早送り)は一瞬で終わるが、その後の仕上げ(スタジオ本体: 管理役の環境 .venv の更新、エンジン: install のやり直し)は時間がかかり、
# 回線が切れたり画面を閉じたりで止まることがある。止まると、次の update では「更新はありません」になり、仕上げが抜けたままになる。
# そこで、取り込んだら「仕上げが残っている」と書いておき、済んだら消す。残っていれば、次の update が続きから行う。

PENDING_FILE = "logs/update_pending.json"


def pending_path(root: Path) -> Path:
    return Path(root) / PENDING_FILE


def load_pending(root: Path) -> dict:
    """{"studio": {"from": コミット, "to": コミット} か None, "engines": {名前: {"from":, "to":}}}。無い・読めないなら空。"""
    state = {"studio": None, "engines": {}}
    try:
        data = json.loads(pending_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if isinstance(data, dict):
        if isinstance(data.get("studio"), dict):
            state["studio"] = data["studio"]
        if isinstance(data.get("engines"), dict):
            known = {e.name for e in ENGINES}
            state["engines"] = {k: v for k, v in data["engines"].items() if k in known and isinstance(v, dict)}
    return state


def has_pending(state: dict) -> bool:
    return bool(state.get("studio") or state.get("engines"))


def save_pending(root: Path, state: dict) -> None:
    """控えを書く(空になったらファイルを消す)。書きかけのファイルを残さないよう、別の名前に書いてから置き換える。"""
    path = pending_path(root)
    if not has_pending(state):
        try:
            path.unlink()
        except OSError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps({"v": 1, "studio": state.get("studio"), "engines": state.get("engines") or {}},
                              ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def note_pulled(state: dict, o: Outcome) -> bool:
    """取り込んだ結果から、残っている仕上げを控えに足す。足したら True。スタジオ本体は取り込んだら常に(管理役の環境 .venv の更新)、
    エンジンは依存関係のファイルが変わったときだけ(install のやり直し。やり直してよいかは、呼ぶ側が reinstall_blocker で先に確かめる)。
    前の控えが残っていれば、その「どこから」を引き継ぐ。"""
    if not o.changed:
        return False
    if o.name == STUDIO:
        prev = state.get("studio") or {}
        state["studio"] = {"from": prev.get("from") or o.old, "to": o.new, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        return True
    if o.deps_changed:
        prev = (state.get("engines") or {}).get(o.name) or {}
        state.setdefault("engines", {})[o.name] = {"from": prev.get("from") or o.old, "to": o.new, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        return True
    return False


# ---- 取り込んだ後の環境の更新: 何をやり直してよいか ----
# 更新は、いまある環境を新しくするだけで、環境を新しく作ったり、部品を足したりはしない(それは setup の仕事)。
# 2026-12-16 の実機(ライト版の Windows ノート)では、更新の仕上げに setup --no-models --only <フォルダのあるエンジン> を流したため、
# ライト版では使わない画像・音楽のエンジン(フル版から切り替えたときに残ったフォルダ)の環境を一から作り、torch と llama.cpp を取得した
# (--only を付けると setup はライト版の判定もしない)。そこで、スタジオ本体は管理役の環境(.venv)だけを、エンジンは下の 3 つが揃うときだけ
# install をやり直す。

def _is_win(plat: str = None) -> bool:
    return (plat or sys.platform) == "win32"


def venv_python(venv: Path, plat: str = None) -> Path:
    return venv / ("Scripts/python.exe" if _is_win(plat) else "bin/python")


def _engine(name: str) -> Optional[Engine]:
    return next((e for e in ENGINES if e.name == name), None)


def engine_env(cfg: Settings, name: str, plat: str = None) -> Optional[Path]:
    """エンジン自身の install が保つ環境の python(h3 は venv、h3image と ace は .venv)。無ければ None。
    h3 を .venv で動かしている PC もある(管理役は venv、.venv の順に探す)。そこで install を流すと、venv を一から作り始める。"""
    e = _engine(name)
    if e is None:
        return None
    py = venv_python(cfg.component_dir(name) / e.env, plat)
    return py if py.is_file() else None


def engine_in_use(cfg: Settings, name: str) -> bool:
    """いまの版で使うエンジンか。ライト版の画像・音楽は sdcpp / acecpp なので、h3image と ace は使わない([edition] image / music で
    選び直していれば、そちら)。フル版から切り替えた PC には、取り込んだフォルダが残っていることがある。"""
    e = _engine(name)
    if e is None or not e.kind:
        return e is not None
    return edition.engine(e.kind, cfg) == name


def reinstall_blocker(cfg: Settings, name: str, plat: str = None) -> str:
    """依存関係のファイルが変わったエンジンの install を、やり直さない理由(やり直してよいなら空)。
    やり直すのは、いまの版で使うエンジンで、その install が作った環境がすでにあるときだけ。"""
    e = _engine(name)
    if e is None:
        return "このエンジンは、更新では扱いません"
    if not engine_in_use(cfg, name):
        return (f"いまの版({'ライト版' if edition.is_lite(cfg) else 'フル版'})では使っていないエンジンなので、環境には触りません"
                "(版を切り替える setup が、そのとき環境を整えます)")
    if engine_env(cfg, name, plat) is None:
        return (f"このエンジンの環境({e.env} フォルダ)がまだ無いので、作りません"
                "(環境を作るのは setup です)")
    return ""
