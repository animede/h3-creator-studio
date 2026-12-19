# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""スタジオ本体とエンジンの更新(update.bat / update.sh → scripts/update.py、部品は studio/updater.py)。

git の操作は、一時フォルダに作ったリポジトリ(取得元の役の bare と、その clone)で試す。ネットワークは使わない。
この PC でスタジオやエンジンが動いていても結果が変わらないよう、「動いているか」の確かめは必ず差し替える(本物のポートには触らない)。"""
import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from studio import updater
from studio.config import Settings

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


U = _load("studio_update_script", ROOT / "scripts" / "update.py")
S = sys.modules.get("studio_setup_script") or _load("studio_setup_script", ROOT / "scripts" / "setup.py")

# この PC の git の設定(署名・既定の枝の名前・フックなど)に左右されないようにする。updater の git も os.environ を見るので、同じ値を入れる
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
HAVE_GIT = shutil.which("git") is not None


def git(cwd, *args) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", env={**os.environ, **GIT_ENV})
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} → {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r.stdout.strip()


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Remote:
    """取得元の役: bare のリポジトリと、そこへ push するための作業用の clone。"""

    def __init__(self, tmp: Path, name: str, files: dict):
        self.work = tmp / f"src-{name}"
        self.bare = tmp / f"remote-{name}.git"
        self.work.mkdir(parents=True)
        git(self.work, "init", "-q", "-b", "main")
        for rel, text in files.items():
            write(self.work / rel, text)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", "最初の版")
        git(tmp, "clone", "-q", "--bare", str(self.work), str(self.bare))
        git(self.work, "remote", "add", "origin", str(self.bare))
        git(self.work, "fetch", "-q", "origin")
        git(self.work, "branch", "-q", "--set-upstream-to=origin/main", "main")

    def clone(self, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        git(dest.parent, "clone", "-q", str(self.bare), str(dest))
        return dest

    def push(self, files: dict, message: str, branch: str = "main") -> str:
        """files を書いて(値が None なら消して)コミットし、取得元へ push する。コミットを返す。"""
        git(self.work, "checkout", "-q", branch)
        for rel, text in files.items():
            if text is None:
                (self.work / rel).unlink()
            else:
                write(self.work / rel, text)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message)
        git(self.work, "push", "-q", "origin", branch)
        return git(self.work, "rev-parse", "HEAD")


@unittest.skipUnless(HAVE_GIT, "git が無い")
class GitCase(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = Path(self._t.name).resolve()
        self._env = mock.patch.dict(os.environ, GIT_ENV)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._t.cleanup()

    def engine(self, name: str = "h3", files: dict = None):
        """取得元と、その clone(エンジンのフォルダの役)。"""
        remote = Remote(self.tmp, name, files or {"core/a.py": "a = 1\n", "b.txt": "b\n", "requirements.txt": "torch\n"})
        repo = remote.clone(self.tmp / "components" / name)
        return remote, repo, updater.Target(name, f"エンジン {name}", repo, 1, "/health")

    def head(self, repo: Path) -> str:
        return git(repo, "rev-parse", "HEAD")


class UpdateRepoTest(GitCase):
    def test_fast_forward_reports_what_changed(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        new = remote.push({"docs/x.md": "x\n", "b.txt": None}, "説明を足して b を消す")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.UPDATED)
        self.assertTrue(o.changed and not o.problem)
        self.assertEqual((o.old, o.new, self.head(repo)), (old, new, new))
        self.assertEqual((o.branch, o.upstream), ("main", "origin/main"))
        self.assertEqual(o.commits, 2)
        self.assertEqual(o.subjects, ["説明を足して b を消す", "a を 2 にする"])          # 新しい順
        self.assertEqual(sorted(o.files), ["b.txt", "core/a.py", "docs/x.md"])
        self.assertFalse(o.deps_changed)
        self.assertRegex(o.new_date, r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual((repo / "core" / "a.py").read_text(), "a = 2\n")
        self.assertFalse((repo / "b.txt").exists())
        self.assertEqual(git(repo, "status", "--porcelain"), "")

    def test_up_to_date(self):
        _remote, repo, t = self.engine()
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.CURRENT)
        self.assertEqual((o.old, o.new, o.commits), (self.head(repo), self.head(repo), 0))
        self.assertFalse(o.changed or o.problem)

    def test_dependency_files_ask_for_reinstall(self):
        remote, _repo, t = self.engine()
        remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.UPDATED)
        self.assertTrue(o.deps_changed)
        for name in ("requirements.txt", "requirements-windows.txt", "easy-music/requirements.txt", "pyproject.toml", "uv.lock",
                     "scripts/install.ps1", "scripts\\install.bat", "scripts/install.sh", "setup.sh", "setup.bat", "Requirements.TXT"):
            self.assertTrue(updater.is_dep_file(name), name)
        for name in ("core/runner.py", "docs/requirements.md", "README.md", "scripts/prepare_lowvram.py", "venv-freeze.txt", "scripts/check_install.py"):
            self.assertFalse(updater.is_dep_file(name), name)

    def test_local_changes_elsewhere_are_kept(self):
        remote, repo, t = self.engine()
        write(repo / "b.txt", "手元で変えた\n")                    # 更新で変わらないファイル
        write(repo / "memo.txt", "管理外のメモ\n")
        new = remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.UPDATED)
        self.assertEqual(self.head(repo), new)
        self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "手元で変えた\n")
        self.assertEqual((repo / "memo.txt").read_text(encoding="utf-8"), "管理外のメモ\n")
        self.assertEqual(o.kept_changes, 1)

    def test_overlapping_local_change_is_skipped_and_untouched(self):
        for staged in (False, True):
            with self.subTest(staged=staged):
                name = "h3" if not staged else "ace"
                remote, repo, t = self.engine(name, {"core/a.py": "a = 1\n", "日本語 メモ.txt": "元\n"})
                old = self.head(repo)
                write(repo / "core/a.py", "a = 99  # 手元\n")
                write(repo / "日本語 メモ.txt", "手元\n")
                if staged:
                    git(repo, "add", "-A")
                remote.push({"core/a.py": "a = 2\n", "日本語 メモ.txt": "新\n"}, "両方を変える")
                o = updater.update_repo(t)
                self.assertEqual(o.status, updater.SKIPPED)
                self.assertTrue(o.problem and not o.changed)
                self.assertEqual((o.old, o.new, self.head(repo)), (old, old, old))           # 何も進めていない
                self.assertEqual((repo / "core/a.py").read_text(encoding="utf-8"), "a = 99  # 手元\n")
                self.assertEqual((repo / "日本語 メモ.txt").read_text(encoding="utf-8"), "手元\n")
                self.assertIn("手元で変えたファイル", o.reason)
                self.assertIn("手元で変えたファイル: core/a.py", o.detail)
                self.assertIn("手元で変えたファイル: 日本語 メモ.txt", o.detail)              # 日本語と空白の名前も、そのまま
                self.assertIn(f'変えた所を見る: git -C "{repo}" diff', o.advice)
                # そのまま貼り付けられるコマンドで(場所つき。空白のある名前は引用符で囲む)
                self.assertIn(f'変更が要らなければ(そのファイルの手元の変更が消えます): git -C "{repo}" checkout -- core/a.py "日本語 メモ.txt"', o.advice)
                self.assertIn(f'変更を残すなら: git -C "{repo}" stash → もう一度 update → git -C "{repo}" stash pop', o.advice)
                self.assertEqual(o.commits, 1)                                                # 取得元に新しいものがあることは分かる

    def test_line_ending_only_difference_is_not_a_local_change(self):
        # 改行(CR)だけが違うファイルは、手元の変更として重なりに数えない(Windows で取り出し方によって CRLF になっただけのもの。
        # 2026-12-19、RTX 4060 Laptop の Windows で minimax-h3 の scripts/install.bat がこれでエンジンの更新を止めていた)
        remote, repo, t = self.engine("h3", {"scripts/install.bat": "@echo off\nrem old\n", "b.txt": "b\n"})
        (repo / "scripts/install.bat").write_bytes(b"@echo off\r\nrem old\r\n")
        self.assertIn("scripts/install.bat", git(repo, "status", "--porcelain"))           # git には変えたファイルに見える
        mine = write(repo / "b.txt", "手元で変えた\n")
        new = remote.push({"scripts/install.bat": "@echo off\nrem new\n"}, "install.bat を変える")
        o = updater.update_repo(t, apply=False)
        self.assertEqual(o.status, updater.AVAILABLE, o.reason)                            # 確かめるだけなら、何も触らない
        self.assertEqual((repo / "scripts/install.bat").read_bytes(), b"@echo off\r\nrem old\r\n")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.UPDATED, o.reason)
        self.assertEqual(self.head(repo), new)
        self.assertEqual((repo / "scripts/install.bat").read_text(encoding="utf-8"), "@echo off\nrem new\n")
        self.assertEqual(mine.read_text(encoding="utf-8"), "手元で変えた\n")                # 本当の手元の変更は残す
        self.assertEqual(o.kept_changes, 1)

    def test_untracked_file_in_the_way_is_skipped_and_untouched(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        write(repo / "core/new.py", "手元の下書き\n")
        remote.push({"core/new.py": "配布の版\n"}, "new.py を足す")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.SKIPPED)
        self.assertEqual(self.head(repo), old)
        self.assertEqual((repo / "core/new.py").read_text(encoding="utf-8"), "手元の下書き\n")
        self.assertIn("同じ名前のファイル", o.reason)
        self.assertEqual(o.detail, ["手元のファイル: core/new.py"])

    def test_ignored_local_file_is_not_overwritten(self):
        # git は、.gitignore で無視しているファイルを、早送りで黙って上書きする(git pull も同じ)。それも手元のものなので、取り込まずに知らせる
        remote, repo, t = self.engine("h3", {"a.txt": "a\n", ".gitignore": "local.cfg\ncache\n"})
        old = self.head(repo)
        write(repo / "local.cfg", "手元の設定\n")
        write(remote.work / "local.cfg", "配布の設定\n")
        git(remote.work, "add", "-f", "local.cfg")
        git(remote.work, "commit", "-q", "-m", "local.cfg を配る")
        git(remote.work, "push", "-q", "origin", "main")
        o = updater.update_repo(t)
        self.assertEqual((o.status, self.head(repo)), (updater.SKIPPED, old))
        self.assertEqual((repo / "local.cfg").read_text(encoding="utf-8"), "手元の設定\n")
        self.assertIn("同じ名前のファイル", o.reason)
        self.assertEqual(o.detail, ["手元のファイル: local.cfg"])
        (repo / "local.cfg").unlink()                               # どかせば、取り込める
        self.assertEqual(updater.update_repo(t).status, updater.UPDATED)
        self.assertEqual((repo / "local.cfg").read_text(encoding="utf-8"), "配布の設定\n")

    def test_local_file_where_the_update_needs_a_folder(self):
        remote, repo, t = self.engine("h3", {"a.txt": "a\n", ".gitignore": "local.cfg\ncache\n"})
        old = self.head(repo)
        write(repo / "cache", "手元のファイル(無視している名前)\n")
        write(remote.work / "cache" / "index.txt", "配布\n")
        git(remote.work, "add", "-f", "cache/index.txt")
        git(remote.work, "commit", "-q", "-m", "cache/ を配る")
        git(remote.work, "push", "-q", "origin", "main")
        o = updater.update_repo(t)
        self.assertEqual((o.status, self.head(repo)), (updater.SKIPPED, old))
        self.assertEqual(o.detail, ["手元のファイル: cache"])
        self.assertEqual((repo / "cache").read_text(encoding="utf-8"), "手元のファイル(無視している名前)\n")

    def test_file_and_folder_swaps_inside_the_update_are_not_mistaken_for_local_files(self):
        remote, repo, t = self.engine("h3", {"conv": "ファイル\n", "d/x.txt": "x\n", "keep.txt": "k\n"})
        git(remote.work, "rm", "-q", "-r", "conv", "d")
        write(remote.work / "conv" / "inner.txt", "中身\n")       # ファイル → フォルダ
        write(remote.work / "d", "フォルダ → ファイル\n")
        git(remote.work, "add", "-A")
        git(remote.work, "commit", "-q", "-m", "入れ替え")
        git(remote.work, "push", "-q", "origin", "main")
        new = git(remote.work, "rev-parse", "HEAD")
        o = updater.update_repo(t)
        self.assertEqual((o.status, self.head(repo)), (updater.UPDATED, new))
        self.assertEqual((repo / "conv" / "inner.txt").read_text(encoding="utf-8"), "中身\n")
        self.assertTrue((repo / "d").is_file())

    def test_local_folder_where_the_update_adds_a_file_is_refused_by_git(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        write(repo / "extra" / "keep.txt", "手元のファイル\n")
        remote.push({"extra": "配布のファイル\n"}, "extra を足す")
        o = updater.update_repo(t)
        self.assertEqual((o.status, self.head(repo), o.new), (updater.FAILED, old, old))
        self.assertIn("git が断りました", o.reason)
        self.assertTrue(o.detail)                                    # git の説明を添える
        self.assertEqual((repo / "extra" / "keep.txt").read_text(encoding="utf-8"), "手元のファイル\n")

    def test_only_fetch_and_fast_forward_touch_the_folder(self):
        remote, repo, t = self.engine()
        write(repo / "b.txt", "手元で変えた\n")
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        seen = []

        def spy(cmd, **kw):
            seen.append((cmd[3:], kw.get("timeout")))
            return subprocess.run(cmd, **kw)
        o = updater.update_repo(t, run=spy)
        self.assertEqual(o.status, updater.UPDATED)
        self.assertEqual([c for c in seen if "fetch" in c[0]],
                         [([*updater.FETCH_CONFIG, "fetch", "--no-progress", "origin"], updater.FETCH_TIMEOUT_S)])
        # 早送りだけ。無視しているファイルも上書きさせない。書き換えている途中の git を時間切れで止めない
        self.assertEqual([c for c in seen if c[0][0] == "merge"],
                         [(["merge", "--ff-only", "--no-overwrite-ignore", o.new], updater.MERGE_TIMEOUT_S)])
        verbs = {next(a for a in args if not a.startswith("-") and "=" not in a) for args, _ in seen}
        self.assertLessEqual(verbs, {"rev-parse", "symbolic-ref", "config", "fetch", "rev-list", "log", "diff", "merge", "show"})
        # 手元を捨てる・書き換える操作(stash / reset / checkout / clean / pull / rebase)は、どこにも無い
        # (checkout を使うのは、途中で止まった取り込みを元に戻すときだけ。下のテスト)

    def test_without_knowing_the_local_changes_nothing_is_taken(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        write(repo / "b.txt", "手元で変えた\n")
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        seen = []

        def blind(cmd, **kw):                  # 手元の変更を調べる git diff だけが失敗する(時間切れなど)
            seen.append(cmd[3:])
            if cmd[3:] == ["diff", "--name-only", "--no-renames", "-z", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 1, "", "fatal: 読めません")
            return subprocess.run(cmd, **kw)
        o = updater.update_repo(t, run=blind)
        self.assertEqual((o.status, self.head(repo), o.new), (updater.FAILED, old, old))
        self.assertIn("確かめられないので、取り込みませんでした", o.reason)
        self.assertEqual(o.detail, ["fatal: 読めません"])
        self.assertFalse([c for c in seen if c[0] in ("merge", "checkout")])      # 取り込みも、書き戻しもしていない
        self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "手元で変えた\n")

    @unittest.skipIf(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "書き込み禁止のフォルダで試す(Windows と root では、禁止にならない)")
    def test_half_done_fast_forward_is_put_back(self):
        files = {"a.txt": "a1\n", "z.txt": "z1\n", "away.txt": "消える\n", "sub/b.txt": "b1\n", "sub/gone.txt": "消える\n", "keep/k.txt": "k1\n"}
        remote, repo, t = self.engine(files=files)
        old = self.head(repo)
        new = remote.push({"a.txt": "a2\n", "z.txt": "z2\n", "away.txt": None, "sub/b.txt": "b2\n", "sub/gone.txt": None,
                           "new.txt": "n\n", "newdir/deep/n.txt": "n\n", "keep/more/m.txt": "m\n"}, "いろいろ変える")
        write(repo / "keep" / "k.txt", "手元で変えた\n")
        (repo / "mine").mkdir()                # 手元の空のフォルダ(更新とは関係ない)は、そのまま
        mine = {**files, "keep/k.txt": "手元で変えた\n"}
        os.chmod(repo / "sub", 0o555)          # この中は書き換えられない(Windows で、ほかのアプリが開いているファイルの役)
        try:
            # git は sub の中を書き換えられずに失敗を返すが、ほかのファイルは新しい版に書き換えてしまう(HEAD は進まない)
            o = updater.update_repo(t)
            self.assertEqual((o.status, self.head(repo), o.new), (updater.FAILED, old, old))
            self.assertIn("途中まで書き換えた分は元に戻した", o.reason)
            self.assertTrue(any("sub/b.txt" in line for line in o.detail), o.detail)        # 書き換えられなかったファイルは、git の説明に出る
            self.assertIn("閉じてから、もう一度 update を実行してください", o.advice[0])
            # 更新の前と同じに戻っている: 書き換えた分・消した分は戻り、新しく作った分は無く、手元の変更はそのまま
            self.assertEqual({rel: (repo / rel).read_text(encoding="utf-8") for rel in files}, mine)
            self.assertFalse((repo / "new.txt").exists() or (repo / "newdir").exists())        # そのために作られたフォルダも残さない
            self.assertEqual(git(repo, "status", "--porcelain"), "M keep/k.txt")
            self.assertEqual(sorted(p.name for p in repo.iterdir() if p.name != ".git"), ["a.txt", "away.txt", "keep", "mine", "sub", "z.txt"])
            self.assertEqual(sorted(p.name for p in (repo / "keep").iterdir()), ["k.txt"])
        finally:
            os.chmod(repo / "sub", 0o755)
        o = updater.update_repo(t)             # 書き換えられるようになれば、次はふつうに入る
        self.assertEqual((o.status, self.head(repo)), (updater.UPDATED, new))
        self.assertEqual(((repo / "a.txt").read_text(), (repo / "sub" / "b.txt").read_text(), (repo / "new.txt").read_text()), ("a2\n", "b2\n", "n\n"))
        self.assertFalse((repo / "away.txt").exists() or (repo / "sub" / "gone.txt").exists())
        self.assertEqual((repo / "keep" / "k.txt").read_text(encoding="utf-8"), "手元で変えた\n")

    @unittest.skipIf(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "書き込み禁止のフォルダで試す(Windows と root では、禁止にならない)")
    def test_half_done_fast_forward_that_cannot_be_put_back_is_said_so(self):
        remote, repo, t = self.engine(files={"a.txt": "a1\n", "sub/b.txt": "b1\n"})
        old = self.head(repo)
        remote.push({"a.txt": "a2\n", "sub/b.txt": "b2\n"}, "両方を変える")

        def no_checkout(cmd, **kw):            # 元に戻す操作も通らない(まず無いが、そのときに「前のままです」と言わないこと)
            if "checkout" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "error: 書けません")
            return subprocess.run(cmd, **kw)
        os.chmod(repo / "sub", 0o555)
        try:
            o = updater.update_repo(t, run=no_checkout)
        finally:
            os.chmod(repo / "sub", 0o755)
        self.assertEqual((o.status, self.head(repo), o.new), (updater.FAILED, old, old))
        self.assertIn("途中で止まりました(古い版と新しい版のファイルが混ざっているかもしれません)", o.reason)
        self.assertNotIn("前のまま", o.reason)
        self.assertIn("status", o.advice[0])

    def test_diverged_is_skipped(self):
        remote, repo, t = self.engine()
        write(repo / "local.txt", "手元のコミット\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "手元のコミット")
        mine = self.head(repo)
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.SKIPPED)
        self.assertEqual((self.head(repo), o.new, o.ahead, o.commits), (mine, mine, 1, 1))
        self.assertIn("早送りできません", o.reason)
        self.assertIn(f'手元のコミットを見る: git -C "{repo}" log --oneline origin/main..HEAD', o.advice)
        self.assertIn(f'手元のコミットを残して取り込むなら: git -C "{repo}" pull --rebase', o.advice)
        self.assertTrue(any(a.endswith(f'git -C "{repo}" reset --hard origin/main') and "消えます" in a for a in o.advice))

    def test_ahead_only_is_not_a_problem(self):
        _remote, repo, t = self.engine()
        write(repo / "local.txt", "x\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "手元のコミット")
        o = updater.update_repo(t)
        self.assertEqual((o.status, o.ahead), (updater.AHEAD, 1))
        self.assertFalse(o.problem)

    def test_detached_head_is_skipped(self):
        remote, repo, t = self.engine()
        git(repo, "checkout", "-q", "--detach")
        old = self.head(repo)
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.SKIPPED)
        self.assertEqual(self.head(repo), old)
        self.assertIn("固定されています", o.reason)
        self.assertTrue(o.advice[0].endswith(f'git -C "{repo}" checkout main'))

    def test_branch_without_upstream_is_skipped(self):
        _remote, repo, t = self.engine()
        git(repo, "checkout", "-q", "-b", "mine")
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.SKIPPED)
        self.assertIn("取得元", o.reason)
        self.assertTrue(o.advice[0].endswith(f'git -C "{repo}" checkout main'))
        self.assertTrue(o.advice[1].endswith(f'git -C "{repo}" branch --set-upstream-to=origin/main'))

    def test_other_branch_follows_its_own_upstream(self):
        remote, repo, t = self.engine()
        git(remote.work, "checkout", "-q", "-b", "lab-test")
        git(remote.work, "push", "-q", "-u", "origin", "lab-test")
        git(repo, "fetch", "-q", "origin")
        git(repo, "checkout", "-q", "-b", "lab-test", "origin/lab-test")
        new = remote.push({"core/a.py": "a = 3\n"}, "試しの変更", branch="lab-test")
        remote.push({"core/a.py": "a = 2\n"}, "main の変更", branch="main")
        o = updater.update_repo(t)
        self.assertEqual((o.status, o.branch, o.upstream), (updater.UPDATED, "lab-test", "origin/lab-test"))
        self.assertEqual(self.head(repo), new)                       # main ではなく、追いかけている枝の先へ
        self.assertIn("lab-test", U.branch_note(o))
        self.assertEqual(U.branch_note(updater.Outcome("h3", "x", repo, updater.CURRENT, branch="main", upstream="origin/main")), "")

    def test_not_a_git_clone_and_missing_folder(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        o = updater.update_repo(updater.Target(updater.STUDIO, updater.STUDIO_LABEL, plain))
        self.assertEqual(o.status, updater.NOT_GIT)
        self.assertTrue(o.problem)
        self.assertIn("zip", o.advice[0])
        o = updater.update_repo(updater.Target("h3", "x", plain))
        self.assertEqual(o.status, updater.NOT_GIT)
        self.assertNotIn("zip", o.advice[0])
        o = updater.update_repo(updater.Target("h3", "x", self.tmp / "nope", custom_dir=True))
        self.assertEqual(o.status, updater.MISSING)
        self.assertIn("[components.h3] dir", o.reason)

    def test_unreachable_remote_changes_nothing(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        remote.push({"core/a.py": "a = 2\n"}, "a を 2 にする")
        shutil.move(str(remote.bare), str(self.tmp / "gone.git"))         # 取得元に届かない(ネットワークが無いのと同じ)
        o = updater.update_repo(t)
        self.assertEqual(o.status, updater.UNREACHABLE)
        self.assertTrue(o.problem and not o.changed)
        self.assertEqual((self.head(repo), o.new), (old, old))
        self.assertIn("届きませんでした", o.reason)
        self.assertTrue(o.detail)                                          # git の言い分も添える
        self.assertIn("何も変えていません", o.advice[0])

    def test_check_only_looks(self):
        remote, repo, t = self.engine()
        old = self.head(repo)
        new = remote.push({"core/a.py": "a = 2\n", "requirements.txt": "torch\nnumpy\n"}, "a と依存関係")
        o = updater.update_repo(t, apply=False)
        self.assertEqual(o.status, updater.AVAILABLE)
        self.assertEqual((o.old, o.new, o.commits, o.deps_changed), (old, new, 1, True))
        self.assertEqual(self.head(repo), old)                             # 作業ツリーは進めない
        self.assertEqual((repo / "core/a.py").read_text(), "a = 1\n")
        self.assertFalse(o.changed or o.problem)
        write(repo / "core/a.py", "a = 99\n")                              # 取り込めない状態でも「更新がある」と分かる
        o = updater.update_repo(t, apply=False)
        self.assertEqual(o.status, updater.AVAILABLE)
        self.assertIn("重なる", o.reason)
        self.assertEqual((repo / "core/a.py").read_text(), "a = 99\n")

    def test_studio_version_before_and_after(self):
        remote = Remote(self.tmp, "studio", {"studio/__init__.py": '__version__ = "3.1.0"\n'})
        repo = remote.clone(self.tmp / "studio")
        t = updater.Target(updater.STUDIO, updater.STUDIO_LABEL, repo)
        o = updater.update_repo(t)
        self.assertEqual((o.status, o.old_version, o.new_version), (updater.CURRENT, "3.1.0", "3.1.0"))
        self.assertIn("v3.1.0", U.headline(o))
        remote.push({"studio/__init__.py": '__version__ = "3.1.1"\n'}, "v3.1.1")
        o = updater.update_repo(t)
        self.assertEqual((o.status, o.old_version, o.new_version), (updater.UPDATED, "3.1.0", "3.1.1"))
        self.assertIn("v3.1.0 → v3.1.1", U.headline(o))
        remote.push({"studio/x.py": "x\n"}, "版の番号はそのまま")
        o = updater.update_repo(t)
        self.assertIn("版は v3.1.1 のまま", U.headline(o))

    def test_git_that_cannot_run_is_reported_not_raised(self):
        _remote, repo, t = self.engine()

        def no_git(*a, **kw):
            raise FileNotFoundError("git")
        o = updater.update_repo(t, run=no_git)
        self.assertEqual(o.status, updater.FAILED)
        self.assertIn("git が見つかりません", o.detail)

        def slow(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        self.assertEqual(updater.run_git(repo, ["status"], timeout=5, run=slow).rc, 124)

    def test_git_never_waits_for_input(self):
        seen = {}

        def fake(cmd, **kw):
            seen.update(kw, cmd=cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        updater.run_git(self.tmp, ["status"], run=fake)
        self.assertEqual(seen["cmd"][:3], ["git", "-C", str(self.tmp)])
        self.assertEqual(seen["env"]["GIT_TERMINAL_PROMPT"], "0")          # https の名前とパスワードを端末で聞かせない
        self.assertIs(seen["stdin"], subprocess.DEVNULL)
        self.assertTrue(seen["timeout"])


class RunningTest(unittest.TestCase):
    def cfg(self, **over):
        return Settings({"host": "127.0.0.1", "port": 8700, **over}, Path("/nowhere"))

    def test_studio_running_needs_our_status(self):
        asked = []

        def probe(answer):
            def f(url, timeout=2.0):
                asked.append(url)
                return answer
            return f
        self.assertEqual(updater.studio_running(self.cfg(), probe((200, {"components": {"h3": {}}}))), "http://127.0.0.1:8700/")
        self.assertEqual(asked, ["http://127.0.0.1:8700/api/status"])
        self.assertIsNone(updater.studio_running(self.cfg(), probe((200, {"status": "ok"}))))        # 同じポートの別のアプリ
        self.assertIsNone(updater.studio_running(self.cfg(), probe((404, None))))
        self.assertIsNone(updater.studio_running(self.cfg(), probe((None, None))))                   # 動いていない
        self.assertEqual(updater.studio_state(self.cfg(), probe((200, {"components": {}}))), ("http://127.0.0.1:8700/", "running"))
        self.assertEqual(updater.studio_state(self.cfg(), probe((None, None))), ("http://127.0.0.1:8700/", ""))
        # ポートは開いているのに応えが無い: 固まったスタジオかもしれないので、動いているものとして扱う
        self.assertEqual(updater.studio_state(self.cfg(), probe((updater.SILENT, None))), ("http://127.0.0.1:8700/", "silent"))
        self.assertEqual(updater.studio_running(self.cfg(), probe((updater.SILENT, None))), "http://127.0.0.1:8700/")
        self.assertEqual(updater.studio_url(self.cfg(host="0.0.0.0", port=8702)), "http://127.0.0.1:8702/")
        self.assertEqual(updater.studio_url(self.cfg(host="::1")), "http://[::1]:8700/")

    def test_engines_running(self):
        tgts = [updater.Target(updater.STUDIO, "s", Path("/x")), updater.Target("h3", "a", Path("/x"), 8611, "/api/status"),
                updater.Target("ace", "c", Path("/x"), 8001, "/health")]
        asked = []

        def probe(url, timeout=2.0):
            asked.append(url)
            return (200, {}) if ":8001/" in url else (None, None)
        self.assertEqual(updater.engines_running(tgts, probe), {"ace"})
        self.assertEqual(sorted(asked), ["http://127.0.0.1:8001/health", "http://127.0.0.1:8611/api/status"])      # スタジオ本体は別に確かめる
        self.assertEqual(updater.engines_running(tgts[:1], probe), set())
        # 応えが無いだけのエンジン(作っている最中など)も、動いているものとして数える
        self.assertEqual(updater.engines_running(tgts, lambda url, timeout=2.0: (updater.SILENT, None) if ":8611/" in url else (None, None)), {"h3"})

    def test_http_probe_on_loopback(self):
        with socket.socket() as s:                       # 使われていないポート(確保して閉じたもの)
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        self.assertEqual(updater.http_probe(f"http://127.0.0.1:{closed}/api/status", timeout=2.0), (None, None))

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                ok = self.path == "/api/status"
                body = json.dumps({"components": {}}).encode() if ok else b"not json"
                self.send_response(200 if self.path != "/missing" else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):      # プロキシの設定があっても、直接つなぐ
                self.assertEqual(updater.http_probe(base + "/api/status"), (200, {"components": {}}))
            self.assertEqual(updater.http_probe(base + "/other"), (200, None))
            self.assertEqual(updater.http_probe(base + "/missing"), (404, None))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_http_probe_tells_a_silent_port_from_a_closed_one(self):
        with socket.socket() as quiet:                   # つながるが、何も応えない(固まったスタジオの役)
            quiet.bind(("127.0.0.1", 0))
            quiet.listen(8)
            url = f"http://127.0.0.1:{quiet.getsockname()[1]}/api/status"
            self.assertEqual(updater.http_probe(url, timeout=2.0, patient=0.3), (updater.SILENT, None))

        class Hangup(socketserver.BaseRequestHandler):   # つながるが、何も言わずに切る(HTTP を話さない別のアプリの役)
            def handle(self):
                pass
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Hangup)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertEqual(updater.http_probe(f"http://127.0.0.1:{srv.server_address[1]}/api/status", patient=5.0), (None, None))
        finally:
            srv.shutdown()
            srv.server_close()


class TargetsTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name).resolve()

    def tearDown(self):
        self._t.cleanup()

    def cfg(self, components: dict, **over):
        return Settings({"components_dir": "components", "components": components, **over}, self.root)

    def test_engine_table_matches_setup_and_studio_toml(self):
        from studio.components import get_spec
        from studio.config import load_settings
        cfg = load_settings(ROOT)
        self.assertEqual([e.name for e in updater.ENGINES], [n for n in S.ORDER if S.COMPS[n].url])       # git で取り込むエンジンの全部
        for e in updater.ENGINES:
            self.assertEqual(e.label, S.COMPS[e.name].label)
            self.assertEqual(e.port, int(cfg.components[e.name]["port"]))
            self.assertEqual(e.health, get_spec(e.name, cfg).health_path)
        from studio import edition
        by = {e.name: e for e in updater.ENGINES}
        # 環境のフォルダ = エンジン自身の install が作るもの(h3 の install.sh / install.ps1 は venv、h3image は uv venv .venv、ace は uv sync)
        self.assertEqual(S.component_steps("h3", models=True, plat="linux")[1].argv[0], f"{by['h3'].env}/bin/python")
        self.assertEqual(S.component_steps("h3image", models=False, plat="linux")[0].argv[-1], by["h3image"].env)
        self.assertEqual((by["ace"].env, by["h3"].kind), (".venv", ""))                       # 動画(h3)はどちらの版でも使う
        for e in updater.ENGINES:
            if e.kind:
                self.assertIn(e.name, edition.ENGINE_CHOICES[e.kind])

    def test_targets_are_the_studio_and_installed_engines(self):
        (self.root / "components" / "minimax-h3").mkdir(parents=True)
        (self.root / "components" / "ACE-Step-1.5-fast").mkdir(parents=True)
        elsewhere = self.root / "elsewhere"
        cfg = self.cfg({"h3": {"repo": "minimax-h3", "port": 9611}, "h3image": {"dir": str(elsewhere)},
                        "ace": {"repo": "ACE-Step-1.5-fast", "enabled": False}})
        got = updater.targets(cfg)
        self.assertEqual([t.name for t in got], ["studio", "h3", "h3image"])          # 無効のエンジンは数えない
        self.assertEqual(got[0].path, self.root)
        self.assertEqual((got[1].path, got[1].port, got[1].custom_dir), (self.root / "components" / "minimax-h3", 9611, False))
        self.assertEqual((got[2].path, got[2].port, got[2].custom_dir), (elsewhere, 8633, True))     # dir の場所は、無くても対象(知らせる)
        cfg = self.cfg({"h3": {"repo": "minimax-h3"}, "h3image": {"repo": "minimax-h3-image-server"}})
        self.assertEqual([t.name for t in updater.targets(cfg)], ["studio", "h3"])                    # 入れていないエンジン(ライト版など)は数えない

    def test_select(self):
        all_t = [updater.Target(n, n, self.root) for n in ("studio", "h3", "ace")]
        self.assertEqual(updater.select(all_t, ""), (all_t, []))
        picked, bad = updater.select(all_t, " H3 , studio ")
        self.assertEqual(([t.name for t in picked], bad), (["studio", "h3"], []))
        picked, bad = updater.select(all_t, "h3image,aivis")
        self.assertEqual((picked, bad), ([], ["aivis"]))            # h3image は入っていないだけ。aivis は対象にできない名前

    def test_reinstall_only_for_engines_in_use_that_have_their_own_env(self):
        comps = {"h3": {"repo": "minimax-h3"}, "h3image": {"repo": "minimax-h3-image-server"}, "ace": {"repo": "ACE-Step-1.5-fast"}}
        h3, ace = self.root / "components" / "minimax-h3", self.root / "components" / "ACE-Step-1.5-fast"
        write(h3 / "app.py")
        write(ace / "app.py")
        cfg = self.cfg(comps)
        # フォルダがあるだけ(環境が無い): 環境を作らない
        self.assertEqual(updater.reinstall_blocker(cfg, "h3", "linux"), "このエンジンの環境(venv フォルダ)がまだ無いので、作りません(環境を作るのは setup です)")
        self.assertIn("環境(.venv フォルダ)がまだ無い", updater.reinstall_blocker(cfg, "ace", "linux"))
        # h3 を .venv で動かしている PC: install.sh / install.ps1 は venv を一から作り始めるので、やり直さない
        write(h3 / ".venv" / "bin" / "python")
        self.assertIsNone(updater.engine_env(cfg, "h3", "linux"))
        self.assertTrue(updater.reinstall_blocker(cfg, "h3", "linux"))
        write(h3 / "venv" / "bin" / "python")
        write(ace / ".venv" / "bin" / "python")
        self.assertEqual(updater.engine_env(cfg, "h3", "linux"), h3 / "venv" / "bin" / "python")
        self.assertEqual((updater.reinstall_blocker(cfg, "h3", "linux"), updater.reinstall_blocker(cfg, "ace", "linux")), ("", ""))
        self.assertTrue(updater.reinstall_blocker(cfg, "h3", "win32"))                            # Windows は Scripts\python.exe
        write(h3 / "venv" / "Scripts" / "python.exe")
        self.assertEqual(updater.reinstall_blocker(cfg, "h3", "win32"), "")
        # ライト版(目印の LITE): 画像・音楽は sdcpp / acecpp。h3image と ace は、フォルダと環境があっても触らない。動画(h3)はやり直す
        write(self.root / "LITE", "")
        lite = self.cfg(comps)
        self.assertEqual([updater.engine_in_use(lite, n) for n in ("h3", "h3image", "ace")], [True, False, False])
        self.assertTrue(updater.reinstall_blocker(lite, "ace", "linux").startswith("いまの版(ライト版)では使っていないエンジンなので、環境には触りません"))
        self.assertEqual(updater.reinstall_blocker(lite, "h3", "linux"), "")
        # [edition] music = "ace" と選び直していれば、ライト版でも使う
        self.assertEqual(updater.reinstall_blocker(self.cfg(comps, edition={"music": "ace"}), "ace", "linux"), "")
        (self.root / "LITE").unlink()
        self.assertTrue(updater.reinstall_blocker(self.cfg(comps, edition={"lite": True}), "ace", "linux").startswith("いまの版(ライト版)では使っていない"))
        self.assertEqual(updater.reinstall_blocker(cfg, "aivis", "linux"), "このエンジンは、更新では扱いません")

    def test_pending_file_round_trip(self):
        self.assertEqual(updater.load_pending(self.root), {"studio": None, "engines": {}})
        state = updater.load_pending(self.root)
        studio = updater.Outcome("studio", "s", self.root, updater.UPDATED, old="a" * 40, new="b" * 40)
        eng = updater.Outcome("h3", "e", self.root, updater.UPDATED, old="c" * 40, new="d" * 40, deps_changed=True)
        plain = updater.Outcome("ace", "e", self.root, updater.UPDATED, old="c" * 40, new="d" * 40)
        same = updater.Outcome("h3image", "e", self.root, updater.CURRENT, deps_changed=True)
        self.assertEqual([updater.note_pulled(state, o) for o in (studio, eng, plain, same)], [True, True, False, False])
        updater.save_pending(self.root, state)
        got = updater.load_pending(self.root)
        self.assertEqual((got["studio"]["from"], got["studio"]["to"]), ("a" * 40, "b" * 40))
        self.assertEqual(list(got["engines"]), ["h3"])
        self.assertTrue(updater.has_pending(got))
        # 仕上げが済まないうちに次の更新が来たら、「どこから」は最初のものを引き継ぐ
        updater.note_pulled(got, updater.Outcome("studio", "s", self.root, updater.UPDATED, old="b" * 40, new="e" * 40))
        self.assertEqual((got["studio"]["from"], got["studio"]["to"]), ("a" * 40, "e" * 40))
        got["studio"], got["engines"] = None, {}
        updater.save_pending(self.root, got)
        self.assertFalse(updater.pending_path(self.root).exists())                            # 空になったら消す
        write(updater.pending_path(self.root), "{ 壊れた")
        self.assertEqual(updater.load_pending(self.root), {"studio": None, "engines": {}})
        write(updater.pending_path(self.root), json.dumps({"studio": "x", "engines": {"h3": {}, "nope": {}, "ace": 1}}))
        self.assertEqual(updater.load_pending(self.root), {"studio": None, "engines": {"h3": {}}})


STUDIO_TOML = """host = "127.0.0.1"
port = 1
components_dir = "components"
[components.h3]
repo = "minimax-h3"
port = 2
[components.h3image]
repo = "minimax-h3-image-server"
port = 3
[components.ace]
repo = "ACE-Step-1.5-fast"
port = 4
[components.aivis]
repo = "AivisSpeech-Engine"
port = 5
"""
ENGINE_FILES = {"app.py": "v = 1\n", "requirements.txt": "torch\n",
                "scripts/install.sh": "#!/usr/bin/env bash\necho installed >> install.log\n"}


class MainTest(GitCase):
    """scripts/update.py の流れ。スタジオ本体と 2 つのエンジン(h3 は components/、ace は dir で外)を、一時フォルダに作る。"""

    def setUp(self):
        super().setUp()
        self.studio_remote = Remote(self.tmp, "studio", {"studio.toml": STUDIO_TOML, "studio/__init__.py": '__version__ = "3.1.0"\n',
                                                         ".gitignore": "components/\nlogs/\nstudio.local.toml\n.venv/\nLITE\n",
                                                         "setup.sh": "#!/usr/bin/env bash\necho \"$@\" >> setup-args.log\n"})
        self.root = self.studio_remote.clone(self.tmp / "studio")
        self.h3_remote = Remote(self.tmp, "h3", ENGINE_FILES)
        self.h3 = self.h3_remote.clone(self.root / "components" / "minimax-h3")
        self.ace_remote = Remote(self.tmp, "ace", ENGINE_FILES)
        self.ace = self.ace_remote.clone(self.tmp / "my-ace")
        write(self.root / "studio.local.toml", f"[components.ace]\ndir = '{self.ace}'\n")
        write(self.h3 / "venv" / "bin" / "python")            # エンジンの環境(install がやり直せるのは、これがあるときだけ)
        write(self.ace / ".venv" / "bin" / "python")
        self.spawned = []

    def run_main(self, *argv, probe=None, spawn=None, which=None, plat="linux"):
        def default_spawn(root):
            self.spawned.append(root)
            return 0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = U.main(list(argv), root=self.root, probe=probe or (lambda url, timeout=2.0: (None, None)),
                        spawn=spawn or default_spawn, which=which or (lambda name: "/usr/bin/git"), plat=plat)
        return rc, buf.getvalue()

    def pending(self):
        return updater.load_pending(self.root)

    def test_nothing_to_update(self):
        rc, out = self.run_main()
        self.assertEqual(rc, 0)
        self.assertIn("[スタジオ本体] 更新はありません(v3.1.0、", out)
        self.assertIn("[MiniMax-H3(動画・静止画)] 更新はありません(", out)
        self.assertIn("[ACE-Step(音楽)] 更新はありません(", out)
        self.assertNotIn("MiniMax-H3-Image", out)                          # 入れていないエンジンは出さない
        self.assertIn("すべて最新です。更新はありませんでした。", out)
        self.assertIn("スタジオの起動: ./run.sh", out)
        self.assertEqual(self.spawned, [])
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_engine_update_without_dependency_change_needs_no_install(self):
        new = self.h3_remote.push({"app.py": "v = 2\n"}, "モデルを外して読み直した後のデコードを直す")
        rc, out = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(self.h3), new)
        self.assertIn("[MiniMax-H3(動画・静止画)] 更新しました: ", out)
        self.assertIn(f"→ {new[:7]}(", out)
        self.assertIn("1 件の変更", out)
        self.assertIn("・モデルを外して読み直した後のデコードを直す", out)
        self.assertEqual(U.clip("あ" * 56), "あ" * 56)                    # 長い件名は 1 行に収める
        self.assertEqual(U.clip("あ" * 57), "あ" * 55 + "…")
        self.assertIn("install のやり直し: 要りません(依存関係のファイルは変わっていません)", out)
        self.assertIn("更新が入りました: MiniMax-H3(動画・静止画)", out)
        self.assertEqual(self.spawned, [])                                 # 仕上げは無い
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_dependency_change_is_noted_before_the_finish_runs(self):
        self.h3_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")
        seen = {}

        def spawn(root):
            seen["pending"] = updater.load_pending(root)                  # 仕上げを始める前に、控えが書いてある
            updater.save_pending(root, {"studio": None, "engines": {}})   # 仕上げが済んだ
            return 0
        rc, out = self.run_main(spawn=spawn)
        self.assertEqual(rc, 0)
        self.assertEqual(list(seen["pending"]["engines"]), ["h3"])
        self.assertIn("install のやり直し: 済みました", out)
        self.assertNotIn("前回の更新の続き", out)

    def test_unfinished_finish_is_reported_and_resumed_next_time(self):
        self.h3_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")
        rc, out = self.run_main(spawn=lambda root: 1)                      # install が失敗した(控えは残る)
        self.assertEqual(rc, 1)
        self.assertIn("install のやり直し: まだ終わっていません(もう一度 ./update.sh を実行すると、続きから進みます)", out)
        self.assertIn("仕上げ(環境の更新)が終わっていないものがあります", out)
        self.assertNotIn("スタジオの起動", out)
        self.assertEqual(list(self.pending()["engines"]), ["h3"])

        def spawn(root):
            self.spawned.append(root)
            updater.save_pending(root, {"studio": None, "engines": {}})
            return 0
        rc, out = self.run_main(spawn=spawn)                               # 次の実行: 新しい取り込みは無いが、仕上げの続きを行う
        self.assertEqual((rc, self.spawned), (0, [self.root]))
        self.assertIn("[MiniMax-H3(動画・静止画)] 更新はありません(", out)
        self.assertIn("install のやり直し: 済みました(前回の更新の続き)", out)

    def test_studio_update_runs_the_finish(self):
        new = self.studio_remote.push({"studio/__init__.py": '__version__ = "3.1.1"\n', "web/app.js": "x\n"}, "v3.1.1")
        seen = {}

        def spawn(root):
            seen["pending"] = updater.load_pending(root)
            updater.save_pending(root, {"studio": None, "engines": {}})
            return 0
        rc, out = self.run_main(spawn=spawn)
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(self.root), new)
        self.assertEqual(seen["pending"]["studio"]["to"], new)
        self.assertIn("[スタジオ本体] 更新しました: v3.1.0 → v3.1.1(", out)
        self.assertIn("管理役の環境(.venv)の更新: 済みました", out)
        self.assertIn("更新が入りました: スタジオ本体", out)

    def test_running_studio_stops_everything(self):
        self.studio_remote.push({"web/app.js": "x\n"}, "新しい版")
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        heads = (self.head(self.root), self.head(self.h3))
        asked = []

        def probe(url, timeout=2.0):
            asked.append(url)
            return (200, {"components": {}}) if url == "http://127.0.0.1:1/api/status" else (None, None)
        rc, out = self.run_main(probe=probe)
        self.assertEqual(rc, U.EXIT_RUNNING)
        self.assertIn("スタジオが動いています(http://127.0.0.1:1/)", out)
        self.assertIn("何も変えていません", out)
        self.assertEqual((self.head(self.root), self.head(self.h3)), heads)
        self.assertEqual(asked, ["http://127.0.0.1:1/api/status"])         # エンジンも取得元も、確かめに行っていない
        self.assertEqual(self.spawned, [])

    def test_studio_port_that_does_not_answer_counts_as_running(self):
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        head = self.head(self.h3)
        rc, out = self.run_main(probe=lambda url, timeout=2.0: (updater.SILENT, None) if url == "http://127.0.0.1:1/api/status" else (None, None))
        self.assertEqual(rc, U.EXIT_RUNNING)
        self.assertIn("スタジオのポートが使われていて、待っても応えがありません(http://127.0.0.1:1/)", out)
        self.assertIn("何も変えていません", out)
        self.assertEqual(self.head(self.h3), head)

    def test_running_engine_is_skipped_and_the_rest_goes_on(self):
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        ace_new = self.ace_remote.push({"app.py": "v = 2\n"}, "新しい版")
        h3_old = self.head(self.h3)
        rc, out = self.run_main(probe=lambda url, timeout=2.0: (200, {}) if url == "http://127.0.0.1:2/api/status" else (None, None))
        self.assertEqual(rc, 1)
        self.assertEqual((self.head(self.h3), self.head(self.ace)), (h3_old, ace_new))
        self.assertIn("[MiniMax-H3(動画・静止画)] 飛ばしました: このエンジンが動いています(ポート 2)", out)
        self.assertNotIn("[MiniMax-H3(動画・静止画)] 取得元を確かめています", out)       # 動いているものは、取得元を見に行かない
        self.assertIn("[ACE-Step(音楽)] 更新しました: ", out)
        self.assertIn("確かめられなかった・取り込めなかったものがあります: MiniMax-H3(動画・静止画)", out)

    def test_blocked_folder_is_skipped_with_advice_and_the_rest_goes_on(self):
        write(self.h3 / "app.py", "v = 99\n")
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        ace_new = self.ace_remote.push({"app.py": "v = 2\n"}, "新しい版")
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertEqual((self.h3 / "app.py").read_text(), "v = 99\n")
        self.assertEqual(self.head(self.ace), ace_new)
        self.assertIn("[MiniMax-H3(動画・静止画)] 飛ばしました: 手元で変えたファイルが、更新で変わるファイルと重なるので、取り込めません", out)
        self.assertIn("    手元で変えたファイル: app.py", out)
        self.assertIn(f'    対処: 変更が要らなければ(そのファイルの手元の変更が消えます): git -C "{self.h3}" checkout -- app.py', out)
        self.assertIn(f'    対処: 変更を残すなら: git -C "{self.h3}" stash → もう一度 update → git -C "{self.h3}" stash pop', out)
        self.assertNotIn("    場所: ", out)                                 # 対処のコマンドに場所が入っている
        self.assertIn("更新が入りました: ACE-Step(音楽)", out)

    def test_check_changes_nothing_even_while_the_studio_runs(self):
        self.studio_remote.push({"web/app.js": "x\n"}, "新しい版")
        self.h3_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")
        heads = (self.head(self.root), self.head(self.h3))
        rc, out = self.run_main("--check", probe=lambda url, timeout=2.0: (200, {"components": {}}))
        self.assertEqual(rc, 0)
        self.assertEqual((self.head(self.root), self.head(self.h3)), heads)
        self.assertIn("確かめるだけ。何も変えません", out)
        self.assertIn("[スタジオ本体] 更新があります: ", out)
        self.assertIn("[MiniMax-H3(動画・静止画)] 更新があります: ", out)
        self.assertIn("[ACE-Step(音楽)] 更新はありません(", out)
        self.assertIn("更新があります: スタジオ本体、MiniMax-H3(動画・静止画)。取り込むには、スタジオを止めて ./update.sh を実行してください", out)
        self.assertEqual(self.spawned, [])
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_only_limits_the_targets(self):
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        ace_old = self.head(self.ace)
        self.ace_remote.push({"app.py": "v = 2\n"}, "新しい版")
        rc, out = self.run_main("--only", "h3")
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(self.ace), ace_old)
        self.assertNotIn("ACE-Step", out)
        self.assertNotIn("スタジオ本体]", out)
        rc, out = self.run_main("--only", "h3,llm")
        self.assertEqual(rc, 2)
        self.assertIn("--only に使えない名前があります: llm", out)
        rc, out = self.run_main("--only", "h3image")                 # 入れていないエンジンだけを指した
        self.assertEqual(rc, 0)
        self.assertIn("更新の対象がありません(--only h3image: 指定したものは、この PC に入っていません)", out)
        self.assertNotIn("すべて最新です", out)

    def test_without_git_or_with_broken_settings_nothing_happens(self):
        self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        old = self.head(self.h3)
        rc, out = self.run_main(which=lambda name: None, plat="win32")
        self.assertEqual(rc, 1)
        self.assertIn("git が見つかりません", out)
        self.assertIn("winget install --id Git.Git", out)
        self.assertIn("何も変えていません", out)
        write(self.root / "studio.local.toml", "[components.h3\ndir = 'x'\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn("設定(studio.toml / studio.local.toml)を読めません", out)
        self.assertEqual(self.head(self.h3), old)

    def test_no_network_is_reported_per_folder(self):
        for remote in (self.studio_remote, self.h3_remote, self.ace_remote):
            shutil.move(str(remote.bare), str(remote.bare) + ".gone")
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertEqual(out.count("確かめられませんでした: 取得元(origin)に届きませんでした"), 6)         # 経過とまとめに 1 回ずつ × 3
        self.assertIn("対処: ネットワークを確かめて、もう一度 update を実行してください(このフォルダは何も変えていません)", out)
        self.assertEqual(out.count(f"    場所: {self.h3}"), 1)             # 対処にコマンドが無いときは、場所を出す
        self.assertIn("どの取得元にも届きませんでした。ネットワークにつながっているかを確かめて、もう一度実行してください。何も変えていません。", out)
        self.assertNotIn("すべて最新です", out)
        self.assertNotIn("失敗しました", out)

    def test_zip_install_still_updates_the_engines(self):
        shutil.rmtree(self.root / ".git")                                  # zip で入れたスタジオ(.git が無い)
        new = self.h3_remote.push({"app.py": "v = 2\n"}, "新しい版")
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn("[スタジオ本体] 更新できません: git のクローンではありません", out)
        self.assertIn("zip で入れたスタジオは、ここからは更新できません", out)
        self.assertEqual(self.head(self.h3), new)

    def test_dependency_change_without_an_env_builds_nothing(self):
        shutil.rmtree(self.h3 / "venv")                                    # フォルダはあるが、環境はまだ作っていない
        new = self.h3_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")
        rc, out = self.run_main()
        self.assertEqual((rc, self.spawned), (0, []))                       # 取り込みはするが、仕上げは無い
        self.assertEqual(self.head(self.h3), new)
        self.assertIn("    依存関係のファイルが変わりましたが、install はやり直しません: このエンジンの環境(venv フォルダ)がまだ無いので、作りません", out)
        self.assertNotIn("install のやり直し:", out)
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_lite_pc_never_builds_the_engines_it_does_not_use(self):
        """2026-12-16 の実機(ライト版の Windows ノート): フル版から切り替えたときに残った画像・音楽のエンジンの環境を、更新が一から作った。"""
        write(self.root / "LITE", "")
        write(self.root / ".venv" / "bin" / "python")                     # 管理役の環境
        shutil.rmtree(self.h3 / "venv")
        self.studio_remote.push({"web/app.js": "x\n"}, "新しい版")
        self.ace_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")       # ace は環境もあるが、ライト版では使わない
        calls = []

        def call(argv, **kw):
            calls.append(argv)
            return 0

        def spawn(root):                                                   # 仕上げは本物(何を流すかだけを差し替える)
            with mock.patch.object(U, "find_uv", lambda plat=None, **kw: "/opt/uv"):
                return U.finish(root, call=call, plat="linux")
        rc, out = self.run_main(spawn=spawn)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [U.studio_env_argv(self.root, "/opt/uv", "linux")])           # 管理役の環境だけ。setup も install も流さない
        self.assertIn("[ACE-Step(音楽)] 更新しました: ", out)
        self.assertIn("install はやり直しません: いまの版(ライト版)では使っていないエンジンなので、環境には触りません", out)
        self.assertIn("管理役の環境(.venv)の更新: 済みました", out)
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_engine_whose_env_disappeared_before_the_finish_is_not_reported_as_done(self):
        self.h3_remote.push({"requirements.txt": "torch\nnumpy\n"}, "numpy を足す")

        def spawn(root):
            shutil.rmtree(self.h3 / "venv")                                # 控えた後で、環境が無くなった
            return U.finish(root, call=lambda argv, **kw: 0, plat="linux")
        rc, out = self.run_main(spawn=spawn)
        self.assertEqual(rc, 0)
        self.assertIn("install のやり直し: 行いませんでした(このエンジンの環境(venv フォルダ)がまだ無いので", out)
        self.assertNotIn("install のやり直し: 済みました", out)


class FinishTest(GitCase):
    """取り込んだ後の仕上げ(--finish): スタジオ本体は管理役の環境(.venv)だけ、エンジンは install のやり直し。setup は流さない。"""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "studio"
        write(self.root / "studio.toml", STUDIO_TOML)
        write(self.root / "setup.sh", "#!/usr/bin/env bash\necho \"$@\" >> setup-args.log\n")         # 流れたら分かるように(流れてはいけない)
        write(self.root / ".venv" / "bin" / "python")
        self.uv = self.tmp / "bin" / "uv"                                    # にせの uv: 引数を控えるだけ
        write(self.uv, "#!/usr/bin/env bash\necho \"$@\" >> \"$(dirname \"$0\")/uv-args.log\"\nexit \"${FAKE_UV_RC:-0}\"\n")
        self.uv.chmod(0o755)
        self.h3 = self.root / "components" / "minimax-h3"
        write(self.h3 / "scripts" / "install.sh", "#!/usr/bin/env bash\necho installed >> install.log\nexit \"${FAKE_INSTALL_RC:-0}\"\n")
        write(self.h3 / "venv" / "bin" / "python")
        self.ace = self.tmp / "my-ace"
        write(self.ace / "setup.sh", "#!/usr/bin/env bash\necho \"$@\" >> ace-args.log\n")
        write(self.ace / ".venv" / "bin" / "python")
        write(self.root / "studio.local.toml", f"[components.ace]\ndir = '{self.ace}'\n")
        self._setup = mock.patch.object(U, "load_setup", lambda root: S)       # 一時フォルダには scripts/setup.py が無いので、本物を使う
        self._py312 = mock.patch.object(S, "python312_env", lambda *a, **kw: {})      # 無ければ uv で Python を取りに行く(ネットワーク)
        self._uv = mock.patch.object(S, "ensure_uv_on_path", lambda: True)
        self._find_uv = mock.patch.object(U, "find_uv", lambda plat=None, **kw: str(self.uv))
        for p in (self._setup, self._py312, self._uv, self._find_uv):
            p.start()

    def tearDown(self):
        for p in (self._setup, self._py312, self._uv, self._find_uv):
            p.stop()
        super().tearDown()

    def finish(self, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = U.finish(self.root, **kw)
        return rc, buf.getvalue()

    def pend(self, studio=False, engines=()):
        updater.save_pending(self.root, {"studio": {"from": "a", "to": "b"} if studio else None,
                                         "engines": {n: {"from": "a", "to": "b"} for n in engines}})

    def test_nothing_pending(self):
        self.assertEqual(self.finish(), (0, ""))

    def test_studio_env_command_is_the_same_as_setup_step_2(self):
        py = self.root / ".venv" / "bin" / "python"
        self.assertEqual(U.studio_env_argv(self.root, "uv", "linux"), ["uv", "pip", "install", "--python", str(py), "-r", str(self.root / "requirements.txt")])
        self.assertEqual(U.studio_env_argv(self.root, "uv", "win32")[4], str(self.root / ".venv" / "Scripts" / "python.exe"))
        # setup.sh / setup.bat の [2/3] と同じ(ランチャーが変わったら、ここも揃える)
        self.assertIn("uv pip install --python .venv/bin/python -r requirements.txt", (ROOT / "setup.sh").read_text(encoding="utf-8"))
        self.assertIn("uv pip install --python .venv\\Scripts\\python.exe -r requirements.txt", (ROOT / "setup.bat").read_text(encoding="ascii"))

    @unittest.skipIf(sys.platform == "win32", "bash のにせの uv と install で試す")
    def test_studio_finish_refreshes_only_its_own_env_and_never_runs_setup(self):
        self.pend(studio=True, engines=("h3", "ace"))
        rc, out = self.finish(plat="linux")
        self.assertEqual(rc, 0)
        self.assertEqual((self.uv.parent / "uv-args.log").read_text().split(),
                         ["pip", "install", "--python", str(self.root / ".venv" / "bin" / "python"), "-r", str(self.root / "requirements.txt")])
        self.assertFalse((self.root / "setup-args.log").exists())
        self.assertIn("エンジンや道具の環境は作りません。モデルも取得しません。", out)
        # エンジンの install は、依存関係のファイルが変わったものを、ここで流す(components/ の中でも外でも同じ)
        self.assertEqual((self.h3 / "install.log").read_text().split(), ["installed"])
        self.assertEqual((self.ace / "ace-args.log").read_text().split(), ["--12gb", "--no-client", "--no-models"])
        self.assertFalse(updater.pending_path(self.root).exists())

    @unittest.skipIf(sys.platform == "win32", "bash のにせの uv と install で試す")
    def test_failed_env_refresh_stays_pending_and_engines_still_run(self):
        self.pend(studio=True, engines=("h3",))
        with mock.patch.dict(os.environ, {"FAKE_UV_RC": "7"}):
            rc, out = self.finish(plat="linux")
        self.assertEqual(rc, 1)
        self.assertIn("管理役の環境を新しくできませんでした(終了コード 7)", out)
        self.assertIn("もう一度 ./update.sh を実行すると、続きから進みます", out)
        self.assertEqual((self.h3 / "install.log").read_text().split(), ["installed"])
        state = updater.load_pending(self.root)
        self.assertTrue(state["studio"])
        self.assertEqual(state["engines"], {})

    def test_without_uv_or_the_studio_env_nothing_runs_and_it_stays_pending(self):
        self.pend(studio=True)
        write(self.root / ".venv" / "Scripts" / "python.exe")
        calls = []
        with mock.patch.object(U, "find_uv", lambda plat=None, **kw: None):
            rc, out = self.finish(call=lambda argv, **kw: calls.append(argv) or 0, plat="win32")
        self.assertEqual((rc, calls), (1, []))
        self.assertIn("uv が見つかりません(管理役の環境を新しくするのに使います)。入れてから、もう一度 .\\update.bat を実行してください(続きから進みます)", out)
        self.assertIn("winget install --id astral-sh.uv -e --source winget", out)
        shutil.rmtree(self.root / ".venv")
        rc, out = self.finish(call=lambda argv, **kw: calls.append(argv) or 0, plat="linux")
        self.assertEqual((rc, calls), (1, []))
        self.assertIn(f"管理役の環境がありません({self.root / '.venv' / 'bin' / 'python'})。./setup.sh を実行してください", out)
        self.assertTrue(updater.load_pending(self.root)["studio"])

    @unittest.skipIf(sys.platform == "win32", "bash の install で試す")
    def test_engine_install_failure_stays_pending(self):
        self.pend(engines=("h3", "ace"))
        with mock.patch.dict(os.environ, {"FAKE_INSTALL_RC": "3"}):
            rc, out = self.finish(plat="linux")
        self.assertEqual(rc, 1)
        self.assertIn("失敗しました: h3: 環境の作成(scripts/install)(終了コード 3)", out)
        self.assertFalse((self.root / "setup-args.log").exists())                             # スタジオ本体の仕上げは残っていない
        self.assertEqual(list(updater.load_pending(self.root)["engines"]), ["h3"])            # ace は済んだ
        rc, out = self.finish(plat="linux")                                                    # 直ったら、続きから
        self.assertEqual(rc, 0)
        self.assertFalse(updater.pending_path(self.root).exists())

    def test_install_uses_the_same_commands_as_setup(self):
        self.pend(engines=("h3",))
        calls = []

        def call(argv, **kw):
            calls.append((argv, kw["cwd"], kw["env"].get("PYTHONUNBUFFERED"), kw["stdin"]))
            return 0
        rc, _out = self.finish(call=call)
        self.assertEqual(rc, 0)
        want = S.component_steps("h3", models=False)[0].argv
        self.assertEqual(calls, [(want, str(self.h3), "1", subprocess.DEVNULL)])

    def test_env_refresh_runs_without_input(self):
        self.pend(studio=True)
        calls = []

        def call(argv, **kw):
            calls.append((argv, kw))
            return 0
        rc, _out = self.finish(call=call, plat="linux")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [(U.studio_env_argv(self.root, str(self.uv), "linux"), {"cwd": str(self.root), "stdin": subprocess.DEVNULL})])

    def test_engines_not_in_use_or_without_an_env_are_left_alone(self):
        """控えに残っていても(前の版の update が控えた・控えた後で環境が無くなった)、環境は作らない。控えからは消す。"""
        write(self.root / "LITE", "")                                                         # ライト版: ace は使わない
        shutil.rmtree(self.h3 / "venv")                                                       # h3 は環境が無い
        self.pend(engines=("h3", "ace"))
        calls = []
        rc, out = self.finish(call=lambda argv, **kw: calls.append(argv) or 0, plat="linux")
        self.assertEqual((rc, calls), (0, []))
        self.assertIn("install はやり直しません: このエンジンの環境(venv フォルダ)がまだ無いので、作りません", out)
        self.assertIn("install はやり直しません: いまの版(ライト版)では使っていないエンジンなので、環境には触りません", out)
        self.assertFalse(updater.pending_path(self.root).exists())


class FindUvTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = Path(self._t.name).resolve()

    def tearDown(self):
        self._t.cleanup()

    def test_find_uv_looks_where_the_installers_put_it(self):
        home = self.tmp / "home"
        none = lambda name: None                                                # noqa: E731
        self.assertEqual(U.find_uv("linux", which=lambda name: "/usr/bin/uv", home=home, env={}), "/usr/bin/uv")
        self.assertIsNone(U.find_uv("linux", which=none, home=home, env={}))
        write(home / ".local" / "bin" / "uv")
        self.assertEqual(U.find_uv("linux", which=none, home=home, env={}), str(home / ".local" / "bin" / "uv"))
        self.assertIsNone(U.find_uv("win32", which=none, home=home, env={}))        # Windows は uv.exe
        links = self.tmp / "appdata" / "Microsoft" / "WinGet" / "Links"
        write(links / "uv.exe")
        self.assertEqual(U.find_uv("win32", which=none, home=home, env={"LOCALAPPDATA": str(self.tmp / "appdata")}), str(links / "uv.exe"))


class LauncherFilesTest(unittest.TestCase):
    """update.bat / update.sh の書き方。どちらも、更新が自分自身(このファイル)を書き換えても壊れないこと。"""

    def test_bat_is_ascii_crlf_and_one_block(self):
        raw = (ROOT / "update.bat").read_bytes()
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))            # CRLF だけ
        lines = raw.split(b"\r\n")
        self.assertTrue(all(line.isascii() for line in lines))            # setup.bat と同じ理由(cmd は画面のコードページで読む)
        self.assertFalse(any(b"chcp" in line.lower() for line in lines if not line.lower().startswith(b"rem ")))
        self.assertEqual(lines[-1], b"")
        code = [ln for ln in lines if ln and not ln.lower().startswith(b"rem ")]
        # cmd は 1 行ごとに .bat を読み直すが、( ) の塊は走る前に丸ごと読む。git がこのファイルを書き換えても、読み直しが起きないよう、
        # 更新を始めてから終わるまでを 1 つの塊にして、その中の exit /b で終える
        start = code.index(b"(")
        self.assertEqual(code[-1], b")")
        block = code[start:]
        self.assertIn(b"    .venv\\Scripts\\python.exe scripts\\update.py %*", block)
        self.assertEqual(block[-2], b"  exit /b !YCS_RC!")
        self.assertEqual(sum(ln.count(b"(") - ln.count(b")") for ln in block), 0)
        self.assertFalse(any(b"python" in ln for ln in code[:start]))     # 塊の外では、更新を走らせない
        self.assertIn(b"setlocal EnableDelayedExpansion", code[:start])   # 塊の中で終了コードを読むのに要る
        self.assertIn(b'  if "%YCS_PAUSE%"=="1" pause', block)            # ダブルクリックで開いた画面が、結果を読む前に閉じないように
        # ラベルと call も、cmd にファイルを読み直させる
        self.assertFalse(any(ln.lstrip().lower().startswith((b"call ", b"goto ", b":")) for ln in code))
        # フォルダの名前に ! があっても cd できるよう、遅延展開は cd の後で有効にする
        self.assertLess(code.index(b'cd /d "%~dp0"'), code.index(b"setlocal EnableDelayedExpansion"))

    def test_bat_without_venv_shows_the_notice_from_the_ps1(self):
        bat = (ROOT / "update.bat").read_bytes()
        self.assertIn(b'powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\\setup_notice.ps1" update_no_venv\r\n', bat)
        raw = (ROOT / "scripts" / "setup_notice.ps1").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))                 # BOM: Windows PowerShell 5.1 が UTF-8 と読む
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertIn('"update_no_venv" = @(', raw.decode("utf-8-sig"))

    def test_sh_execs_python(self):
        text = (ROOT / "update.sh").read_text(encoding="utf-8")
        self.assertNotIn("\r", text)
        self.assertEqual(text.rstrip("\n").splitlines()[-1], 'exec .venv/bin/python scripts/update.py "$@"')     # exec: bash は残らない
        if sys.platform != "win32":
            self.assertTrue(os.access(ROOT / "update.sh", os.X_OK))


if __name__ == "__main__":
    unittest.main()
