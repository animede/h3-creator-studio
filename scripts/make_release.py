#!/usr/bin/env python
# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""配布用の zip を 2 つ作る(docs/LITE.md「別配布」): フル版と、LITE の目印と README-LITE.md を足したライト版。

どちらも同じコミット(タグ)の `git archive` から作るので中身はずれない。ライト版の zip を展開して setup を実行すると、
目印があるのでライト版が既定になる(setup --lite と同じ)。フル版に上げるときは setup --full(目印も外す)か setup --only h3image,ace。

使い方(リポジトリ直下):
  .venv/bin/python scripts/make_release.py                 # HEAD から dist/ に yuzu-creator-studio-<版>.zip と -lite-<版>.zip
  .venv/bin/python scripts/make_release.py --ref v1.5.0    # タグから
  .venv/bin/python scripts/make_release.py --out /tmp/dist --lite-only
版は studio/__init__.py の __version__(--ref がタグなら、その名前と一致することを確かめる)。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio import __version__  # noqa: E402
from studio.edition import MARKER  # noqa: E402

NAME = "yuzu-creator-studio"
README_LITE = """# YUZU Creator Studio Lite

この zip はライト版です(小さな重みと C++ のエンジン。ダウンロード約 55GB、VRAM 6GB 級・CPU メモリ 16GB から)。
中身はフル版と同じプログラムで、`LITE` という目印のファイルが入っているだけです。

1. 展開したフォルダで `setup.bat`(Windows)/ `./setup.sh`(Linux)を実行します。ライト版として入ります。
2. `run.bat` / `./run.sh` で起動し、ブラウザで http://127.0.0.1:8700 を開きます(題名が「YUZU Creator Studio Lite」)。
3. フル版に上げるときは `setup.bat --full`(Linux は `./setup.sh --full`)か `setup --only h3image,ace`(約 150GB。画像と音楽のエンジンが高画質版に替わります)。

画像の重み(FLUX 3 Klein)は FLUX Kommunity License です(非商用は可。年商 500 万ドル未満なら生成物の商用利用も可)。
setup が原文の場所を示して同意を聞きます。詳しくは docs/LITE.md と README.md を見てください。
"""


def archive_name(edition: str, version: str) -> str:
    return f"{NAME}-{version}.zip" if edition == "full" else f"{NAME}-lite-{version}.zip"


def ref_version(ref: str) -> str | None:
    """--ref がタグ(v1.2.3)なら、その版。そうでなければ None。"""
    m = re.fullmatch(r"v(\d+\.\d+\.\d+)", ref)
    return m.group(1) if m else None


def git_archive(ref: str, out: Path, prefix: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "archive", "--format=zip", f"--prefix={prefix}/", "-o", str(out), ref], cwd=ROOT, check=True)


def add_lite_files(zip_path: Path, prefix: str) -> list:
    """フル版の zip に LITE の目印と README-LITE.md を足す(zip は追記できる)。足した名前を返す。"""
    names = []
    with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in ((f"{prefix}/{MARKER}", b""), (f"{prefix}/README-LITE.md", README_LITE.encode("utf-8"))):
            z.writestr(name, data)
            names.append(name)
    return names


def build(ref: str, out_dir: Path, editions: tuple) -> list:
    version = __version__
    tagged = ref_version(ref)
    if tagged and tagged != version:
        raise SystemExit(f"タグ {ref} と studio/__init__.py の __version__ = {version} が違います。版を合わせてから作ってください")
    made = []
    for edition in editions:
        prefix = f"{NAME}-{version}" + ("-lite" if edition == "lite" else "")
        out = out_dir / archive_name(edition, version)
        git_archive(ref, out, prefix)
        if edition == "lite":
            add_lite_files(out, prefix)
        made.append(out)
    return made


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ref", default="HEAD", help="元にするコミットかタグ(既定 HEAD)")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="出力フォルダ(既定 dist/)")
    ap.add_argument("--lite-only", action="store_true")
    ap.add_argument("--full-only", action="store_true")
    a = ap.parse_args()
    eds = ("lite",) if a.lite_only else ("full",) if a.full_only else ("full", "lite")
    for p in build(a.ref, Path(a.out), eds):
        print(f"{p}  {p.stat().st_size / 2**20:.1f}MB")
