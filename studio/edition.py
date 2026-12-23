# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""版(edition): フル版かライト版か(docs/LITE.md)。

ライト版は別のアプリではなく「入っている部品の組」。見分け方は 2 つで、どちらかがあればライト版:
  - リポジトリ直下の目印ファイル `LITE`(別配布の zip に入れる。setup --lite も置く)
  - studio.local.toml の `[edition] lite = true`
部品の選び方(画像・音楽をどのエンジンで作るか)は `[edition]` の image / music。書かなければ版の既定
(ライト: sdcpp / acecpp、フル: h3image / ace)。動画はどちらも h3。
音楽は、どちらの版でも `music = "acemusic"`(ACE Music v1 Flash、setup --only acemusic で入れる)を選べる。
"""
from pathlib import Path
from typing import Optional

from . import config
from .config import Settings

MARKER = "LITE"
APP_NAME = "YUZU Creator Studio"
DEFAULT_ENGINES = {"full": {"image": "h3image", "music": "ace"}, "lite": {"image": "sdcpp", "music": "acecpp"}}
ENGINE_CHOICES = {"image": ("h3image", "sdcpp"), "music": ("ace", "acecpp", "acemusic")}      # acemusic = ACE Music v1 Flash(acemusic.cpp。任意で足す)


def marker_path(cfg: Settings = None) -> Path:
    cfg = cfg or config.settings
    return Path(cfg.root) / MARKER


def is_lite(cfg: Settings = None) -> bool:
    cfg = cfg or config.settings
    flag = str(cfg.edition.get("lite", "")).strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    return marker_path(cfg).exists()


def name(cfg: Settings = None) -> str:
    return "lite" if is_lite(cfg) else "full"


def app_name(cfg: Settings = None) -> str:
    """ブラウザの題名などに出す名前。"""
    return APP_NAME + (" Lite" if is_lite(cfg) else "")


def engine(kind: str, cfg: Settings = None) -> str:
    """画像(image)・音楽(music)を作る部品の名前。`[edition]` の指定が不正なら版の既定。"""
    cfg = cfg or config.settings
    value = str(cfg.edition.get(kind, "")).strip().lower()
    if value in ENGINE_CHOICES.get(kind, ()):
        return value
    return DEFAULT_ENGINES[name(cfg)][kind]


def info(cfg: Settings = None) -> dict:
    """/api/status の edition。"""
    cfg = cfg or config.settings
    return {"name": name(cfg), "app_name": app_name(cfg), "marker": marker_path(cfg).exists(),
            "engines": {kind: engine(kind, cfg) for kind in ENGINE_CHOICES}}


def set_marker(root: Path, lite: bool) -> Optional[Path]:
    """目印を置く(lite=True)か消す(False)。setup が使う。"""
    path = Path(root) / MARKER
    if lite:
        path.touch(exist_ok=True)
        return path
    if path.exists():
        path.unlink()
    return None
