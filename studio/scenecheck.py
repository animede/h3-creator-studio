# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MV・ショート動画のシーンが 90 度横倒しになっていないかを、制作ができあがったあとに 1 つずつ確かめる(見かたは plancheck.py の check_video)。
制作案の「この案で生成する」で、縦長の制作を、チェックを入れて作ったときだけ(制作の params の check_turned)。
結果はシーンの turned(True / False。まだなら None)に残り、画面は web/project.js が札と一文で知らせる。作り直すかは利用者が決める(自動では作り直さない)。
シーンを作り直すと turned は None に戻り、もう一度できあがったときに、そのシーンだけを見る。"""
import asyncio
import logging

from . import mv, plancheck
from .llm import IN_JOB

log = logging.getLogger("studio.scenecheck")


class SceneCheck:
    """1 つの Director(MV かショート動画)のシーンを確かめる。director.scene_check に入れておくと、制作ができあがるたびに start が呼ばれる。"""

    def __init__(self, llm, director):
        self.llm, self.director = llm, director
        self._tasks: dict = {}       # 制作の ID -> 確かめているタスク
        self._notes: dict = {}       # 制作の ID -> 途中でやめた理由 {missing: 取得が要るファイルの大きさ(GB)} / {error: 理由}。再起動で消えてよい(もう一度押せる)

    def start(self, pid: str, fetch: bool = False) -> None:
        """まだ見ていないシーンを、裏で確かめ始める(もう確かめている制作なら、そのまま続ける)。fetch: LLM が絵を見るためのファイルが無ければ、取得してから見る。"""
        if pid in self._tasks:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._notes.pop(pid, None)
        self._tasks[pid] = loop.create_task(self._run(pid, fetch))

    def view(self, pid: str) -> dict:
        return {"running": pid in self._tasks, "missing": "", "error": "", **self._notes.get(pid, {})}

    async def stop(self) -> None:
        """管理役の終わりに呼ぶ(確かめの続きが、止めた LLM をまた起こさないように)。"""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, pid: str, fetch: bool) -> None:
        IN_JOB.set(False)        # ジョブの終わりの通知から始まると、ジョブの中の印が写っている。ジョブではないので、RAM の少ない PC では、次の生成が終わるまで待つ
        try:
            while (found := self._next(pid)) is not None:       # 作り直しが始まったら(completed でなくなったら)やめる。できあがると、また start が呼ばれる
                params, scene, clip = found
                result = await plancheck.check_video(self.llm, clip, params["width"], params["height"], fetch)
                if result["missing"]:
                    self._notes[pid] = {"missing": result["missing"]}
                    return
                self.director.set_scene_turned(pid, scene, result["turned"])
        except Exception as e:  # noqa: BLE001  できあがった制作はそのまま。理由は画面に出す
            log.warning("シーンの向きを確かめられませんでした(%s): %s", pid, e)
            self._notes[pid] = {"error": str(getattr(e, "message", "") or e) or type(e).__name__}
        finally:
            self._tasks.pop(pid, None)

    def _next(self, pid: str):
        """次に見るシーン (params, scene, 動画のパス)。無ければ None。"""
        proj = self.director.ledger.get_mv_project(pid)
        if proj is None or proj["state"] != "completed" or not proj["params"].get("check_turned"):
            return None
        for scene in proj["scenes"]:
            if scene["status"] == "done" and scene.get("turned") is None:
                clip = mv.take_file(self.director.work(pid), scene.get("clip"))
                if clip is not None:
                    return proj["params"], scene, clip
        return None
