# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""管理役の待ち受けと、止め方。Ctrl+C を押したら、必ず終わるようにする。

そのままの uvicorn は、開いている接続と裏の仕事が終わるまで、いつまでも待つ。そのため次のときに Ctrl+C で止まらなかった(2026-12-27):
- ブラウザで動画を開いたまま: ブラウザは途中まで読んで待つので、送りかけの応答が終わらない。
- 裏のスレッドの仕事(モデルのダウンロードなど)が残っている: Python は、スレッドが終わるまでプロセスを終えない。
- Windows で、相手が先に切った接続の片づけに失敗した(WinError 10054): 閉じた接続の数が合わず、サーバーが待ち続ける。
"""
import asyncio
import logging
import os
import sys
import threading
import time

import uvicorn

from . import procman

log = logging.getLogger("studio.serve")
CONNECTION_WAIT_S = 3       # Ctrl+C のあと、開いている接続を待つ長さ。過ぎたら切る
STOP_LIMIT_S = 60           # Ctrl+C から終わるまでの上限(エンジンと LLM を止めるのに、ふだんは数秒、長くて 20 秒ほど)
LEFTOVER_WAIT_S = 8         # 片づけが済んだあと(または 2 回目の Ctrl+C のあと)、残った仕事を待つ長さ


class ExitGuard:
    """期限を過ぎてもプロセスが残っていたら、エンジンを止めて終わらせる見張り。ふつうに終われば、何もしない。"""

    def __init__(self, stop_all=procman._stop_all, leave=os._exit):
        self._stop_all, self._leave = stop_all, leave
        self._deadline = None

    def arm(self, seconds: float) -> None:
        """いまから seconds 秒を期限にする。もっと早い期限が決まっていれば、そのまま。"""
        first, end = self._deadline is None, time.monotonic() + seconds
        self._deadline = end if first else min(self._deadline, end)
        if first:
            threading.Thread(target=self._watch, name="exit-guard", daemon=True).start()

    @property
    def armed(self) -> bool:
        return self._deadline is not None

    def finishing(self) -> None:
        """片づけが済んだ。止めている途中のときだけ、期限を縮める(テストなどで、止めずに lifespan だけを閉じたときは何もしない)。"""
        if self.armed:
            self.arm(LEFTOVER_WAIT_S)

    def _watch(self) -> None:
        while time.monotonic() < self._deadline:
            time.sleep(0.1)
        try:
            log.warning("残っている仕事を待たずに終わります")
            self._stop_all()
        finally:
            self._leave(0)


guard = ExitGuard()


class _QuietStop(logging.Filter):
    """止めるために切った接続のエラー(CancelledError の長い表示)を画面に出さない。止めている間だけ。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not guard.armed:
            return True
        text = record.getMessage()
        cut = bool(record.exc_info and isinstance(record.exc_info[1], asyncio.CancelledError))
        return not (cut or "CancelledError" in text or "timeout graceful shutdown exceeded" in text)


class Server(uvicorn.Server):
    def handle_exit(self, sig, frame) -> None:
        guard.arm(LEFTOVER_WAIT_S if self.should_exit else STOP_LIMIT_S)
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets=None) -> None:
        log.info("スタジオを止めています(数秒かかります。長くても 1 分ほどで終わります)")
        await super().shutdown(sockets)


def quiet_connection_reset(loop, context: dict) -> None:
    """相手が先に切った接続を片づけるときの、Windows の asyncio のエラー(WinError 10054 など)を画面に出さない。ほかはいつもどおり出す。"""
    if isinstance(context.get("exception"), ConnectionError) and "_call_connection_lost" in f"{context.get('message')} {context.get('handle')}":
        log.debug("相手が先に切った接続を片づけました: %s", context["exception"])
        return
    loop.default_exception_handler(context)


def run(app, host: str, port: int) -> None:
    """待ち受けて、止められるまで動かす(uvicorn.run と同じ。止め方だけが違う)。"""
    logging.getLogger("uvicorn.error").addFilter(_QuietStop())
    server = Server(uvicorn.Config(app, host=host, port=port, log_level="info", timeout_graceful_shutdown=CONNECTION_WAIT_S))
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    if not server.started:
        sys.exit(3)             # 待ち受けを始められなかった(ポートが使われているなど)
