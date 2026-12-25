# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ライト版の setup(docs/LITE.md)。scripts/setup.py から呼ばれる。

- 判定: VRAM 16GB 未満・CPU メモリ 30GB 未満・ディスクの空き(28GiB 以上の GPU は 110GB、未満・不明は 165GB)未満のどれかならライト版をすすめる(`recommend`)。
- 入れるもの: sdcpp(stable-diffusion.cpp + FLUX 3 Klein の GGUF)、acecpp(acestep.cpp + ACE-Step 1.5 の GGUF)、
  h3(エンジンと venv、小物、Kijai の W4A8 → キャッシュ、unsloth の fp16 VAE → diffusers 形式)。
  読み上げ・同梱 LLM・MV の道具は今までの手順(setup.py)で入れる。
- 終わりに: 目印 LITE、studio.local.toml の [edition] と [components.h3.env] H3_PROFILE = "lite"。
C++ のエンジンは Linux ではソースからビルドする(cmake と CUDA が要る)。Windows のビルド済みは未対応(要: 配布物)。
setup.py の道具(say / ask_yes / run_step / Step / download / git_clone / write_local_env)は `tools` で受け取る(循環 import を避ける)。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import edition, h3cache
from .config import Settings

LITE_VRAM_BELOW_GIB = 16.0
LITE_RAM_BELOW_GIB = 30.0
# ディスクの空きがこれ未満ならライト版を勧める。フル版の setup が求める空き(scripts/setup.py の NEED_DISK_*)に合わせる:
# 総 VRAM 28GiB 以上は動画を 4bit だけにする既定なので 4bit だけの NEED_DISK_4BIT_GIB(110。旧 145 は --no-ref の値)。
# 28GiB 未満(と GPU 不明)は int8 の流れで 165(NEED_DISK_GIB)要るので、110 では足りないのにフル版を勧めてしまう。
LITE_DISK_BELOW_GIB = 110.0
LITE_DISK_BELOW_INT8_GIB = 165.0
LITE_4BIT_VRAM_GIB = 28.0
NEED_DISK_GIB, NEED_DISK_NO_REF_GIB = 64, 51        # ライト版に要るディスク(入れ終わった後の約 61 / 48 + 最初の起動でエンジンが作るデコーダの int8 の約 2.3。変換の一時領域は山を越えない)

HF = "https://huggingface.co"
SDCPP_URL = "https://github.com/leejet/stable-diffusion.cpp.git"
ACECPP_URL = "https://github.com/ServeurpersoCom/acestep.cpp.git"


@dataclass(frozen=True)
class Download:
    repo: str
    file: str
    revision: str
    sha256: str
    dest: str                 # 部品のフォルダからの相対


# 2026-11-30 に確かめた revision と sha256(docs/LITE.md、minimax-h3/docs/w4a8-file-streaming-20261130.md)
SDCPP_FILES = (
    Download("unsloth/flux-3-image-klein-GGUF", "flux-3-image-klein-Q4_K_M.gguf", "12ef13ce92", "", "models/diffusion_models/flux-3-image-klein-Q4_K_M.gguf"),
    Download("Qwen/Qwen3-VL-4B-Instruct-GGUF", "Qwen3VL-4B-Instruct-Q4_K_M.gguf", "1cd86afb9a", "", "models/text_encoders/Qwen3VL-4B-Instruct-Q4_K_M.gguf"),
    Download("unsloth/flux-3-image-klein-FP8", "vae/diffusion_pytorch_model.safetensors", "affde32464",
             "d64f3a68e1cc4f9f4e29b6e0da38a0204fe9a49f2d4053f0ec1fa1ca02f9c4b5", "models/vae/flux3-vae.safetensors"),
)
ACECPP_FILES = tuple(Download("Serveurperso/ACE-Step-1.5-GGUF", f, "666ac70204440867d8c01ba4b119cc79c95b370a", sha, "models/" + f) for f, sha in (
    ("acestep-v15-turbo-Q4_K_M.gguf", "55b4d8514850f3d0f82536f37e99673aaf48df802b5ae5b153eea32a2e2daa5e"),
    ("acestep-5Hz-lm-0.6B-Q8_0.gguf", "bdaf9e292d4470f31c19cafeaca1b74936a114667e3a85e5d33b65247e9908ec"),
    ("Qwen3-Embedding-0.6B-Q8_0.gguf", "972f23255e46adfe744a0eb9a0039f3c63988f65753b0968d776e8b27168c321"),
    ("vae-BF16.gguf", "0599862ac5d15cd308e1d2e368373aea6c02e25ebd1737ad4a4562a0901b0ef8"),
))
KIJAI_REV = "43680538b2fc75274b1852b41b1e9cc7956b5dfb"
H3_BASE = Download("Kijai/MiniMax-H3-experimental", "minimax_h3_fl2va_pruned_w4a8_mixed.safetensors", KIJAI_REV,
                   "01aa7b92c007c599890461c325f9b7e3c96fb06c36f242f95b62f7f20e538dec", "models/kijai/minimax_h3_fl2va_pruned_w4a8_mixed.safetensors")
H3_REF = Download("Kijai/MiniMax-H3-experimental", "minimax_h3_ref2va_pruned_w4a8_mixed.safetensors", KIJAI_REV,
                  "de2c6c29c4ee702b45e48e40daae3834aeee58ab681c732d9152589a87c89910", "models/kijai/minimax_h3_ref2va_pruned_w4a8_mixed.safetensors")
H3_VAE = Download("unsloth/MiniMax-H3-GGUF", "vae/minimax_h3_video_vae_fp16.safetensors", "babc040eff0084465460ead58fdb8ec44296f8dd",
                  "7c1f131492e7eddacaac9069a61b81bdd39de5cc96561e677c5eab1cdce5e522", "models/unsloth/minimax_h3_video_vae_fp16.safetensors")
