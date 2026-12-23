# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""エンジンカタログ: 4 つのエンジンの起動コマンド・準備確認・GPU の空け方を 1 か所にまとめる。"""
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .config import Settings, settings as default_settings
from . import agent_llm, h3config, h3imgcache, mv_audio, storage
from .gpu import smi_mib


class ComponentNotInstalled(Exception):
    """エンジンのフォルダや実行ファイルが見つからない。hint に次にやることを日本語で入れる。"""

    def __init__(self, name: str, hint: str):
        super().__init__(f"{name}: {hint}")
        self.name = name
        self.hint = hint


def _is_win() -> bool:
    return sys.platform == "win32"


def _find_first(candidates: list[Path]) -> Optional[Path]:
    for c in candidates:
        if c.is_file():
            return c
    return None


def _require_dir(name: str, d: Path) -> None:
    if not d.is_dir():
        raise ComponentNotInstalled(
            name, f"フォルダ {d} がありません。setup を実行するか、studio.local.toml の [components.{name}] の dir に実際の場所を書いてください。")


def _venv_python(name: str, d: Path, order: tuple[str, ...]) -> str:
    _require_dir(name, d)
    sub = "Scripts/python.exe" if _is_win() else "bin/python"
    py = _find_first([d / v / sub for v in order])
    if py is None:
        raise ComponentNotInstalled(
            name, f"{d} に仮想環境({' か '.join(order)})の python がありません。そのエンジンの setup を実行してください。")
    return str(py)


