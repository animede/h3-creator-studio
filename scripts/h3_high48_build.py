#!/usr/bin/env python
# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""高画質(48GB)の重み(刈り込み版の 8bit の MV 用モデル)を作る。エンジン(minimax-h3)の venv の Python で、エンジンのフォルダを cwd にして動かす
(studio/lite_setup.py の install_h3_high48 が呼ぶ。量子化は GPU を使う)。

エンジンが H3_PRUNED=1・H3_PRUNED_QUANT=int8dyn-convrot で参照モードの初回に作るキャッシュと、同じものを作る
(core/runner.py の _ensure_transformer_ref と _save_transformer_prequant。違うとエンジンが「メタデータが現在の設定と不一致」で読まずに作り直す):
  - ディレクトリ名と state のファイル名は core/pruned.py の PRUNED_QUANT_SPECS("int8dyn-convrot") の cache_name / state_filename
  - 量子化は core.pruned.load_pruned_ref_fresh(bf16 を CPU に載せ、層ごとに GPU で量子化)、保存は save_pruned_ref_cache(config.json + state)
  - meta.json は core/runner.py の _transformer_prequant_metadata(pruned=True) と同じ鍵と値
  - <名前>.tmp に作ってから置き換える(作りかけが「できている」ように見えない)
bf16 のシャード(multimodalart/MiniMax-H3-Pruned の transformer_ref/*、約 38GB)は、HF のキャッシュに取ってあること(無ければここで取る)。
消すのは呼び出し側(install_h3_high48)。

使い方(エンジンのフォルダで):
  venv/bin/python <スタジオ>/scripts/h3_high48_build.py --out models/prequant [--device cuda]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

QUANT = "int8dyn-convrot"
MODEL_ID = "MiniMaxAI/MiniMax-H3"
# core/runner.py の H3_INT8_MODULES_TO_NOT_CONVERT(定義時点の pristine 値。meta.json の照合キー)と同じ
MODULES_TO_NOT_CONVERT = ["audio_proj_in", "audio_proj_out", "context_embedder", "norm_out", "proj_in", "proj_out",
                          "time_embedder", "time_proj", "token_refiner"]
MIN_RAM_GB = 45.0          # core/runner.py の初回ロードの下限(bf16 の約 40GB を CPU に載せる)


def build_meta(spec, repo: str, group: int, torchao_version: str, torch_version: str, source_snapshot, pruned_snapshot) -> dict:
    """core/runner.py の _transformer_prequant_metadata(pruned=True) と同じ meta.json の中身。"""
    meta = {
        "model_id": MODEL_ID,
        "source_snapshot": source_snapshot,
        "torchao_version": torchao_version,
        "torch_version": torch_version,
        "quant_config": spec.meta_quant_config,          # pruned は方式ごとの文字列(int8dyn-convrot は "Int8DynamicActivationInt8WeightConfig+convrot")
        "modules_to_not_convert": sorted(MODULES_TO_NOT_CONVERT),
        "pruned_repo": repo,
        "pruned_snapshot": pruned_snapshot,
    }
    if spec.convrot:
        meta["convrot_group_size"] = group
    return meta


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="量子化キャッシュの置き場所(models/prequant。相対パスはエンジンのフォルダから)")
    ap.add_argument("--device", default="cuda", help="量子化を行うデバイス(既定 cuda)")
    args = ap.parse_args()

    sys.path.insert(0, os.getcwd())            # エンジンのフォルダ(core/ を import する)
    import core.hubenv  # noqa: F401,E402  Windows: HF キャッシュの symlink を使わない
    import importlib.metadata
    import torch
    from huggingface_hub import try_to_load_from_cache
    from core import pruned

    spec = pruned.get_quant_spec(QUANT)
    spec.check_available()
    repo = os.environ.get("H3_PRUNED_REPO", "multimodalart/MiniMax-H3-Pruned").strip()
    group = int(os.environ.get("H3_PRUNED_CONVROT_GROUP", "256"))
    out = Path(args.out) / spec.cache_name
    if (out / spec.state_filename).is_file() and (out / "config.json").is_file() and (out / "meta.json").is_file():
        print(f"できています: {out}")
        return 0

    avail = _avail_ram_gb()
    if avail is not None and avail < MIN_RAM_GB:
        print(f"空きメモリが {avail:.1f}GB です(bf16 の約 40GB を CPU に載せるので {MIN_RAM_GB:.0f}GB 以上要ります)", file=sys.stderr)
        return 2

    t0 = time.time()
    snapshot = pruned.pruned_snapshot_dir(repo)            # 取ってあれば、ネットワークを使わない
    print(f"bf16 の重み: {snapshot}")
    tr = pruned.load_pruned_ref_fresh(snapshot, args.device, group, quant=spec.name)
    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    pruned.save_pruned_ref_cache(tr, tmp, quant=spec.name)
    cached = try_to_load_from_cache(MODEL_ID, "transformer/config.json")
    pruned_cached = try_to_load_from_cache(repo, "transformer_ref/config.json")
    meta = build_meta(spec, repo, group, importlib.metadata.version("torchao"), torch.__version__,
                      str(cached) if cached else None, str(pruned_cached) if pruned_cached else None)
    (tmp / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) / 1e9
    print(f"できました: {out}({size:.1f}GB、{time.time() - t0:.0f} 秒)")
    return 0


def _avail_ram_gb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1e6
    except (OSError, ValueError, IndexError):
        pass
    try:
        import psutil
        return psutil.virtual_memory().available / 1e9
    except Exception:  # noqa: BLE001
        return None


if __name__ == "__main__":
    sys.exit(main())