# H3 の小物(HF キャッシュに。fp32 の映像 VAE(10.4GB)は取らない: fp16 版を unsloth から変換して使う)
H3_SMALL = {
    "MiniMaxAI/MiniMax-H3": ["*.json", "audio_vae/*", "scheduler/*", "audio_scheduler/*", "tokenizer/*", "processor/*",
                             "text_encoder/*.json", "transformer/config.json", "transformer/*.index.json", "vae/config.json"],
    "multimodalart/MiniMax-H3-Pruned": ["transformer_ref/config.json", "transformer_ref/modeling_minimax_h3_pruned.py",
                                        "transformer_ref/adaln_affine.safetensors", "transformer_ref/diffusion_pytorch_model.safetensors.index.json"],
    "Qwen/Qwen3-VL-4B-Instruct": None,
    "NicoLab28/ClipProj-MiniMax-H3": ["mmh3-4b-ClipProj.safetensors"],
    "lightx2v/Minimax-h3-Turbo": ["minimax_h3_fl2v_turbo_4step_v1.0_768p_bf16.safetensors", "minimax_h3_ref2v_turbo_4step_v1.0_768p_bf16.safetensors"],
}
# 標準の構成の 4bit だけの新規の流れが先に取る MiniMaxAI の小物(prepare_lowvram.py の SMALL_PATTERNS から、fp32 の映像 VAE の
# vae/* を除き vae/config.json だけにしたもの = ライト版の H3_SMALL と同じ)。映像 VAE は fp16 版(models/vae_fp16)を使うので、
# 公式の fp32(約 10.4GB)と、その fp16 の写し(models/prequant/vae_decoder_fp16、約 4.6GiB)は作らない。
H3_4BIT_SMALL_REPO = "MiniMaxAI/MiniMax-H3"
H3_4BIT_SMALL_PATTERNS = H3_SMALL[H3_4BIT_SMALL_REPO]
# フル版の標準の構成(H3_PROFILE=w4a8)に先に取っておく小物(エンジンが使うときに取るものを、setup で先に: 回線の切れ目が見えるように)。
# 32B のテキストエンコーダ(約 67GB)は、今の setup も取らない(エンジンが最初の起動で取る)ので、ここにも入れない。
# 4B + 投影のテキストエンコーダ(H3_TE_PROJ)は w4a8 の級では使わないので取らない
H3_STANDARD_LORAS = ("minimax_h3_ref2v_turbo_8step_v1.0_768p_bf16.safetensors",       # くっきり(既定)
                     "minimax_h3_ref2v_turbo_4step_v1.0_768p_bf16.safetensors",        # やわらか
                     "minimax_h3_fl2v_turbo_4step_v1.0_768p_bf16.safetensors")         # 文章から動画・最初と最後の画
H3_STANDARD_EXTRAS = {
    "multimodalart/MiniMax-H3-Pruned": H3_SMALL["multimodalart/MiniMax-H3-Pruned"],
    "lightx2v/Minimax-h3-Turbo": list(H3_STANDARD_LORAS),
}
H3_4BIT_NEED_GB = 25                  # 4bit の 2 つ(変換後)。取得は約 24GB(変換の途中は元と合わせて約 37GB)

# Windows のビルド済み(2026-11-30 に確認)。zip / wheel から exe と dll を bin/ に取り出す。
#   stable-diffusion.cpp: 上流のリリース(開発機で試した b3319c0 と同じ)。CUDA 12 のランタイム(cudart / cublas)は別の zip
#   acestep.cpp: 作者の配布(GitHub にリリースが無い。版の印が無いので、取得した日付を source.txt に残す)。CUDA 13 の cuBLAS を
#   要求するので NVIDIA の PyPI の wheel(zip)から dll を取り出す。ドライバが CUDA 13 に満たない PC では ggml-vulkan.dll に落ちる
SDCPP_WIN_TAG = "master-1158-b3319c0"
SDCPP_WIN_ZIPS = (
    f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{SDCPP_WIN_TAG}/sd-master-{SDCPP_WIN_TAG.split('-')[-1]}-bin-win-cuda12-x64.zip",
    f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{SDCPP_WIN_TAG}/cudart-sd-bin-win-cu12-x64.zip",
)
ACECPP_WIN_BASE = "https://www.serveurperso.com/temp/acestep.cpp-win64/build/Release/"
ACECPP_WIN_FILES = ("ace-server.exe", "ggml.dll", "ggml-base.dll", "ggml-cuda.dll", "ggml-vulkan.dll", "ggml-cpu-x64.dll", "ggml-cpu-sse42.dll",
                    "ggml-cpu-sandybridge.dll", "ggml-cpu-haswell.dll", "ggml-cpu-skylakex.dll", "ggml-cpu-cannonlake.dll",
                    "ggml-cpu-cascadelake.dll", "ggml-cpu-icelake.dll", "ggml-cpu-alderlake.dll")
CUDA13_WHEELS = (
    "https://files.pythonhosted.org/packages/12/39/e1b1b4adb8b171894d9a89035df0596d448cf73dc403802d24dbe30cc0be/nvidia_cublas-13.10.0.20-py3-none-win_amd64.whl",
    "https://files.pythonhosted.org/packages/35/99/e07dd9565d2e0317c1a62ff39ae9fc0542c048f74bcfc777c8be97710347/nvidia_cuda_runtime-13.5.37-py3-none-win_amd64.whl",
)
FLUX_LICENSE_NOTE = (
    "FLUX 3 Klein の重みは Black Forest Labs の FLUX Kommunity License です(配布元が unsloth でもライセンスは同じ)。\n"
    "  非商用は可。年商 500 万ドル未満なら生成物の商用利用も可。モデルの再配布や商用の fine-tune は別。\n"
    "  原文: https://huggingface.co/black-forest-labs/flux-3-image-klein")


def recommend(vram_mib: Optional[int], ram_gib: Optional[float], free_gib: Optional[float]) -> tuple:
    """("lite"|"full", 理由)。分からない値は見ない。"""
    reasons = []
    if vram_mib is not None and vram_mib / 1024 < LITE_VRAM_BELOW_GIB:
        reasons.append(f"VRAM {vram_mib / 1024:.1f}GB")
    if ram_gib is not None and ram_gib < LITE_RAM_BELOW_GIB:
        reasons.append(f"CPU メモリ {ram_gib:.0f}GB")
    disk_below = LITE_DISK_BELOW_GIB if (vram_mib is not None and vram_mib / 1024 >= LITE_4BIT_VRAM_GIB) else LITE_DISK_BELOW_INT8_GIB
    if free_gib is not None and free_gib < disk_below:
        reasons.append(f"ディスクの空き {free_gib:.0f}GB")
    if reasons:
        return "lite", "、".join(reasons)
    return "full", "VRAM・CPU メモリ・ディスクに余裕がある"