def _uvicorn_cmd(name: str, d: Path, port: int, app: str, order: tuple[str, ...]) -> list[str]:
    py = _venv_python(name, d, order)
    return [py, "-u", "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(port)]


@dataclass
class ComponentSpec:
    name: str
    label: str
    dir: Path
    port: int
    health_path: str
    health_ok: Callable[[object], bool]
    uses_gpu: bool
    can_unload: bool
    unload_path: Optional[str]
    reload_path: Optional[str]
    startup_timeout_s: int
    # build_command(dir) と env(dir, port) はエンジンごとに差し替える
    build_command: Callable[[Path], list] = None
    env: Callable[[Path, int], dict] = lambda d, p: {}
    extra_env: dict = field(default_factory=dict)   # studio.toml の env
    vram_need_mib: int = 0                          # 1 回の生成に要る VRAM の目安(同居できるかの判断に使う)
    vram_budget_gb: Optional[float] = None          # share のときの VRAM の利用枠の上書き(studio.toml の vram_budget_gb)
    budget_default: Optional[Callable[[int], Optional[float]]] = None   # 総 VRAM(MiB)から share の既定の利用枠(GiB)を決める(無ければ default_budget_gb)。H3 は標準の構成で 31GiB 以上
    start_note: Callable[[], Optional[str]] = lambda: None   # 起動のときに操作の行へ出す知らせ(H3: 標準の構成を選んだのに 4bit が無く、最高画質で起動する、など)
    budget_note: Callable[[int], Optional[str]] = lambda mib: None   # share で起動するとき、利用枠(MiB)が構成に要る量より小さければ知らせる(H3: 高画質(48GB)・最高画質(高速))
    budget_env: Callable[[int], dict] = lambda mib: {}   # share で起動するとき、利用枠(MiB)を環境変数にして渡す(exclusive では使わない)
    # 外付けに置いたエンジンの置き場所の環境変数(studio/storage.py engine_env)。引数は「毎回読む重みを作業場から流すか」。
    # scheduler が起動のときに extra_env として渡す(procman が studio.local.toml の env を後に重ねるので、書いた値が勝つ)
    storage_env: Callable[[bool], dict] = lambda streaming: {}

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def health_url(self) -> str:
        return self.base_url + self.health_path


# ---- エンジンごとの起動コマンド ----

def _h3_command(d: Path, port: int) -> list:
    return _uvicorn_cmd("h3", d, port, "app:app", ("venv", ".venv"))


def _h3image_command(d: Path, port: int) -> list:
    return _uvicorn_cmd("h3image", d, port, "app.main:app", (".venv", "venv"))


def _ace_command(d: Path) -> list:
    _require_dir("ace", d)
    script = "run_api_server_fast.bat" if _is_win() else "run_api_server_fast.sh"
    if not (d / script).is_file():
        raise ComponentNotInstalled("ace", f"{d} に {script} がありません。setup を実行するか、studio.local.toml で dir を指定してください。")
    return ["cmd", "/c", script] if _is_win() else ["bash", script]


SDCPP_MODELS = {"diffusion_models": (".gguf", ".safetensors"), "text_encoders": (".gguf", ".safetensors"), "vae": (".safetensors",)}


def sdcpp_model_files(d: Path) -> dict:
    """components/sdcpp/models の中の FLUX 3 の部品(diffusion_models / text_encoders / vae に 1 つずつ)。無い種類は None。"""
    out = {}
    for sub, exts in SDCPP_MODELS.items():
        files = sorted(p for p in (d / "models" / sub).glob("*") if p.suffix.lower() in exts) if (d / "models" / sub).is_dir() else []
        out[sub] = files[0] if files else None
    return out


def sdcpp_max_vram_gib(total_mib: Optional[int], budget_mib: Optional[int] = None) -> int:
    """sd-server の --max-vram(GiB)。利用枠(share)があればそれ、無ければ総 VRAM − 1.5GiB。下限 4(それ未満は流す単位が増えるだけで遅い)。"""
    mib = budget_mib if budget_mib else (total_mib - 1536 if total_mib else 6 * 1024)
    return max(4, int(mib // 1024))


def _sdcpp_command(d: Path, port: int, max_vram_gib: int) -> list:
    """stable-diffusion.cpp の sd-server(docs/LITE.md)。実行ファイルは bin/、無ければ自前ビルドの src/build/bin/。
    モデルは起動時に決め打ち(recipe の自動判定に頼らない)。使わないときの重みの解放は --weight-residency-ttl。"""
    _require_dir("sdcpp", d)
    exe = "sd-server.exe" if _is_win() else "sd-server"
    path = _find_first([d / "bin" / exe, d / "src" / "build" / "bin" / exe, d / "src" / "build" / "bin" / "Release" / exe])
    if path is None:
        raise ComponentNotInstalled("sdcpp", f"{d} に {exe} がありません(bin/ か src/build/bin/)。setup --lite を実行してください。")
    files = sdcpp_model_files(d)
    missing = [sub for sub, p in files.items() if p is None]
    if missing:
        raise ComponentNotInstalled("sdcpp", f"{d}/models に {', '.join(missing)} の重みがありません。setup --lite を実行してください。")
    return [str(path), "--listen-ip", "127.0.0.1", "--listen-port", str(port), "--model-dir", str(d / "models"),
            "--diffusion-model", str(files["diffusion_models"]), "--llm", str(files["text_encoders"]), "--vae", str(files["vae"]),
            "--max-vram", str(max_vram_gib), "--weight-residency-ttl", "600", "--cfg-scale", "1.0", "--flow-shift", "16"]


def acecpp_model_files(d: Path) -> dict:
    """components/acecpp/models の GGUF を種類ごとに(名前の規則は acestep.cpp の registry と同じ)。"""
    files = sorted(d.glob("models/*.gguf")) if (d / "models").is_dir() else []
    name = lambda p: p.name.lower()
    return {"lm": [p for p in files if "5hz-lm" in name(p)], "embedding": [p for p in files if "embedding" in name(p)],
            "dit": [p for p in files if "acestep-v15" in name(p) and "lm" not in name(p)], "vae": [p for p in files if name(p).startswith("vae")]}


def _acecpp_command(d: Path, port: int, keep_loaded: bool) -> list:
    """acestep.cpp の ace-server(docs/LITE.md)。実行ファイルは bin/、無ければ自前ビルドの src/build/。
    既定は使う部品だけ GPU に置く(VRAM 5.6GB)。keep_loaded は全部置いたまま(速いが VRAM 11GB)。"""
    _require_dir("acecpp", d)
    exe = "ace-server.exe" if _is_win() else "ace-server"
    path = _find_first([d / "bin" / exe, d / "src" / "build" / exe, d / "src" / "build" / "Release" / exe])
    if path is None:
        raise ComponentNotInstalled("acecpp", f"{d} に {exe} がありません(bin/ か src/build/)。setup --lite を実行してください。")
    missing = [k for k, v in acecpp_model_files(d).items() if not v]
    if missing:
        raise ComponentNotInstalled("acecpp", f"{d}/models に {', '.join(missing)} の GGUF がありません。setup --lite を実行してください。")
    cmd = [str(path), "--models", str(d / "models"), "--host", "127.0.0.1", "--port", str(port)]
    return cmd + (["--keep-loaded"] if keep_loaded else [])


def acemusic_model_files(d: Path) -> dict:
    """components/acemusic/models の GGUF を種類ごとに(ACE-Music-V1-Flash-<種類>-<量子化>.gguf)。"""
    files = sorted(d.glob("models/*.gguf")) if (d / "models").is_dir() else []
    return {kind: [p for p in files if f"-{kind}-" in p.name.lower()] for kind in ("lm", "dit", "decoder")}


def acemusic_vram_flags(mib: Optional[int]) -> list:
    """am-server の VRAM の節約。10GiB 未満は --low-vram(一度に 1 つのモデルだけ載せる。開発機の実測で 6.5GB → 3.2GB、180 秒の曲が 26 → 31 秒)、
    6GiB 未満は音声デコーダもタイルに分ける(2.3GB)。分からなければ節約する側。"""
    if mib and mib >= 10 * 1024:
        return []
    return ["--low-vram"] + (["--vae-chunk", "64", "--vae-overlap", "16"] if mib and mib < 6 * 1024 else [])


def _acemusic_command(d: Path, port: int, vram_mib: Optional[int]) -> list:
    """acemusic.cpp の am-server。実行ファイルは bin/(Windows の配布)、無ければ自前ビルドの src/build/。モデルは起動時に決める 1 組。"""
    _require_dir("acemusic", d)
    exe = "am-server.exe" if _is_win() else "am-server"
    path = _find_first([d / "bin" / exe, d / "src" / "build" / exe, d / "src" / "build" / "Release" / exe])
    if path is None:
        raise ComponentNotInstalled("acemusic", f"{d} に {exe} がありません(bin/ か src/build/)。setup --only acemusic を実行してください。")
    files = acemusic_model_files(d)
    missing = [k for k, v in files.items() if not v]
    if missing:
        raise ComponentNotInstalled("acemusic", f"{d}/models に {', '.join(missing)} の GGUF がありません。setup --only acemusic を実行してください。")
    return [str(path), "--host", "127.0.0.1", "--port", str(port), "--lm", str(files["lm"][0]), "--dit", str(files["dit"][0]),
            "--decoder", str(files["decoder"][0])] + acemusic_vram_flags(vram_mib)


def _aivis_command(d: Path, port: int) -> list:
    _require_dir("aivis", d)
    exe, sub = ("run.exe", "Windows-x64") if _is_win() else ("run", "Linux-x64")
    path = _find_first([d / exe, d / sub / exe])
    if path is None:
        raise ComponentNotInstalled(
            "aivis", f"{d} に {exe} がありません(配布版が必要です)。setup を実行するか、studio.local.toml で配布版のフォルダを dir に指定してください。")
    return [str(path), "--host", "127.0.0.1", "--port", str(port)]   # --use_gpu は付けない(CPU で動かす)


LOW_VRAM_MIB = 10 * 1024


def ace_gpu_env(total_mib: Optional[int]) -> dict:
    """VRAM が 10GiB 未満(8GB のカード)のときだけ、実機で確かめた ACE-Step の省メモリ設定を足す。

    それ以上は何も指定しない(ACE の起動スクリプトが 12gb / 16gb のプロファイルを自動で選ぶ)。
    """
    if total_mib is None or total_mib >= LOW_VRAM_MIB:
        return {}
    return {"ACESTEP_GPU_PROFILE": "12gb", "ACESTEP_LM_OFFLOAD_TO_CPU": "1", "ACESTEP_RESIDENT_COMPONENTS": "none",
            "ACESTEP_VAE_DECODE_CHUNK_SIZE": "128", "ACESTEP_QUANTIZATION": "int8_weight_only"}


H3_REF_SHORT_EDGE_LOW_VRAM = "768"
H3_REF_SHORT_EDGE_WINDOWS = "1024"
REF_EDGE_MAX_MIB = 14 * 1024          # これ未満(8GB・12GB のカード)は、OS を問わず参照画像を短辺 768 で読む
H3_16GB_MIN_MIB = 18 * 1024           # 20〜24GB 級(Colab L4 22.5GiB / RTX 4090 24GB など)の exclusive 起動向け
H3_16GB_MAX_MIB = 28 * 1024           # 32GB 級(RTX 5090 等)は H3 側の自動判定(32gb)に任せる


def h3_gpu_env(total_mib: Optional[int], plat: str = None) -> dict:
    """参照画像を読む大きさ(H3_REF_IMAGE_SHORT_EDGE)と、20〜24GB 級での H3_PROFILE。

    - H3_REF_IMAGE_SHORT_EDGE: VRAM 14GiB 未満は 768。それ以上は、Windows だけ 1024(Linux はエンジンの既定 2048)。
      エンジンの既定は短辺 2048 で、参照画像をそこまで拡大してからテキストエンコーダの視覚部分に通す。Windows では、その注意の
      計算が 1 回で約 6.9GB を確保し、参照モード(MV・ショート動画のシーン、参照から)が CUDA out of memory になった(2026-11-26 の実機:
      RTX 4060 8GB 「Tried to allocate 6.87 GiB … 6.88 GiB allowed」、RTX 3060 12GB、RTX 4060 Ti 16GB)。Linux では同じ条件
      (16GB の Windows 相当の上限、16gb 級)でも最大 7GB で通り、A4000 16GB・RTX PRO 6000 も既定のまま MV が通っているので、
      Windows 版の PyTorch の注意の計算(省メモリの経路が無い)によると見ている。拡大の量の 2 乗で効くので、1024 なら約 1/16。
      768 は RTX 4060 Laptop 8GB(Windows)で MV を通した値。
    - H3_PROFILE=16gb: 18GiB 以上 28GiB 未満(Colab L4 22.5GiB や 24GB 単騎カード)の exclusive モード向け。
      H3 本体の自動判定は 10 進 20GB 以上で 32gb 級(32B テキストエンコーダ、約 17GB)を選ぶため、setup の prepare_lowvram.py が用意した
      ClipProj(16gb 級)と食い違い、追加で 67GB の 32B TE 取得や Ref2VA での VRAM 不足が起きる。share モードの 24GiB 枠と同じく 16gb 級を指定する。
      studio.local.toml の [components.h3.env] に書いた値はこれより優先される。
    """
    env: dict = {}
    if total_mib is not None and total_mib < REF_EDGE_MAX_MIB:
        env["H3_REF_IMAGE_SHORT_EDGE"] = H3_REF_SHORT_EDGE_LOW_VRAM
    elif (plat or sys.platform) == "win32":
        env["H3_REF_IMAGE_SHORT_EDGE"] = H3_REF_SHORT_EDGE_WINDOWS
    if total_mib is not None and H3_16GB_MIN_MIB <= total_mib < H3_16GB_MAX_MIB:
        env["H3_PROFILE"] = "16gb"
    return env


# ---- share のときの VRAM の利用枠 ----

# H3 の H3_PROFILE が受ける級(GiB)。利用枠以下の最大の級を使う。H3 自身の自動選択(カードの総 VRAM で 32gb 級 ≥ 20GB、48gb 級 ≥ 40GB)より
# 控えめなのは意図どおり(2026-11-26 の実測。docs/SPEC.md):
# - 32gb 級は 32B のテキストエンコーダ(約 17GB)を載せたまま参照画像を読むので、24GiB・30GiB の枠では参照画像 3 枚の ref2va が VRAM 不足(16gb 級は 11GB で通る)
# - 48gb 級は turbo をリクエストごとに巻く級で、スタジオは turbo を送らないので 30 ステップになり、32gb 級(turbo の 4 ステップ)の 2〜4 倍遅い
H3_PROFILES = (96, 80, 48, 32, 16, 8)
H3_OVERHEAD_GIB = 0.75     # H3 が PyTorch の割り当ての外で使う VRAM(CUDA のコンテキストなど)。H3_VRAM_LIMIT_GB は割り当ての上限なので、利用枠からこの分を引く
GIB_IN_GB = 1024 ** 3 / 1e9     # 1GiB = 約 1.074GB(H3_VRAM_LIMIT_GB は 10 進の GB)


def default_budget_gb(name: str, total_mib: int) -> Optional[float]:
    """share のときの、エンジンごとの既定の利用枠(GiB)。総 VRAM T に対して H3 = min(T×0.5, 48)、H3-Image = min(T×0.35, 31)、ACE = 14。CPU のエンジンは None。"""
    total_gb = total_mib / 1024
    return {"h3": min(total_gb * 0.5, 48), "h3image": min(total_gb * 0.35, 31), "ace": 14}.get(name)


def h3_limit_gb(budget_gb: float) -> float:
    """利用枠(GiB)から、H3 に渡す H3_VRAM_LIMIT_GB(PyTorch の割り当ての上限。H3 は 10 進の GB として読む)。
    以前は GiB の数字をそのまま渡していて、24GiB の利用枠が 22.35GiB の上限になっていた。"""
    return max(0.5, budget_gb - H3_OVERHEAD_GIB) * GIB_IN_GB


def h3_profile(budget_gb: float) -> str:
    """利用枠(GiB)以下の最大の級(96gb / 80gb / 48gb / 32gb / 16gb / 8gb)。8GiB に満たなければ最小の 8gb。
    既定の利用枠では 40〜48GB のカード = 16gb、80〜96GB = 32gb(96GB の 47.8GiB も 48 に届かないので 32gb。上の理由でそれでよい)。"""
    return f"{next((g for g in H3_PROFILES if g <= budget_gb), H3_PROFILES[-1])}gb"


def h3_budget_env(budget_mib: int) -> dict:
    gb = budget_mib / 1024
    return {"H3_PROFILE": h3_profile(gb), "H3_VRAM_LIMIT_GB": f"{h3_limit_gb(gb):.2f}"}


def h3image_budget_env(budget_mib: int) -> dict:
    return {"H3IMG_VRAM_GB": str(int(budget_mib // 1024))}      # 整数の GiB(切り捨て。利用枠を超えない)


def ace_budget_env(budget_mib: int) -> dict:
    """ACE のプロファイルは、利用枠が 14GiB 以上なら 16gb、それ未満は 12gb。10GiB 未満は 8GB のカード向けの省メモリ設定(ace_gpu_env)も足す。"""
    return {"ACESTEP_GPU_PROFILE": "16gb" if budget_mib >= 14 * 1024 else "12gb", **ace_gpu_env(budget_mib)}


def get_spec(name: str, cfg: Settings = None) -> ComponentSpec:
    """設定(dir / port / env)を反映した ComponentSpec を返す。"""
    cfg = cfg or default_settings
    d = cfg.component_dir(name)
    extra = storage.explicit_env(name, cfg)      # 書いた env。倉庫の中を指す置き場所(setup が共有させた TE)だけは storage_env が読み替える

    def make(label, default_port, **kw):
        port = cfg.component_port(name, default_port)
        spec = ComponentSpec(name=name, label=label, dir=d, port=port, extra_env=extra, vram_budget_gb=cfg.component_budget_gb(name), **kw)
        spec.storage_env = lambda streaming: storage.engine_env(name, cfg, streaming)
        return spec

    if name == "h3":
        spec = make("MiniMax-H3(動画・静止画)", 8611, health_path="/api/status", health_ok=lambda j: True,
                    uses_gpu=True, can_unload=True, unload_path="/api/admin/unload", reload_path="/api/admin/reload", vram_need_mib=12000,
                    startup_timeout_s=900)
        spec.build_command = lambda dd: _h3_command(dd, spec.port)
        # 構成(標準の構成 / 高画質(48GB)/ 最高画質(高速)/ 最高画質)と画の傾向(H3_TURBO_LORA_FILE)は設定から(studio/h3config.py。総 VRAM 28GiB 以上・ライト版でないときだけ)。
        # 設定は保存のたびに cfg に反映されるので、起動のたびに読む。[components.h3.env] に書いた値は、起動のとき後から重なって勝つ
        spec.budget_env = lambda mib: h3config.budget_env(h3_budget_env(mib), cfg, smi_mib("total"), mib)
        spec.budget_default = lambda total: h3config.default_budget_gib(cfg, total, default_budget_gb("h3", total))
        spec.start_note = lambda: h3config.resolve(cfg, smi_mib("total"))["warning"]
        spec.budget_note = lambda mib: h3config.budget_warning(cfg, smi_mib("total"), "share", mib / 1024)
        # エンジンの内蔵 LLM は使わず、管理役の LLM(llama-server)を使う
        spec.env = lambda dd, p: {"H3_LLM_LOCAL": "0", "H3_LLM_URL": f"http://127.0.0.1:{cfg.llm_port}",
                                      "PYTORCH_CUDA_ALLOC_CONF": os.environ.get("PYTORCH_CUDA_ALLOC_CONF") or "expandable_segments:True",
                                      **h3_gpu_env(smi_mib("total")), **h3config.resolve(cfg, smi_mib("total"))["env"]}
    elif name == "h3image":
        spec = make("MiniMax-H3-Image(画像)", 8633, health_path="/api/health", health_ok=lambda j: True,
                    uses_gpu=True, can_unload=True, unload_path="/api/admin/unload", reload_path="/api/admin/load", vram_need_mib=13500,
                    startup_timeout_s=900)
        spec.build_command = lambda dd: _h3image_command(dd, spec.port)
        spec.budget_env = h3image_budget_env
        spec.env = lambda dd, p: {"H3IMG_LLM_BASE_URL": f"http://127.0.0.1:{cfg.llm_port}/v1", "H3IMG_LLM_MODEL": "gemma-4-E4B",
                                      "PYTORCH_CUDA_ALLOC_CONF": os.environ.get("PYTORCH_CUDA_ALLOC_CONF") or "expandable_segments:True",
                                      # 既定のステップ数(studio/h3imgcache.py DEFAULT_STEPS = 6)。[components.h3image.env] の H3IMG_STEPS が優先
                                      "H3IMG_STEPS": str(h3imgcache.default_steps(os.environ))}
    elif name == "ace":
        spec = make("ACE-Step(音楽)", 8001, health_path="/health",
                    health_ok=lambda j: bool(isinstance(j, dict) and (j.get("data") or {}).get("models_initialized")),
                    uses_gpu=True, can_unload=False, unload_path=None, reload_path=None, startup_timeout_s=1200, vram_need_mib=14000)
        spec.build_command = _ace_command
        spec.budget_env = ace_budget_env
        spec.env = lambda dd, p: {"ACESTEP_API_HOST": "127.0.0.1", "ACESTEP_API_PORT": str(p), **ace_gpu_env(smi_mib("total"))}
    elif name == "sdcpp":
        # ライト版の画像(docs/LITE.md): stable-diffusion.cpp + FLUX 3 Klein の GGUF。GPU に載せたままにせず、使わないと 600 秒で重みを返す
        spec = make("FLUX 3 Klein(画像、ライト版)", 8643, health_path="/sdcpp/v1/capabilities", health_ok=lambda j: isinstance(j, dict),
                    uses_gpu=True, can_unload=False, unload_path=None, reload_path=None, vram_need_mib=7000, startup_timeout_s=300)
        spec.build_command = lambda dd: _sdcpp_command(dd, spec.port, sdcpp_max_vram_gib(smi_mib("total"), getattr(spec, "_budget_mib", None)))
        spec.budget_env = lambda mib: setattr(spec, "_budget_mib", mib) or {}     # share の利用枠は環境変数ではなく --max-vram に渡す
    elif name == "acecpp":
        # ライト版の音楽(docs/LITE.md): acestep.cpp + ACE-Step 1.5 の GGUF。VRAM 16GB 以上なら全部載せたまま(--keep-loaded)
        spec = make("ACE-Step(音楽、ライト版 acestep.cpp)", 8653, health_path="/health",
                    health_ok=lambda j: isinstance(j, dict) and j.get("status") == "ok",
                    uses_gpu=True, can_unload=False, unload_path=None, reload_path=None, vram_need_mib=6000, startup_timeout_s=300)
        spec.build_command = lambda dd: _acecpp_command(dd, spec.port, (getattr(spec, "_budget_mib", None) or smi_mib("total") or 0) >= 15 * 1024)
        spec.budget_env = lambda mib: setattr(spec, "_budget_mib", mib) or {}
    elif name == "acemusic":
        # 任意の音楽エンジン: acemusic.cpp + ACE Music v1 Flash の GGUF。降ろす口は無い(切り替えのときは止める)。重みは最初の曲で読み込む
        spec = make("ACE Music v1 Flash(音楽、acemusic.cpp)", 8663, health_path="/health", health_ok=lambda j: True,
                    uses_gpu=True, can_unload=False, unload_path=None, reload_path=None,
                    vram_need_mib=7000 if (smi_mib("total") or 0) >= 10 * 1024 else 3500, startup_timeout_s=300)
        spec.build_command = lambda dd: _acemusic_command(dd, spec.port, getattr(spec, "_budget_mib", None) or smi_mib("total"))
        spec.budget_env = lambda mib: setattr(spec, "_budget_mib", mib) or {}
    elif name == "aivis":
        spec = make("AivisSpeech(音声合成)", 10101, health_path="/version", health_ok=lambda j: True,
                    uses_gpu=False, can_unload=False, unload_path=None, reload_path=None, startup_timeout_s=180)
        spec.build_command = lambda dd: _aivis_command(dd, spec.port)
    elif name == "agent":
        # 制作エージェント(YUZU Creator Agent)。v2.5.0 からコードは creator_agent/ に同梱、管理役の仮想環境で別プロセスとして動く。CPU だけ。
        # /api/ は専用のヘッダが要るので、健康確認は画面(/)で見る。設定(outputs/agent/config.toml)は起動のたびに管理役が書く([agent] で上書き)
        d = agent_code_dir(cfg)
        spec = make("YUZU Creator Agent(制作エージェント)", 8710, health_path="/", health_ok=lambda j: True,
                    uses_gpu=False, can_unload=False, unload_path=None, reload_path=None, startup_timeout_s=120)
        spec.build_command = lambda dd: _agent_command(cfg)
        spec.env = lambda dd, p: {"YUZU_AGENT_CONFIG": str(agent_config_path(cfg)), "PYTHONPATH": str(agent_code_dir(cfg))}
    else:
        raise KeyError(f"未知のエンジン: {name}")
    return spec


def all_specs(cfg: Settings = None) -> dict:
    cfg = cfg or default_settings
    return {n: get_spec(n, cfg) for n in cfg.component_names() if n in ("h3", "h3image", "ace", "aivis", "sdcpp", "acecpp", "acemusic", "agent")}


AGENT_DATA_SUB = "outputs/agent"       # 会話・プレビュー・設定の置き場所(管理役の outputs の下)


def agent_code_dir(cfg: Settings = None) -> Path:
    return Path((cfg or default_settings).root) / "creator_agent"


def agent_config_path(cfg: Settings = None) -> Path:
    return Path((cfg or default_settings).root) / AGENT_DATA_SUB / "config.toml"


def agent_installed(cfg: Settings = None) -> bool:
    """制作エージェントを使う設定か([components.agent] enabled = true。setup の質問か setup --agent が書く)。コードは同梱なので、それだけ。"""
    cfg = cfg or default_settings
    return "agent" in cfg.component_names() and (agent_code_dir(cfg) / "yuzu_agent" / "__main__.py").is_file()


def agent_tools_mode(cfg: Settings) -> str:
    """LLM に出すツールの数。いま選んでいる LLM で決める(規則は agent_llm.tools_mode: [agent] tools が full / core ならそれ、auto なら
    同梱 26B A4B → 全部、他の同梱(縮退)→ 制作に要る 26 個(2026-12-03 の実測: 43 個だと E4B は create_music_video を本文に書くだけで呼ばない)、API → 登録の値)。"""
    return agent_llm.tools_mode(cfg)


def _toml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'" if "\\" in str(v) else '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'


def agent_config_text(cfg: Settings) -> str:
    """制作エージェントの config.toml(起動のたびに管理役が書く。手で直しても次の起動で上書きされる: 上書きは studio.local.toml の [agent])。"""
    a = cfg.agent
    root = str(Path(cfg.root).resolve())
    data = str((Path(cfg.root) / AGENT_DATA_SUB).resolve())
    lines = ["# 管理役(YUZU Creator Studio)が起動のたびに書く設定。直すなら studio.local.toml の [agent](docs/USAGE.md)。", "",
             "[llm]", 'provider = "studio"', f"tools = {_toml(agent_tools_mode(cfg))}",
             f"thinking = {_toml(a['thinking'])}", f"vision_trust = {_toml(a['vision_trust'])}", f"stream = {_toml(bool(a['stream']))}",
             f"context_tokens = {int(a['context_tokens'] or 0)}", f"timeout_seconds = {int(a['timeout_seconds'])}",
             f"max_tokens = {int(a['max_tokens'])}", f"retry_max_tokens = {int(a['retry_max_tokens'])}"]
    # provider は常に studio: 接続先・モデル・鍵は、エージェントが毎回管理役(POST /api/agent/llm/ensure)に聞く(選んだ LLM は管理役が持つ)
    lines += ["", "[studio]", f"root = {_toml(root)}", f"url = {_toml(f'http://127.0.0.1:{cfg.port}')}", "",
              "[app]", f"port = {cfg.component_port('agent', 8710)}", f"data_dir = {_toml(data)}", f"auto_approve = {_toml(bool(a['auto_approve']))}", ""]
    return "\n".join(lines)


def write_agent_config(cfg: Settings) -> Path:
    p = agent_config_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(agent_config_text(cfg), encoding="utf-8")
    return p


def _agent_command(cfg: Settings) -> list:
    code = agent_code_dir(cfg) / "yuzu_agent" / "__main__.py"
    if not code.is_file():
        raise ComponentNotInstalled("agent", f"{code.parent} がありません(creator_agent/ は管理役に同梱。git pull で取り直してください)。")
    try:
        import mcp, jsonschema  # noqa: F401  管理役の仮想環境に要る(requirements.txt。古い環境なら setup --no-models で入る)
    except ImportError as e:
        raise ComponentNotInstalled("agent", f"管理役の Python 環境に {e.name} がありません。setup --no-models を実行してください。")
    write_agent_config(cfg)
    return [sys.executable, "-m", "yuzu_agent"]
