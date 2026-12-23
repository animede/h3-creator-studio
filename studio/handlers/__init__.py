# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ジョブの種類ごとのハンドラ。kind(例: h3image.t2i)から Handler を引く。"""
from .. import edition
from . import ace, acecpp, acemusic, edit, h3, h3image, mv, sdcpp, short, upscale


def image_handlers() -> dict:
    """画像の仕事(h3image.t2i / h3image.edit)を送る先。版と [edition] image で決める(docs/LITE.md)。"""
    return sdcpp.HANDLERS if edition.engine("image") == "sdcpp" else h3image.HANDLERS


def music_handlers() -> dict:
    """音楽の仕事(ace.simple / ace.omakase)を送る先。版と [edition] music で決める。"""
    return {"acecpp": acecpp.HANDLERS, "acemusic": acemusic.HANDLERS}.get(edition.engine("music"), ace.HANDLERS)


HANDLERS = {**image_handlers(), **h3.HANDLERS, **music_handlers(), **mv.HANDLERS, **short.HANDLERS, **edit.HANDLERS, **upscale.HANDLERS}