def hf_url(d: Download) -> str:
    return f"{HF}/{d.repo}/resolve/{d.revision}/{d.file}"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(64 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_toml_section(path: Path, section: str, entries: dict) -> None:
    """studio.local.toml の [section] に entries を書く(節が無ければ足す。同じキーは置き換える)。"""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    head = f"[{section}]"
    bare = [re.sub(r"\s*#.*$", "", ln).strip() for ln in lines]

    def fmt(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return str(v)
        return "'" + str(v).replace("'", "''") + "'"
    if head in bare:
        i = bare.index(head)
        j = next((k for k in range(i + 1, len(lines)) if bare[k].startswith("[")), len(lines))
        body = [ln for ln in lines[i + 1:j] if not any(re.match(rf"\s*{re.escape(k)}\s*=", ln) for k in entries)]
        lines = lines[:i + 1] + [f"{k} = {fmt(v)}" for k, v in entries.items()] + body + lines[j:]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [head] + [f"{k} = {fmt(v)}" for k, v in entries.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def extract_binaries(archive: Path, bin_dir: Path, suffixes=(".exe", ".dll"), keep=None) -> list:
    """zip(wheel も zip)の中の exe / dll をフォルダ構造を捨てて bin_dir に取り出す。keep があればその名前だけ。取り出した名前を返す。"""
    import zipfile

    bin_dir.mkdir(parents=True, exist_ok=True)
    names = []
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            leaf = Path(info.filename).name
            if info.is_dir() or not leaf.lower().endswith(tuple(suffixes)) or (keep and leaf not in keep):
                continue
            with z.open(info) as src, open(bin_dir / leaf, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            names.append(leaf)
    return names


def install_windows_binaries(name: str, d: Path, tools) -> None:
    """Windows: ビルド済みを取得して bin/ に置く(sdcpp は上流の zip 2 つ、acecpp は作者の配布 + CUDA 13 の dll)。"""
    bin_dir, tmp = d / "bin", d / "download"
    tmp.mkdir(parents=True, exist_ok=True)
    if name == "sdcpp":
        for url in SDCPP_WIN_ZIPS:
            archive = tmp / url.rsplit("/", 1)[1]
            if not archive.is_file():
                tools.say(f"  取得: {url}")
                tools.download(url, archive)
            got = extract_binaries(archive, bin_dir)
            tools.say(f"  {archive.name}: {len(got)} 個の exe / dll を bin/ へ")
        (d / "bin" / "source.txt").write_text(f"stable-diffusion.cpp {SDCPP_WIN_TAG} (upstream release)\n", encoding="utf-8")
    else:
        for leaf in ACECPP_WIN_FILES:
            dest = bin_dir / leaf
            if not dest.is_file():
                tools.download(ACECPP_WIN_BASE + leaf, dest)
        tools.say(f"  acestep.cpp の Windows 版 {len(ACECPP_WIN_FILES)} 個を bin/ へ({ACECPP_WIN_BASE})")
        for url in CUDA13_WHEELS:
            archive = tmp / url.rsplit("/", 1)[1]
            if not archive.is_file():
                tools.say(f"  取得: CUDA 13 のランタイム {archive.name}")
                tools.download(url, archive)
            got = extract_binaries(archive, bin_dir, suffixes=(".dll",))
            tools.say(f"  {archive.name}: {len(got)} 個の dll を bin/ へ")
        import time
        (d / "bin" / "source.txt").write_text(f"acestep.cpp Windows build from {ACECPP_WIN_BASE} fetched {time.strftime('%Y-%m-%d')}\n"
                                               "CUDA 13 runtime dlls from PyPI nvidia-cublas 13.10.0.20 / nvidia-cuda-runtime 13.5.37\n", encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)


def cpp_build_steps(name: str, d: Path, url: str, targets: list, extra_cmake: list, tools) -> list:
    """Linux: git clone → cmake(CUDA)→ build。Windows: ビルド済みを取得(その場で終わる)。実行ファイルがあれば空。"""
    exe = {"sdcpp": "src/build/bin/sd-server", "acecpp": "src/build/ace-server"}[name]
    if (d / exe).is_file() or (d / "bin" / Path(exe).name).is_file() or (d / "bin" / (Path(exe).name + ".exe")).is_file():
        return []
    if sys.platform == "win32":
        install_windows_binaries(name, d, tools)
        return []
    for tool in ("git", "cmake"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{name}: {tool} が見つかりません(sudo apt install {tool})")
    nvcc = shutil.which("nvcc") or next((str(p) for p in sorted(Path("/usr/local").glob("cuda*/bin/nvcc"), reverse=True)), None)
    if nvcc is None:
        raise RuntimeError(f"{name}: CUDA の nvcc が見つかりません(CUDA Toolkit を入れるか、/usr/local/cuda*/bin/nvcc)")
    steps = []
    if not (d / "src" / "CMakeLists.txt").is_file():
        steps.append(tools.Step(f"{name}: 取得(git clone)", ["git", "clone", "--recursive", "--depth", "1", url, "src"]))
    steps.append(tools.Step(f"{name}: ビルドの設定(cmake)", ["cmake", "-S", "src", "-B", "src/build", "-DCMAKE_BUILD_TYPE=Release",
                                                            f"-DCMAKE_CUDA_COMPILER={nvcc}"] + extra_cmake))
    steps.append(tools.Step(f"{name}: ビルド(cmake --build、10 分前後)", ["cmake", "--build", "src/build", "--config", "Release", "-j", "8"]
                            + sum((["--target", t] for t in targets), [])))
    return steps


def fetch(d: Download, comp_dir: Path, tools, label: str) -> Path:
    """取得して(あれば飛ばす)、sha256 が分かっているものは確かめる。"""
    dest = comp_dir / d.dest
    if dest.is_file():
        tools.say(f"  {label}: あります({dest.name})")
        return dest
    tools.say(f"  {label}: {d.repo} の {d.file} を取得します")
    tools.download(hf_url(d), dest)
    if d.sha256:
        got = sha256_of(dest)
        if got != d.sha256:
            dest.unlink()
            raise RuntimeError(f"{label}: 取得したファイルの sha256 が合いません({got[:12]}… ≠ {d.sha256[:12]}…)。もう一度実行してください")
    return dest


def install_sdcpp(cfg: Settings, tools, accept_license: bool) -> bool:
    d = cfg.component_dir("sdcpp")
    d.mkdir(parents=True, exist_ok=True)
    tools.say("\n[sdcpp] FLUX 3 Klein(画像、stable-diffusion.cpp)")
    for step in cpp_build_steps("sdcpp", d, SDCPP_URL, ["sd-server"], ["-DSD_CUDA=ON"], tools):
        if not tools.run_step(step, d):
            return False
    if not all((d / f.dest).is_file() for f in SDCPP_FILES):
        tools.say("  " + FLUX_LICENSE_NOTE)
        if not accept_license and not tools.ask_yes("  FLUX Kommunity License に同意して、重みを取得しますか?"):
            return False
    for f, label in zip(SDCPP_FILES, ("本体(GGUF Q4_K_M、3.7GB)", "テキストエンコーダ(Qwen3-VL-4B Q4_K_M、2.5GB)", "VAE(0.3GB)")):
        fetch(f, d, tools, label)
    return True


def install_acecpp(cfg: Settings, tools) -> bool:
    d = cfg.component_dir("acecpp")
    d.mkdir(parents=True, exist_ok=True)
    tools.say("\n[acecpp] ACE-Step 1.5(音楽、acestep.cpp)")
    for step in cpp_build_steps("acecpp", d, ACECPP_URL, ["ace-server"], ["-DGGML_CUDA=ON"], tools):
        if not tools.run_step(step, d):
            return False
    for f in ACECPP_FILES:
        fetch(f, d, tools, f.file)
    return True


# ---- ACE Music v1 Flash(acemusic.cpp)。任意の音楽エンジン(setup --only acemusic)。ライト版でもフル版でも足せる ----
# 版は Windows の配布を作った印(.github/workflows/acemusic-cpp-windows.yml の DEFAULT_COMMIT)と同じにする
ACEMUSIC_URL = "https://github.com/ServeurpersoCom/acemusic.cpp.git"
ACEMUSIC_COMMIT = "33b15b042f7fd0e47765f991e8817ac7d153216d"
ACEMUSIC_WIN_ZIP = f"acemusic-cpp-windows-x64-{ACEMUSIC_COMMIT[:7]}.zip"
# Windows の配布の置き場所(作者の配布に Windows 版が無いので、このリポジトリの Actions で作ってリリースに置く。タグは版ではなくビルドの印)。
# sha256 は、隣に置いてある <zip>.sha256 と比べる(ACEMUSIC_WIN_SHA256 に値があれば、そちらが優先)。手で置いた zip は確かめない(find_acemusic_zip)
ACEMUSIC_WIN_TAG = f"acemusic-cpp-win-{ACEMUSIC_COMMIT[:7]}"
ACEMUSIC_WIN_URL = f"https://github.com/animede/h3-creator-studio/releases/download/{ACEMUSIC_WIN_TAG}/{ACEMUSIC_WIN_ZIP}"
ACEMUSIC_WIN_SHA256 = ""
ACEMUSIC_FILES = tuple(Download("Serveurperso/ACE-Music-V1-Flash-GGUF", f, "ecafd84bdfeb3335ef97736c56b1cd21bada8000", sha, "models/" + f) for f, sha in (
    ("ACE-Music-V1-Flash-lm-Q5_K_M.gguf", "c66b8259e5576e0b042c898b5fcea1476e3109a46bb484b75d599c6cf46e6803"),
    ("ACE-Music-V1-Flash-dit-Q5_K_M.gguf", "727f0f7019ae35883a17fe82d66a802d4d311035804e266b3c86e2217c590e3a"),
    ("ACE-Music-V1-Flash-decoder-F32.gguf", "1cf44fe9b25ac5c0e077fabd1a98318120237b4c59566a4c83d34cc71a700a05"),
))
ACEMUSIC_LABELS = ("LM(Q5_K_M、1.5GB)", "DiT(Q5_K_M、2.2GB)", "音声デコーダ(F32、0.7GB)")


def find_acemusic_zip(d: Path, root: Path, home: Path = None) -> Optional[Path]:
    """手で置いた Windows の配布の zip を探す(部品のフォルダ → リポジトリ直下 → ダウンロードフォルダ)。"""
    home = home or Path.home()
    for folder in (d, root, home / "Downloads"):
        if (folder / ACEMUSIC_WIN_ZIP).is_file():
            return folder / ACEMUSIC_WIN_ZIP
    return None


def fetch_acemusic_zip(tmp: Path, tools) -> Optional[Path]:
    """Windows の配布の zip を取得して sha256 を確かめる。取れない・合わないときは理由を言って None(手で置く案内に続く)。"""
    archive = tmp / ACEMUSIC_WIN_ZIP
    tools.say(f"  取得: {ACEMUSIC_WIN_URL}")
    try:
        tools.download(ACEMUSIC_WIN_URL, archive)
        want = ACEMUSIC_WIN_SHA256
        if not want:
            tools.download(ACEMUSIC_WIN_URL + ".sha256", tmp / (ACEMUSIC_WIN_ZIP + ".sha256"))
            want = ((tmp / (ACEMUSIC_WIN_ZIP + ".sha256")).read_text(encoding="utf-8", errors="replace").split() or [""])[0].lower()
    except Exception as e:  # noqa: BLE001  通信の失敗・配布がまだ無い(404)などは、どれも「手で置く」案内に続ける
        tools.say(f"  取得できませんでした: {e}")
        return None
    got = sha256_of(archive)
    if len(want) != 64 or got != want:
        archive.unlink(missing_ok=True)
        tools.say(f"  取得した {ACEMUSIC_WIN_ZIP} の sha256 が合いません({got[:12]}… ≠ {want[:12]}…)。もう一度実行してください")
        return None
    return archive


def install_acemusic_windows(d: Path, root: Path, acecpp_bin: Path, tools) -> bool:
    """Windows: 配布の zip から exe / dll を bin/ へ。CUDA 13 の cuBLAS は、ライト版の音楽(acecpp)が持っていればそこから写し、無ければ取得する。"""
    bin_dir, tmp = d / "bin", d / "download"
    if not (bin_dir / "am-server.exe").is_file():
        archive = find_acemusic_zip(d, root)
        if archive is None and ACEMUSIC_WIN_URL:
            archive = fetch_acemusic_zip(tmp, tools)
        if archive is None:
            tools.say(f"  Windows 版の実行ファイル({ACEMUSIC_WIN_ZIP})がありません。配布元から取得して {d} に置き、もう一度実行してください")
            shutil.rmtree(tmp, ignore_errors=True)
            return False
        got = extract_binaries(archive, bin_dir)
        tools.say(f"  {archive.name}: {len(got)} 個の exe / dll を bin/ へ")
        if "am-server.exe" not in got:
            tools.say(f"  {archive.name} に am-server.exe がありません")
            return False
        (bin_dir / "source.txt").write_text(f"acemusic.cpp {ACEMUSIC_COMMIT} Windows build from {archive.name}\n", encoding="utf-8")
    if not (bin_dir / "cublas64_13.dll").is_file():
        have = sorted(acecpp_bin.glob("*_13.dll")) if acecpp_bin.is_dir() else []
        if any(p.name == "cublas64_13.dll" for p in have):
            for p in have:
                shutil.copy2(p, bin_dir / p.name)
            tools.say(f"  CUDA 13 のランタイム {len(have)} 個を {acecpp_bin} から写しました")
        else:
            for url in CUDA13_WHEELS:
                archive = tmp / url.rsplit("/", 1)[1]
                tools.say(f"  取得: CUDA 13 のランタイム {archive.name}")
                tools.download(url, archive)
                got = extract_binaries(archive, bin_dir, suffixes=(".dll",))
                tools.say(f"  {archive.name}: {len(got)} 個の dll を bin/ へ")
    shutil.rmtree(tmp, ignore_errors=True)
    return True


def acemusic_build_steps(d: Path, tools) -> list:
    """Linux: 版を決めて取り込み → cmake(CUDA)→ am-server だけビルド。実行ファイルがあれば空。"""
    if (d / "src" / "build" / "am-server").is_file() or (d / "bin" / "am-server").is_file():
        return []
    for tool in ("git", "cmake"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"acemusic: {tool} が見つかりません(sudo apt install {tool})")
    nvcc = shutil.which("nvcc") or next((str(p) for p in sorted(Path("/usr/local").glob("cuda*/bin/nvcc"), reverse=True)), None)
    if nvcc is None:
        raise RuntimeError("acemusic: CUDA の nvcc が見つかりません(CUDA Toolkit を入れるか、/usr/local/cuda*/bin/nvcc)")
    steps = []
    if not (d / "src" / "CMakeLists.txt").is_file():
        steps.append(tools.Step("acemusic: 取得(git clone)", ["git", "clone", ACEMUSIC_URL, "src"]))
    steps.append(tools.Step("acemusic: 版を合わせる", ["git", "checkout", "--quiet", ACEMUSIC_COMMIT], cwd="src"))
    steps.append(tools.Step("acemusic: ggml を取り込む", ["git", "submodule", "update", "--init", "--recursive"], cwd="src"))
    steps.append(tools.Step("acemusic: ビルドの設定(cmake)", ["cmake", "-S", "src", "-B", "src/build", "-DCMAKE_BUILD_TYPE=Release",
                                                              f"-DCMAKE_CUDA_COMPILER={nvcc}", "-DGGML_CUDA=ON"]))
    steps.append(tools.Step("acemusic: ビルド(cmake --build、15 分前後)", ["cmake", "--build", "src/build", "--config", "Release", "-j", "8",
                                                                          "--target", "am-server"]))
    return steps


def install_acemusic(cfg: Settings, tools, accept_license: bool) -> bool:
    """acemusic.cpp の am-server と ACE Music v1 Flash の GGUF(約 4.4GB)を components/acemusic に入れる。重みは利用条件への同意のあとで取得する。"""
    import time
    from . import acemusic_license as lic

    d = cfg.component_dir("acemusic")
    d.mkdir(parents=True, exist_ok=True)
    tools.say("\n[acemusic] ACE Music v1 Flash(音楽、acemusic.cpp)")
    if not all((d / f.dest).is_file() for f in ACEMUSIC_FILES) or not (d / lic.ACCEPT_FILE).is_file():
        tools.say("  " + lic.SUMMARY.replace("\n", "\n  "))
        if not accept_license and not tools.ask_yes("  ACE Music v1 Flash Community License に同意して、重みを取得しますか?"):
            tools.say("  同意が無いので入れません(--accept-acemusic-license を付けると聞きません)")
            return False
        (d / lic.ACCEPT_FILE).write_text(f"ACE Music v1 Flash Community License accepted {time.strftime('%Y-%m-%d')}\n{lic.LICENSE_URL}\n", encoding="utf-8")
    if sys.platform == "win32":
        if not install_acemusic_windows(d, Path(cfg.root), cfg.component_dir("acecpp") / "bin", tools):
            return False
    else:
        for step in acemusic_build_steps(d, tools):
            if not tools.run_step(step, d):
                return False
    for f, label in zip(ACEMUSIC_FILES, ACEMUSIC_LABELS):
        fetch(f, d, tools, label)
    return True


def h3_python(d: Path) -> str:
    return str(d / ("venv\\Scripts\\python.exe" if sys.platform == "win32" else "venv/bin/python"))


def install_w4a8_caches(d: Path, py: str, prequant: Path, tools, want_ref: bool = True, step_env: dict = None) -> bool:
    """Kijai の W4A8(H3_BASE・H3_REF)を取って scripts/convert_kijai_w4a8.py で prequant/transformer_{base,ref}_pruned_ck_w4a8 に変換し、
    元を消す(できているものは飛ばす)。ライト版と、フル版の標準の構成(install_h3_4bit)が使う。prequant は変換先の置き場所
    (外付けの倉庫に置いたときは倉庫の中)、step_env は変換の手順に足す環境変数。"""
    for dl, cache in ((H3_BASE, "transformer_base_pruned_ck_w4a8"),) + (((H3_REF, "transformer_ref_pruned_ck_w4a8"),) if want_ref else ()):
        out = prequant / cache / "pruned_ck_w4a8_state.safetensors"
        if out.is_file() and (out.parent / "config.json").is_file():       # 変換は state → config.json の順に書く(間で落ちたら作り直す。変換は上書きする)
            tools.say(f"  {cache}: あります")
            continue
        src = fetch(dl, d, tools, f"{cache} の元(Kijai の W4A8、{dl.file})")
        argv = [py, "scripts/convert_kijai_w4a8.py", "--src", str(src), "--dst", str(out.parent),
                "--source-revision", dl.revision, "--sha256"]
        step = tools.Step(f"h3: {cache} に変換(scripts/convert_kijai_w4a8.py)", argv, env=dict(step_env)) if step_env \
            else tools.Step(f"h3: {cache} に変換(scripts/convert_kijai_w4a8.py)", argv)
        if not tools.run_step(step, d):
            return False
        src.unlink(missing_ok=True)
    return True


def install_fp16_vae(d: Path, py: str, tools, step_env: dict = None) -> bool:
    """映像 VAE の fp16(unsloth の 5.2GB)を取って scripts/convert_comfy_vae_fp16.py で models/vae_fp16 に diffusers 形式へ変換する
    (できていれば飛ばす)。元(models/unsloth)は呼ぶ側が消す。エンジンは models/vae_fp16 があれば H3_VIDEO_VAE_DIR で読む(core/profile.py の
    _fp16_vae_env)。ライト版(install_h3_lite)と、フル版の標準の構成だけの新規(install_h3_4bit)が使う。step_env は変換の手順に足す環境変数。"""
    vae_out = d / "models" / "vae_fp16" / "diffusion_pytorch_model.safetensors"
    if vae_out.is_file() and (vae_out.parent / "config.json").is_file():     # state → config.json の順に書くので、config も要る(無ければ作り直す。変換は上書きする)
        tools.say("  映像 VAE(fp16): あります")
        return True
    src = fetch(H3_VAE, d, tools, "映像 VAE(unsloth の fp16、5.2GB)")
    argv = [py, "scripts/convert_comfy_vae_fp16.py", "--src", str(src), "--dst", str(vae_out.parent),
            "--source-revision", H3_VAE.revision, "--sha256"]
    label = "h3: 映像 VAE を diffusers 形式に変換(scripts/convert_comfy_vae_fp16.py)"
    if not tools.run_step(tools.Step(label, argv, env=dict(step_env)) if step_env else tools.Step(label, argv), d):
        return False
    src.unlink(missing_ok=True)
    return True


def h3_4bit_small_code() -> str:
    """標準の構成の 4bit だけの新規で、MiniMaxAI の小物(H3_4BIT_SMALL_PATTERNS)を HF キャッシュへ取る Python の 1 行。エンジンの venv で動かす
    (キャッシュの場所はエンジンと同じ環境変数に従う)。prepare_lowvram.py の代わり(あれは vae/* の fp32 を必ず取るので使わない)。"""
    return ("from huggingface_hub import snapshot_download; "
            f"snapshot_download({H3_4BIT_SMALL_REPO!r}, allow_patterns={list(H3_4BIT_SMALL_PATTERNS)!r})")


def install_h3_lite(cfg: Settings, tools, want_ref: bool) -> bool:
    """エンジンの venv は setup.py 側で作ってあること(component_steps("h3", models=False))。ここは重みだけ。"""
    from huggingface_hub import hf_hub_download, snapshot_download

    d = cfg.component_dir("h3")
    py = h3_python(d)
    tools.say("\n[h3] MiniMax-H3(動画)のライト版の重み")
    tools.say("  小物(設定・音声 VAE・投影テキストエンコーダ・turbo LoRA)を HF キャッシュへ")
    for repo, patterns in H3_SMALL.items():
        if patterns is None:
            snapshot_download(repo)
        elif len(patterns) == 1 and "*" not in patterns[0]:
            hf_hub_download(repo, patterns[0])
        elif all("*" not in p for p in patterns):
            for p in patterns:
                hf_hub_download(repo, p)
        else:
            snapshot_download(repo, allow_patterns=patterns)
    if not install_w4a8_caches(d, py, d / "models" / "prequant", tools, want_ref):
        return False
    if not install_fp16_vae(d, py, tools):
        return False
    shutil.rmtree(d / "models" / "kijai", ignore_errors=True)
    shutil.rmtree(d / "models" / "unsloth", ignore_errors=True)
    return True


def h3_extras_code() -> str:
    """H3_STANDARD_EXTRAS(どれも名前を決めたファイル)を HF キャッシュへ取る Python の 1 行。エンジンの venv で動かす(キャッシュの場所はエンジンと同じ環境変数に従う)。"""
    calls = [f"hf_hub_download({repo!r}, {name!r})" for repo, names in H3_STANDARD_EXTRAS.items() for name in names]
    return "from huggingface_hub import hf_hub_download; " + "; ".join(calls)


def h3_light_extras_code() -> str:
    """「軽くて速い(4bit)」(28GiB 未満のフル版。エンジンの級はライト版と同じ)が使う小物のうち、MiniMaxAI の分(h3_4bit_small_code)を除いたもの
    (刈り込み版の設定・4B + 投影のテキストエンコーダ・turbo LoRA)を HF キャッシュへ取る Python の 1 行。もうあるものは取り直さない。"""
    calls = []
    for repo, patterns in H3_SMALL.items():
        if repo == H3_4BIT_SMALL_REPO:
            continue
        calls += [f"snapshot_download({repo!r})"] if patterns is None else [f"hf_hub_download({repo!r}, {name!r})" for name in patterns]
    return "from huggingface_hub import hf_hub_download, snapshot_download; " + "; ".join(calls)


def install_h3_4bit(cfg: Settings, tools, d: Path, prequant: Path, step_env: dict = None, py: str = None, want_vae: bool = False,
                    light: bool = False) -> bool:
    """フル版の標準の構成(H3_PROFILE=w4a8)に要る 4bit の 2 つ(transformer_base_pruned_ck_w4a8 と transformer_ref_pruned_ck_w4a8)を足す。
    エンジンの venv は作ってあること(py はその python。無ければ d/venv)。int8 のキャッシュには触らない。小物(MiniMaxAI の設定など)は、
    新規のときは setup.py の準備の手順(h3_4bit_small_code。prepare_lowvram.py は使わない)が先に取る。ここは 4bit の 2 つと、
    pruned の設定・turbo LoRA(くっきり 8step、やわらか 4step、文章から動画の 4step)。
    want_vae: 映像 VAE の fp16(models/vae_fp16、install_fp16_vae)も入れる。int8 の無い(公式の fp32 の VAE を取らない)4bit だけの人に。
    int8 のある人には要らない(公式の fp32 で同じ出力になる)ので既定は False。
    light: 28GiB 未満のフル版の「軽くて速い(4bit)」。4bit の 2 つは同じで、小物だけが違う(h3_light_extras_code)。"""
    py = py or h3_python(d)
    tools.say(f"\n[h3] {'「軽くて速い(4bit)」' if light else '標準の構成の 4bit '}の重み(Kijai の W4A8 の 2 つ、約 24GB の取得)")
    if not (d / "scripts" / "convert_kijai_w4a8.py").is_file():
        tools.say("  このエンジンは古く、変換の scripts/convert_kijai_w4a8.py がありません。update(update.bat / update.sh。README の「更新(スタジオとエンジン)」)で"
                  "更新してから、setup をもう一度実行してください")
        return False
    if want_vae and not (d / "scripts" / "convert_comfy_vae_fp16.py").is_file():
        tools.say("  このエンジンは古く、映像 VAE の変換の scripts/convert_comfy_vae_fp16.py がありません。update(update.bat / update.sh。README の「更新(スタジオとエンジン)」)で"
                  "更新してから、setup をもう一度実行してください")
        return False
    if not install_w4a8_caches(d, py, prequant, tools, True, step_env):
        return False
    if want_vae:
        tools.say("  映像 VAE は fp16 版(unsloth、5.2GB)を取って変換します(公式の fp32 の約 10.4GB と、その写しの約 4.6GiB は作りません)")
        if not install_fp16_vae(d, py, tools, step_env):
            return False
    step = tools.Step("h3: pruned の設定・テキストエンコーダ・turbo LoRA を取得" if light else "h3: pruned の設定と turbo LoRA を取得",
                      [py, "-c", h3_light_extras_code() if light else h3_extras_code()], env=dict(step_env or {}))
    if not tools.run_step(step, d):
        return False
    shutil.rmtree(d / "models" / "kijai", ignore_errors=True)
    if want_vae:
        shutil.rmtree(d / "models" / "unsloth", ignore_errors=True)
    return True


# ---- 高画質(48GB)の重み(刈り込み版の 8bit の MV 用モデル)。setup --h3-high48 だけが入れる(既定では入れない) ----
# multimodalart/MiniMax-H3-Pruned(Apache-2.0)の transformer_ref(bf16、約 38GB)を取り、エンジンの venv で int8dyn-convrot に量子化して
# <prequant>/transformer_ref_pruned_int8convrot に保存し(約 20GB。scripts/h3_high48_build.py。エンジンがキャッシュを作るときと同じ処理)、
# 取った bf16 のシャードは消す(エンジンはキャッシュから読むとき、設定・コード・adaln の小さいファイルだけを見る = pruned_snapshot_dir(weights=False))。
HIGH48_REPO = "multimodalart/MiniMax-H3-Pruned"
HIGH48_HF_GB = 38                    # 取得(bf16 のシャード)
HIGH48_CACHE_GB = 20                 # 変換後のキャッシュ
HIGH48_RAM_GB = 45                   # bf16 を CPU に載せる(エンジンの初回ロードと同じ下限。空き)
HIGH48_MARGIN_GB = 2
HIGH48_SHARD_GLOB = "diffusion_pytorch_model-*.safetensors"      # 消す分(小さい config.json・modeling_minimax_h3_pruned.py・adaln_affine.safetensors・index.json は残す)
HIGH48_FETCH_MARK = h3cache.HIGH48_CACHE + ".fetched-by-setup"      # <prequant> に置く印: bf16 のシャードを、この手順が取得した(= 消してよい)
HIGH48_BUILD_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "h3_high48_build.py"


def high48_fetch_code() -> str:
    """transformer_ref/* を HF キャッシュへ取る Python の 1 行(エンジンの venv で動かす。キャッシュの場所はエンジンと同じ環境変数に従う)。"""
    return f"from huggingface_hub import snapshot_download; snapshot_download({HIGH48_REPO!r}, allow_patterns=['transformer_ref/*'])"


def high48_shards(env: dict = None) -> list:
    """HF キャッシュにある bf16 のシャード(消してよい分。名前で列挙する)。"""
    hub = h3cache.hf_hub_cache({**os.environ, **(env or {})})
    return sorted(p for p in hub.glob(f"models--{HIGH48_REPO.replace('/', '--')}/snapshots/*/transformer_ref/{HIGH48_SHARD_GLOB}")
                  if p.is_file() or p.is_symlink())


def _nearest_dir(path: Path) -> Path:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def free_gb(path: Path) -> float:
    """path(まだ無ければ、いちばん近い上のフォルダ)のあるディスクの空き(GB、10 進)。"""
    return shutil.disk_usage(_nearest_dir(path)).free / 1e9


def same_filesystem(a: Path, b: Path) -> bool:
    try:
        return os.stat(_nearest_dir(a)).st_dev == os.stat(_nearest_dir(b)).st_dev
    except OSError:
        return False


def avail_ram_gb() -> Optional[float]:
    """空きメモリ(GB、10 進)。読めなければ None。"""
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


def high48_resources_problem(hub: Path, prequant: Path, free_fn=None, ram_fn=None, same_fn=None) -> Optional[str]:
    """高画質(48GB)の重みを作るのに、空きディスク(HF のキャッシュに約 38GB、prequant に約 20GB。同じディスクなら合計)と空きメモリ(45GB)が
    足りないときの理由。足りれば None。"""
    free_fn, ram_fn, same_fn = free_fn or free_gb, ram_fn or avail_ram_gb, same_fn or same_filesystem
    need_hf, need_pq = HIGH48_HF_GB + HIGH48_MARGIN_GB, HIGH48_CACHE_GB + HIGH48_MARGIN_GB
    if same_fn(hub, prequant):
        have = free_fn(hub)
        if have < need_hf + need_pq:
            return (f"ディスクの空きが足りません({have:.0f}GB。取得の約 {HIGH48_HF_GB}GB と変換後の約 {HIGH48_CACHE_GB}GB で、"
                    f"合わせて {need_hf + need_pq}GB 要ります。取得した分は変換のあとで消します)")
    else:
        for label, path, need in (("HF のキャッシュ", hub, need_hf), ("量子化キャッシュの置き場所", prequant, need_pq)):
            have = free_fn(path)
            if have < need:
                return f"{label}のディスクの空きが足りません({have:.0f}GB。{need}GB 要ります)"
    ram = ram_fn()
    if ram is not None and ram < HIGH48_RAM_GB:
        return f"空きメモリが足りません({ram:.0f}GB。bf16 の約 40GB を CPU に載せるので、{HIGH48_RAM_GB}GB 以上要ります)"
    return None


def remove_high48_shards(env: dict, tools) -> int:
    """取得した bf16 のシャードを、1 つずつ名前を挙げて消す(symlink とその先の実体。小さいファイルは残す)。消せなかった数を返す。"""
    failed = 0
    for p in high48_shards(env):
        real = Path(os.path.realpath(p))
        ok = True
        for q in (p, real):
            try:
                q.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                ok = False
        if ok:
            tools.say(f"  消しました: {p.name}")
        else:
            failed += 1
            tools.say(f"  消せませんでした: {p}(ほかのプログラムが開いていないか確かめて、手で消してください)")
    return failed


def install_h3_high48(cfg: Settings, tools, d: Path, prequant: Path, step_env: dict = None, py: str = None,
                      free_fn=None, ram_fn=None, same_fn=None, keep_source: bool = False) -> bool:
    """フル版の高画質(48GB)の重み(刈り込み版の 8bit。<prequant>/transformer_ref_pruned_int8convrot)を足す。エンジンの venv は作ってあること
    (py はその python)。標準の構成の 4bit(先に要る)には触らない。手順: できていれば飛ばす → ディスク・メモリを確かめる → transformer_ref/* を取得
    (HF のキャッシュ) → scripts/h3_high48_build.py で量子化(GPU)→ 取得した bf16 のシャードを 1 つずつ消す(keep_source なら残す)。
    消すのは、この手順が取得したシャードだけ(取得の前に無かったときに <prequant> へ印 HIGH48_FETCH_MARK を置き、印があるときだけ消す)。
    前からあったシャード(自分で取った人・エンジンに作らせた人のもの)は、黙って消さずに残して知らせる。
    free_fn / ram_fn / same_fn は確かめる道具(テストで差し替える)。"""
    py = py or h3_python(d)
    env = dict(step_env or {})
    cache = Path(prequant) / h3cache.HIGH48_CACHE
    mark = Path(prequant) / HIGH48_FETCH_MARK

    def finish_source() -> None:
        """取得した bf16 のシャードの後始末: この手順が取得したもの(印がある)は消し、前からあったものは残して知らせる。"""
        left = high48_shards(env)
        if keep_source or not left:
            if not left and mark.is_file():
                mark.unlink()
            return
        if not mark.is_file():
            tools.say(f"  刈り込み版の bf16 のシャード {len(left)} 個(約 {HIGH48_HF_GB}GB)は、前からあったので残します(要らなければ手で消せます): {left[0].parent}")
            return
        if remove_high48_shards(env, tools) == 0:
            mark.unlink()

    tools.say("\n[h3] 高画質(48GB)の重み(刈り込み版の 8bit の MV 用モデル。約 38GB を取得して変換、残るのは約 20GB)")
    if all((cache / name).is_file() for name in h3cache.HIGH48_FILES):
        tools.say(f"  {h3cache.HIGH48_CACHE}: あります")
        finish_source()
        return True
    if not (d / "core" / "pruned.py").is_file() or not HIGH48_BUILD_SCRIPT.is_file():
        tools.say("  このエンジンは古く(core/pruned.py がありません)、高画質(48GB)の重みを作れません。update(update.bat / update.sh。README の「更新(スタジオとエンジン)」)で"
                  "更新してから、setup をもう一度実行してください")
        return False
    hub = h3cache.hf_hub_cache({**os.environ, **env})
    problem = high48_resources_problem(hub, Path(prequant), free_fn, ram_fn, same_fn)
    if problem:
        tools.say(f"  {problem}。高画質(48GB)の重みは作りません")
        return False
    if not high48_shards(env) and not mark.is_file():
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text("setup --h3-high48 が取得した bf16 のシャードの印(変換のあとでシャードと一緒に消えます)\n", encoding="utf-8")
    fetch_step = tools.Step(f"h3: 刈り込み版の bf16 の重みを取得({HIGH48_REPO} の transformer_ref、約 {HIGH48_HF_GB}GB)",
                            [py, "-c", high48_fetch_code()], env=dict(env))
    if not tools.run_step(fetch_step, d):
        return False
    build_step = tools.Step("h3: 8bit に量子化してキャッシュに保存(scripts/h3_high48_build.py。GPU を使います)",
                            [py, str(HIGH48_BUILD_SCRIPT), "--out", str(prequant)], env=dict(env))
    if not tools.run_step(build_step, d):
        return False
    if not all((cache / name).is_file() for name in h3cache.HIGH48_FILES):
        tools.say(f"  変換は終わりましたが、{cache} が揃っていません。取得した bf16 は消さずに残します")
        return False
    finish_source()
    tools.say("  高画質(48GB)の重みを足しました。画面のエンジンの欄 → 「H3 の構成」で選べます")
    return True


def finish(cfg: Settings, local_toml: Path, tools) -> None:
    """ライト版の印: 目印ファイル、[edition]、動画のエンジンの級。フル版へ戻すのは finish_full。"""
    edition.set_marker(Path(cfg.root), True)
    write_toml_section(local_toml, "edition", {"lite": True, "image": "sdcpp", "music": "acecpp"})
    tools.write_local_env(local_toml, "h3", "H3_PROFILE", "lite")
    tools.say("\nライト版として設定しました(LITE の目印、studio.local.toml の [edition] と [components.h3.env] H3_PROFILE = 'lite')。"
              "\nフル版に上げるには: setup --only h3image,ace(画像・音楽を替える。取得 約 140GB、残るのは約 47GB。動画はライト版の構成のまま)か、"
              "setup --full(動画もフル版の構成に戻す。入っているエンジンと重みはそのまま使い、無いものを取得します)。"
              "LITE の目印と、ここで書いた [edition] を外し、名前が「YUZU Creator Studio」に戻ります。")


def _toml_bare(line: str) -> str:
    return re.sub(r"\s*#.*$", "", line).strip()


def _toml_section_range(lines: list, section: str) -> Optional[tuple]:
    """節 [section] の中身の行の範囲(見出しの次の行, 次の節の見出しの行)。節が無ければ None。"""
    bare = [_toml_bare(ln) for ln in lines]
    head = f"[{section}]"
    if head not in bare:
        return None
    i = bare.index(head)
    j = next((k for k in range(i + 1, len(lines)) if bare[k].startswith("[")), len(lines))
    return i + 1, j


def _toml_literal(raw: str) -> str:
    """key = '...' の右辺を、コメントと引用符を外した文字列にする(比較用)。"""
    v = re.sub(r"\s+#.*$", "", raw).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v


def toml_section_get(path: Path, section: str, key: str) -> Optional[str]:
    """studio.local.toml の [section] の key の値(引用符とコメントを外したもの)。ファイル・節・キーが無ければ None。"""
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    rng = _toml_section_range(lines, section)
    if rng is None:
        return None
    for ln in lines[rng[0]:rng[1]]:
        m = re.match(rf"\s*{re.escape(key)}\s*=(.*)$", ln)
        if m:
            return _toml_literal(m.group(1))
    return None


def remove_toml_key(path: Path, section: str, key: str, only_if: Optional[tuple] = None) -> bool:
    """studio.local.toml の [section] から key の行を消す(write_toml_section と同じ行単位。コメントとほかの行はそのまま)。
    only_if があれば、値がその中のどれかのときだけ。消したら True。"""
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    rng = _toml_section_range(lines, section)
    if rng is None:
        return False
    keep, removed = [], False
    for k, ln in enumerate(lines):
        m = re.match(rf"\s*{re.escape(key)}\s*=(.*)$", ln) if rng[0] <= k < rng[1] else None
        if m and (only_if is None or _toml_literal(m.group(1)) in only_if):
            removed = True
            continue
        keep.append(ln)
    if removed:
        path.write_text("\n".join(keep) + "\n", encoding="utf-8")
    return removed


def finish_full(cfg: Settings, local_toml: Path, tools, h3: bool = True) -> list:
    """finish が書いたライト版の印を外してフル版へ戻す(エンジンと重みには触らない)。外したものの説明を返す(何も無ければ空)。
    LITE の目印を消し、[edition] の lite を false に、image / music は finish の値(sdcpp / acecpp)のときだけ消し、
    [components.h3.env] の H3_PROFILE は 'lite' のときだけ消す(利用者が自分で書いた別の値は残す)。
    h3=False なら H3_PROFILE は残す(画像・音楽だけを足した実行。動画のエンジンのフル版の重みを確かめていないので、ライト版の構成のまま動かす)。"""
    done = []
    if edition.marker_path(cfg).exists():
        edition.set_marker(Path(cfg.root), False)
        done.append("LITE の目印")
    if str(toml_section_get(local_toml, "edition", "lite") or "").strip().lower() in ("1", "true", "yes", "on"):
        write_toml_section(local_toml, "edition", {"lite": False})
        done.append("[edition] lite を false に")
    for key, value in (("image", "sdcpp"), ("music", "acecpp")):
        if remove_toml_key(local_toml, "edition", key, (value,)):
            done.append(f"[edition] {key} = '{value}'")
    kept = False
    if h3:
        if remove_toml_key(local_toml, "components.h3.env", "H3_PROFILE", ("lite",)):
            done.append("[components.h3.env] H3_PROFILE = 'lite'")
    else:
        kept = toml_section_get(local_toml, "components.h3.env", "H3_PROFILE") == "lite"
    if done:
        tools.say("\nフル版に戻しました(外したもの: " + "、".join(done) + ")。画像は h3image、音楽は ace を使い、名前が「YUZU Creator Studio」に戻ります。")
    if kept:
        tools.say("動画のエンジン(MiniMax-H3)は、ライト版の構成(H3_PROFILE = 'lite')のままです。動画もフル版の構成に戻すなら setup --full")
    return done
