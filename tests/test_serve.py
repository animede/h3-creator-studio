# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""Ctrl+C で必ず終わること(studio/serve.py)。動画を開いたままのブラウザ・裏のスレッドの仕事が残っていても。"""
import asyncio
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from studio import serve

REPO_ROOT = Path(__file__).resolve().parent.parent
# 本物の待ち受け(serve.run)を、小さな応答で動かす。/video = 送り終わらない応答、/work = スレッドの長い仕事
APP = r"""
import asyncio, sys, time
from studio import serve
serve.CONNECTION_WAIT_S, serve.LEFTOVER_WAIT_S = 0.5, 0.5
async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await receive(); await send({"type": "lifespan.startup.complete"})
        await receive(); serve.guard.finishing(); print("cleaned", flush=True); await send({"type": "lifespan.shutdown.complete"}); return
    if scope["path"] == "/work":
        await asyncio.to_thread(time.sleep, 60)
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"x", "more_body": True})
    await asyncio.sleep(60)
serve.run(app, "127.0.0.1", int(sys.argv[1]))
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(sys.platform == "win32", "子プロセスへの Ctrl+C を、テストから安全に送れない")
class StopTest(unittest.TestCase):
    def stop(self, path):
        port = free_port()
        with tempfile.TemporaryFile() as out:
            p = subprocess.Popen([sys.executable, "-B", "-c", APP, str(port)], cwd=REPO_ROOT, stdout=out, stderr=out, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.addCleanup(p.kill)
            for _ in range(200):
                try:
                    s = socket.create_connection(("127.0.0.1", port), 1)
                    break
                except OSError:
                    time.sleep(0.1)
            self.addCleanup(s.close)
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            time.sleep(0.5)
            p.send_signal(signal.SIGINT)
            code = p.wait(20)
            out.seek(0)
            return code, out.read().decode("utf-8")

    def test_an_open_video_does_not_keep_the_studio_running(self):
        code, out = self.stop("/video")
        self.assertEqual(code, 0, out)
        self.assertIn("cleaned", out)                       # 片づけ(エンジンを止めるなど)は、いつもどおり通る
        self.assertNotIn("Traceback", out)
        self.assertNotIn("ERROR", out)

    def test_leftover_work_in_a_thread_does_not_keep_the_studio_running(self):
        code, out = self.stop("/work")
        self.assertEqual(code, 0, out)
        self.assertIn("cleaned", out)


class ExitGuardTest(unittest.TestCase):
    def guard(self):
        calls = []
        return serve.ExitGuard(lambda: calls.append("stop"), lambda code: calls.append(code)), calls

    def test_engines_are_stopped_before_leaving(self):
        g, calls = self.guard()
        g.arm(0.1)
        time.sleep(0.6)
        self.assertEqual(calls, ["stop", 0])

    def test_leaves_even_if_stopping_the_engines_fails(self):
        calls = []

        def fail():
            raise RuntimeError("x")
        g = serve.ExitGuard(fail, calls.append)
        g._deadline = 0
        with self.assertRaises(RuntimeError):
            g._watch()
        self.assertEqual(calls, [0])

    def test_closing_without_ctrl_c_never_ends_the_process(self):
        """テストなどで lifespan だけを閉じたときに、プロセスを終わらせない。"""
        g, calls = self.guard()
        g.finishing()
        self.assertFalse(g.armed)

    def test_the_deadline_only_gets_shorter(self):
        g, _ = self.guard()
        g._watch = lambda: None
        g.arm(5)
        first = g._deadline
        g.arm(60)
        self.assertEqual(g._deadline, first)
        g.arm(1)
        self.assertLess(g._deadline, first)


class QuietResetTest(unittest.TestCase):
    def handled(self, exc, handle):
        shown = []

        class Loop:
            def default_exception_handler(self, context):
                shown.append(context)
        serve.quiet_connection_reset(Loop(), {"message": f"Exception in callback {handle}", "exception": exc, "handle": f"<Handle {handle}>"})
        return not shown

    def test_only_the_cleanup_of_a_dropped_connection_is_quiet(self):
        name = "_ProactorBasePipeTransport._call_connection_lost(None)"
        self.assertTrue(self.handled(ConnectionResetError(10054, "x"), name))
        self.assertFalse(self.handled(ValueError("x"), name))
        self.assertFalse(self.handled(ConnectionResetError(10054, "x"), "other()"))

    def test_the_log_filter_only_works_while_stopping(self):
        rec = logging.LogRecord("uvicorn.error", logging.ERROR, "", 0, "Exception in ASGI application\n", (), (asyncio.CancelledError, asyncio.CancelledError(), None))
        old, serve.guard = serve.guard, serve.ExitGuard(lambda: None, lambda code: None)
        try:
            self.assertTrue(serve._QuietStop().filter(rec))
            serve.guard._deadline = 1.0
            self.assertFalse(serve._QuietStop().filter(rec))
            self.assertTrue(serve._QuietStop().filter(logging.LogRecord("uvicorn.error", logging.ERROR, "", 0, "別のエラー", (), None)))
        finally:
            serve.guard = old


if __name__ == "__main__":
    unittest.main()
