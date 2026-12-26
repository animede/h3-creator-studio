# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""RelayVSR(https://github.com/kopperx/RelayVSR、Apache-2.0。scripts/relayvsr/ に推論のコードを同梱)で動画を 2 倍に拡大する(映像だけ。
音声は呼び出し側の ffmpeg が元の動画から付ける)。

管理役(studio/upscale.py の run_relayvsr)と導入(scripts/setup.py の setup_relayvsr)が、<tools_dir>/relayvsr/.venv の Python で子プロセスとして
動かす。管理役の venv には torch を入れないので、studio からは標準ライブラリだけで書いた studio/relayvsr.py(版・置き場所・メモリの見積もり)しか読まない。

  python upscale_relayvsr.py check   --home DIR        Triton が動き、PyTorch 標準の計算と同じ答えになるか(重みは要らない)
  python upscale_relayvsr.py fetch   --home DIR        重みを Hugging Face から取り、SHA-256 を確かめる(約 10.2GB。続きから取れる)
  python upscale_relayvsr.py prepare --home DIR        重みを 8bit にして 1 つのファイルにまとめ、元の約 10GB を消す
  python upscale_relayvsr.py run     --home DIR --input 入力.mp4 --output 出力.mp4 [--strength 0.6]

run: モデルは 4 倍で作るので、GPU の上で 2 倍に縮め、ただの引き伸ばし(バイキュービック)と strength の割合で混ぜて書く。
VRAM と RAM の小さい PC では、基準のコマのモデル(30 段)を GPU・RAM・ファイルに分けて置く(studio/relayvsr.py の plan)。
標準出力: 「progress 完了数/総数」、終わりに「info {json}」と「done」。失敗は標準エラーに理由を 1 行出して終了コード 1
(メモリ不足は「error: vram: …」「error: ram: …」。管理役が分かる言葉にする)。
"""
import argparse
import gc
import hashlib
import json
import math
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "relayvsr"))          # 同梱の refvsr_inference
sys.path.append(str(HERE.parent))                   # studio.relayvsr(標準ライブラリだけのモジュール)
from studio import relayvsr as R  # noqa: E402

T0 = time.perf_counter()
ALIGN = 64
PROGRESS_EVERY = 5
CRF, PRESET = "14", "fast"
COLOR_FIELDS = ("color_range", "colorspace", "color_trc", "color_primaries")
ROTARY_CHUNK, FFN_CHUNKS, KV_WRITE_CHUNK, KV_READ_CHUNK = 8192, 4, 4096, 8192      # 計算を小分けにする単位(結果は変わらない)


def say(text: str) -> None:
    print(text, flush=True)


def fail(reason: str) -> None:
    print(f"error: {reason}", file=sys.stderr, flush=True)
    sys.stdout.flush()
    os._exit(1)                                     # 先読みのスレッドを待たずに終わる


# ---- 確かめ・重みの用意(導入のときだけ) ----

def check(a) -> None:
    """Triton が計算の部品を組み立てられ、2 つの attention が PyTorch 標準の計算と同じ答えになるか。"""
    try:
        import torch
        import torch.nn.functional as F
        if not torch.cuda.is_available():
            fail("CUDA の GPU が見えません(NVIDIA のドライバを確かめてください)")
        import triton

        from refvsr_inference.models.flash._local_attention import local_attention
        from refvsr_inference.models.wan.spatial_attention import SpatialAttentionSpec, spatial_attention
        g = torch.Generator(device="cuda").manual_seed(0)

        def rand(*shape):
            return torch.randn(*shape, device="cuda", dtype=torch.bfloat16, generator=g)
        with torch.no_grad():
            h, w, heads, dim = 28, 48, 4, 128       # 基準のコマのモデル: 1 枚の問い合わせ × 4 枚ぶんの記憶
            spec = SpatialAttentionSpec(1, h, w, 22, 40, 4, key_frames=4, query_frame_offset=3)
            q, k, v = rand(1, h * w, heads, dim), rand(1, 4 * h * w, heads, dim), rand(1, 4 * h * w, heads, dim)
            got = spatial_attention(q, k, v, spec)
            mask = spec.mask_mod()(0, 0, torch.arange(h * w, device="cuda")[:, None], torch.arange(4 * h * w, device="cuda")[None])
            ref = F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2), attn_mask=mask).transpose(1, 2)
            errs = [(got.float() - ref.float()).abs().max().item()]
            q, k, v = rand(1, 8, h * w, 64), rand(1, 4, 3 * h * w, 64), rand(1, 4, 3 * h * w, 64)       # 間のコマのモデル
            kw = {"height": h, "width": w, "windows": ((24, 24), (48, 48), (48, 48))}
            got, ref = (local_attention(q, k, v, backend=b, **kw) for b in ("triton", "sdpa"))
            errs.append((got.float() - ref.float()).abs().max().item())
    except Exception as e:  # noqa: BLE001  組み立ての失敗・対応しない GPU など
        fail(f"この PC では RelayVSR の計算の部品を動かせません({type(e).__name__}: {' '.join(str(e).split())[:400]})")
    if max(errs) >= 0.05:
        fail(f"RelayVSR の計算の部品の答えが合いません(差 {max(errs):.3f})")
    say(f"計算の部品を確かめました(Triton {triton.__version__}、{torch.cuda.get_device_name(0)}、差 {max(errs):.4f})")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 24):
            h.update(chunk)
    return h.hexdigest()


def _report(folder: Path, total: int, stop: threading.Event) -> None:
    """取得の進みを 5 秒おきに 1 行で出す(画面の「入れる」は、最後の 1 行を進みとして見せる)。"""
    while not stop.wait(5):
        done = 0
        for f in folder.rglob("*"):
            try:
                done += f.stat().st_size if f.is_file() and f.name not in (R.Q8, R.Q8 + ".part") else 0
            except OSError:
                pass
        say(f"重みをダウンロードしています {min(done, total) / 1e9:.1f} / {total / 1e9:.1f}GB")


def fetch(a) -> None:
    folder = R.weights_dir(a.home)
    folder.mkdir(parents=True, exist_ok=True)
    want = [R.FLASH, *([] if R.q8_ready(a.home) else [R.WAN])]
    from huggingface_hub import hf_hub_download
    stop = threading.Event()
    threading.Thread(target=_report, args=(folder, sum(R.WEIGHTS[n][0] for n in want), stop), daemon=True).start()
    for name in want:
        size, digest = R.WEIGHTS[name]
        dst = folder / name
        if not (dst.is_file() and dst.stat().st_size == size):
            for i in range(3):
                try:
                    hf_hub_download(R.HF_REPO, name, revision=R.HF_REVISION, local_dir=str(folder), token=False)
                    break
                except Exception as e:  # noqa: BLE001  ネットワークの一時的な失敗は、少し待ってやり直す
                    say(f"{name} の取得が止まりました({i + 1}/3): {type(e).__name__}: {' '.join(str(e).split())[:300]}")
                    if i == 2:
                        fail(f"{name} をダウンロードできませんでした。ネットワークを確かめて、もう一度入れてください(続きから取ります)")
                    time.sleep(10)
        say(f"{name} の中身を確かめています")
        if sha256(dst) != digest:
            dst.unlink()
            fail(f"{name} の中身が公式のものと一致しません。消したので、もう一度入れてください")
    stop.set()
    shutil.rmtree(folder / ".cache", ignore_errors=True)          # 取得の途中の記録(終わったら要らない)
    shutil.rmtree(Path(a.home) / "hf", ignore_errors=True)
    say("重みがそろいました")


def _aligned(n: int) -> int:
    return (n + ALIGN - 1) // ALIGN * ALIGN


def _to_q8(src: Path, dst: Path, idx: Path) -> int:
    """wan.safetensors(bf16、約 10GB)→ wan_q8.bin(段ごとにひと続き)+ wan_q8.json。2 次元の大きな重みは出力の行ごとの最大値で int8 に、
    ほかは bf16 のまま。1 つずつ読むので、RAM は多く使わない。戻りは書いた大きさ。"""
    import torch
    from safetensors import safe_open
    part = dst.with_name(dst.name + ".part")
    try:
        with safe_open(str(src), framework="pt", device="cpu") as f, open(part, "wb") as w:
            config = json.loads(f.metadata()["config"])
            keys, n = list(f.keys()), config["num_layers"]
            groups = [[k for k in keys if k.startswith(f"blocks.{i}.")] for i in range(n)] + [[k for k in keys if not k.startswith("blocks.")]]
            index, pos = [], 0
            for g, names in enumerate(groups):
                start, items = pos, []
                for name in sorted(names):
                    x = f.get_tensor(name).to(torch.bfloat16)
                    parts = [("bf16", x)]
                    if g < n and x.ndim == 2 and x.numel() > 1_000_000:
                        c = x.to("cuda").float()
                        scale = c.abs().amax(1, keepdim=True).clamp_min(1e-9) / 127
                        parts = [("q8", (c / scale).round().clamp(-127, 127).to(torch.int8).cpu()), ("scale", scale.cpu())]
                    it = {"name": name[len(f"blocks.{g}."):] if g < n else name, "shape": list(x.shape), "kind": parts[0][0]}
                    for kind, p in parts:
                        raw = p.contiguous().view(torch.uint8).numpy().tobytes()
                        it["scale_off" if kind == "scale" else "off"] = pos - start
                        w.write(raw)
                        w.write(b"\0" * (_aligned(len(raw)) - len(raw)))
                        pos += _aligned(len(raw))
                    items.append(it)
                index.append({"off": start, "size": pos - start, "items": items})
                if g % 5 == 0:
                    say(f"重みを 8bit に縮めています {g + 1}/{len(groups)}")
        os.replace(part, dst)
        idx.write_text(json.dumps({"version": R.Q8_VERSION, "config": config, "size": pos, "groups": index}), encoding="utf-8")
    finally:
        part.unlink(missing_ok=True)
    return pos


def prepare(a) -> None:
    """8bit のファイルを作り(できていれば飛ばす)、元の約 10GB を消す。
    作るのは別の関数にする: 読んだ重みの変数が残っていると、元のファイルがメモリに割り当てられたままで、Windows では消せない(WinError 5)。"""
    folder = R.weights_dir(a.home)
    if R.q8_ready(a.home):
        say("8bit の重みは準備済みです")
    else:
        size = _to_q8(folder / R.WAN, folder / R.Q8, folder / R.Q8_INDEX)
        gc.collect()
        say(f"重みを 8bit にしました({size / R.GIB:.1f}GiB)")
    if not R.drop_source(a.home):
        say(f"元の重み(約 10GB)をまだ消せませんでした。次に拡大するときに消します: {folder / R.WAN}")


# ---- モデル ----

def view(buf, it, dev, dt):
    """段のかたまり(uint8)から 1 つの重みを取り出して、計算の型に戻す。"""
    import torch
    n = math.prod(it["shape"])
    if it["kind"] == "q8":
        q = buf[it["off"]:it["off"] + n].view(torch.int8).view(it["shape"])
        scale = buf[it["scale_off"]:it["scale_off"] + it["shape"][0] * 4].view(torch.float32).view(-1, 1)
        return q.to(dev).float().mul_(scale.to(dev)).to(dt)
    return buf[it["off"]:it["off"] + n * 2].view(torch.bfloat16).view(it["shape"]).to(dev, dt)


class HostMemory:
    """GPU へ速く運べる(固定した)RAM。torch の pin_memory は大きさを 2 のべき乗に切り上げて RAM を余分に使うので、ふつうに確保してから CUDA に
    登録する。上限(Windows は RAM の約半分)に当たったら、そこからはふつうの RAM のまま使う(遅くなるだけ)。"""

    def __init__(self):
        self.pinned = True

    def alloc(self, size: int):
        import torch
        t = torch.empty(size, dtype=torch.uint8)
        if self.pinned:
            try:
                rc = int(torch.cuda.cudart().cudaHostRegister(t.data_ptr(), size, 0))
            except Exception:  # noqa: BLE001
                rc = -1
            if rc != 0 or not t.is_pinned():
                self.pinned = False
                say("固定した RAM にできなかったので、ここからはふつうの RAM に置きます(少し遅くなります)")
        return t


class Blocks:
    """基準のコマのモデルの段の重みを、plan のとおり GPU・RAM・ファイルに置き、計算の直前に GPU へ用意する。
    ファイルから読むときは、2 つの受け皿を使って次の段を先読みする。"""

    def __init__(self, path: Path, groups: list, p: dict, dev, host: HostMemory):
        import torch
        self.path, self.groups, self.dev, self.k = str(path), groups, dev, p["gpu_blocks"]
        biggest = max(g["size"] for g in groups)
        from_file = p["weights"] == "file"
        self.staging = [host.alloc(biggest) for _ in range(2)] if from_file else [torch.empty(biggest, dtype=torch.uint8)]
        self.homes, self.ahead, self.ring = {}, {}, list(range(self.k, len(groups)))
        for i, g in enumerate(groups):
            if i < self.k:
                self.homes[i] = self.read(g, self.staging[0])[:g["size"]].to(dev)
            elif p["weights"] == "ram":
                self.homes[i] = self.read(g, host.alloc(g["size"]))
        if from_file:
            self.pool = ThreadPoolExecutor(1)
            for slot, i in enumerate(self.ring[:2]):
                self.ask(i, slot)

    def read(self, group: dict, into):
        with open(self.path, "rb", buffering=0) as f:
            f.seek(group["off"])
            mv, got = memoryview(into.numpy()), 0
            while got < group["size"]:
                r = f.readinto(mv[got:group["size"]])
                if not r:
                    raise EOFError("wan_q8.bin が短すぎます")
                got += r
        return into

    def ask(self, i: int, slot: int) -> None:
        self.ahead[i] = (self.pool.submit(self.read, self.groups[i], self.staging[slot]), slot)

    def fetch(self, i: int):
        if i in self.homes:
            b = self.homes[i]
            return b if b.is_cuda else b.to(self.dev, non_blocking=b.is_pinned())
        fut, slot = self.ahead.pop(i)
        fut.result()
        b = self.staging[slot][:self.groups[i]["size"]].to(self.dev)
        nxt = self.ring[(self.ring.index(i) + 2) % len(self.ring)]
        if nxt not in self.ahead:
            self.ask(nxt, slot)
        return b


def small_kv_cache(dev, dt, host: HostMemory):
    """WanSelfAttentionKVCache.update の代わり: 過去のコマの記憶(KV)を、トークンと頭ごとの最大値で int8 にして持つ(on_gpu なら GPU、ほかは RAM)。"""
    import torch

    def update(self, key, value, frame_index):
        if frame_index != self.next_frame:
            raise ValueError("KV cache frames must be consecutive.")
        batch, tokens, heads, dim = key.shape
        slots = self.window_size * tokens
        if self._storage is None:
            def mem(shape, dtype):
                size = math.prod(shape) * (4 if dtype == torch.float32 else 1)
                return (torch.empty(size, dtype=torch.uint8, device=dev) if self.on_gpu else host.alloc(size)).view(dtype).view(shape)
            self._storage = tuple((mem((batch, slots, heads, dim), torch.int8), mem((batch, slots, heads, 1), torch.float32)) for _ in range(2))
        at = (frame_index % self.window_size) * tokens
        for (qs, ss), x in zip(self._storage, (key, value)):
            for j in range(0, tokens, KV_WRITE_CHUNK):
                part = x[:, j:j + KV_WRITE_CHUNK].float()
                scale = part.abs().amax(-1, keepdim=True).clamp_min(1e-9) / 127
                end = at + j + part.shape[1]
                qs[:, at + j:end].copy_((part / scale).round().to(torch.int8))
                ss[:, at + j:end].copy_(scale)
        valid = min(frame_index + 1, self.window_size) * tokens
        self.next_frame += 1
        out = []
        for qs, ss in self._storage:
            o = torch.empty((batch, valid, heads, dim), dtype=dt, device=dev)
            for j in range(0, valid, KV_READ_CHUNK):
                end = min(valid, j + KV_READ_CHUNK)
                o[:, j:end] = qs[:, j:end].to(dev, non_blocking=True).float() * ss[:, j:end].to(dev, non_blocking=True)
            out.append(o)
        return tuple(out)
    return update


def build(home, dev, dt, p: dict):
    """2 つのモデルを読み込む → (基準のコマのモデル, 間のコマのモデル)。"""
    import torch
    from accelerate import init_empty_weights
    from refvsr_inference.models.flash.model import FlashVSRConditionNet
    from refvsr_inference.models.wan import transformer as T
    from safetensors import safe_open
    from safetensors.torch import load_file
    folder, idx = R.weights_dir(home), R.read_index(home)
    n = idx["config"]["num_layers"]
    groups, tail = idx["groups"][:n], idx["groups"][n]
    with safe_open(str(folder / R.FLASH), framework="pt", device="cpu") as f:
        flash_cfg = json.loads(f.metadata()["config"])
    variant = flash_cfg.pop("variant", "S")
    with init_empty_weights():
        wan = T.WanTransformer3DModel.from_config(idx["config"])
        wan.lq_proj = wan.build_lq_proj()
        shape = next(x["shape"] for x in tail["items"] if x["name"] == "prompt_embeds")
        wan.register_buffer("prompt_embeds", torch.empty(shape))
        flash = FlashVSRConditionNet.from_variant(variant, **flash_cfg)
    flash.load_state_dict(load_file(str(folder / R.FLASH), device="cpu"), strict=True, assign=True)
    flash = flash.to(device=dev, dtype=dt).eval().requires_grad_(False)

    host = HostMemory()
    store = Blocks(folder / R.Q8, groups, p, dev, host)
    buf = store.read(tail, torch.empty(tail["size"], dtype=torch.uint8))          # 段以外の重みは GPU に置いたまま
    res = wan.load_state_dict({it["name"]: view(buf, it, dev, dt) for it in tail["items"]}, strict=False, assign=True)
    if res.unexpected_keys or any(not k.startswith("blocks.") for k in res.missing_keys):
        raise RuntimeError(f"重みの名前が合いません: {res}")
    del buf
    wan.rope.to(dev)                                # 位置の表は重みに入っていない(計算で作る)

    for i, block in enumerate(wan.blocks):
        slots = []
        for it in groups[i]["items"]:
            mod, _, leaf = it["name"].rpartition(".")
            q = torch.nn.Parameter(torch.empty(0, device=dev, dtype=dt), requires_grad=False)
            (block.get_submodule(mod) if mod else block)._parameters[leaf] = q
            slots.append((q, it))
        left = [x for x, q in [*block.named_parameters(), *block.named_buffers()] if q.is_meta]
        if left:
            raise RuntimeError(f"重みの無い部品があります: {left[:4]}")

        def before(m, args, i=i, slots=slots):
            b = store.fetch(i)
            for q, it in slots:
                q.data = view(b, it, dev, dt)

        def after(m, args, output, slots=slots):
            for q, _ in slots:
                q.data = torch.empty(0, device=dev, dtype=dt)
        block.register_forward_pre_hook(before)
        block.register_forward_hook(after)
    wan = wan.eval().requires_grad_(False)

    T.WanSelfAttentionKVCache.update = small_kv_cache(dev, dt, host)
    create = wan.create_streaming_state

    def create_streaming_state(**kw):
        state = create(**kw)
        for i, c in enumerate(state.block_caches):
            c.on_gpu = i < p["kv_blocks"]
        return state
    wan.create_streaming_state = create_streaming_state

    # 計算を小分けにして VRAM の山を下げる(結果は変わらない)
    expand, rotary = wan._expand_streaming_conditioning, T._apply_wan_rotary
    wan._expand_streaming_conditioning = lambda *, streaming_state, batch_size, token_count: expand(
        streaming_state=streaming_state, batch_size=batch_size, token_count=1)

    def rotary_in_parts(x, emb):
        if x.shape[1] <= ROTARY_CHUNK:
            return rotary(x, emb)
        o = torch.empty_like(x)
        for j in range(0, x.shape[1], ROTARY_CHUNK):
            sl = slice(j, j + ROTARY_CHUNK)
            o[:, sl] = rotary(x[:, sl], tuple(c[:, sl] if c.shape[1] == x.shape[1] else c[sl] for c in emb))
        return o
    T._apply_wan_rotary = rotary_in_parts
    for block in wan.blocks:
        ffn = block.ffn.forward
        block.ffn.forward = lambda x, ffn=ffn: torch.cat([ffn(c) for c in x.chunk(FFN_CHUNKS, dim=1)], dim=1) if x.shape[1] > 4096 else ffn(x)
    return wan, flash


# ---- 動画の読み書き ----

def copy_color(src, dst) -> None:
    """色の解釈(範囲・色空間など)を入力から写す(写さないと再生側が別の色で解釈することがある)。"""
    for f in COLOR_FIELDS:
        v = getattr(src, f, None)
        if v is not None:
            try:
                setattr(dst, f, v)
            except (AttributeError, ValueError):
                pass


class Writer:
    """映像だけの H.264 の MP4。寸法は最初のコマで決まる(2 倍なので、いつも偶数)。"""

    def __init__(self, path: Path, rate: Fraction, color):
        import av
        self.av, self.color, self.rate, self.stream = av, color, rate, None
        self.container = av.open(str(path), mode="w", format="mp4")

    def write(self, rgb) -> None:
        if self.stream is None:
            self.stream = self.container.add_stream("libx264", rate=self.rate, options={"crf": CRF, "preset": PRESET})
            self.stream.height, self.stream.width = rgb.shape[:2]
            self.stream.pix_fmt = "yuv420p"
            copy_color(self.color, self.stream.codec_context)
        frame = self.av.VideoFrame.from_ndarray(rgb, format="rgb24")
        copy_color(self.color, frame)
        for packet in self.stream.encode(frame):
            self.container.mux(packet)

    def close(self) -> None:
        if self.stream is not None:
            for packet in self.stream.encode(None):
                self.container.mux(packet)
        self.container.close()


def read_info(path: Path) -> tuple:
    """入力の (幅, 高さ, コマ率, コマ数の見込み, 色の情報の元)。"""
    import av
    with av.open(str(path)) as c:
        if not c.streams.video:
            fail("動画からコマを読めませんでした")
        s = c.streams.video[0]
        total = s.frames or 0
        if not total and s.duration and s.time_base and s.average_rate:
            total = round(float(s.duration * s.time_base) * float(s.average_rate))
        rate = Fraction(s.average_rate if s.average_rate else 24).limit_denominator(10000)
        cc = s.codec_context
        color = argparse.Namespace(**{f: getattr(cc, f, None) for f in COLOR_FIELDS})
        return cc.width, cc.height, rate, total, color


def run(a) -> None:
    src, dst = Path(a.input), Path(a.output)
    if not src.is_file():
        fail(f"入力の動画がありません: {src}")
    if R.missing(a.home):
        fail("RelayVSR の導入が終わっていません。拡大の欄の「入れる」でもう一度入れてください")
    R.drop_source(a.home, tries=1)                  # 導入のときに消せなかった元の重みが残っていれば片づける
    try:
        import psutil
        import torch
        import torch.nn.functional as F
        from refvsr_inference.media import iter_frames
        from refvsr_inference.models.wan.sampling import WanVSRPipeline
        from refvsr_inference.runtime.streaming import CollaborativeFrameStream, InputFrame
    except ImportError as e:
        fail(f"RelayVSR の環境が壊れています({e})。拡大の欄の「入れる」でもう一度入れてください")
    if not torch.cuda.is_available():
        fail("CUDA の GPU が見えません(NVIDIA のドライバを確かめてください)")
    dev, dt = torch.device("cuda"), torch.bfloat16
    w, h, rate, total, color = read_info(src)
    free, vram = torch.cuda.mem_get_info()
    free = min(free, a.vram_cap * R.GIB) if a.vram_cap else free
    ram = psutil.virtual_memory().available
    ram = min(ram, a.ram_cap * R.GIB) if a.ram_cap else ram
    ram += min(psutil.Process().memory_info().rss, R.RAM_BASE_GIB * R.GIB)      # 見積もりの基本の量には、ここまでに読み込んだ分も入っている(二重に引かない)
    p = R.plan(R.tokens_of(w, h), free, ram, R.block_bytes(a.home), weights=a.weights)
    if not p["vram_fits"]:
        fail(f"vram: {p['vram_need_gib']} GiB needed, {free / R.GIB:.1f} GiB free")
    if not p["ram_fits"]:
        fail(f"ram: {p['ram_need_gib']} GiB needed, {ram / R.GIB:.1f} GiB free")
    # 空きを超えそうになったら、共有 GPU メモリ(極端に遅い)へあふれる前に、はっきり止める
    torch.cuda.set_per_process_memory_fraction(min(1.0, max(0.1, (free - 0.15 * R.GIB) / vram)), 0)
    say(f"plan {w}x{h} x{R.SCALE}: gpu {p['gpu_blocks']} + {p['weights']} {p['rest']}, history on gpu {p['kv_blocks']}, strength {a.strength:g}, {total} frames")
    wan, flash = build(a.home, dev, dt, p)
    pipe = WanVSRPipeline(scheduler_config={"num_train_timesteps": 1000, "shift": 5.0},
                          sampling={"execution_mode": "streaming", "num_inference_steps": 1, "timesteps": [1000], "guidance_scale": 1.0,
                                    "seed": 42, "kv_cache_window_size": wan.temporal_context_frames})
    pipe.prepare_streaming(model=wan, prompt_embeds=wan.prompt_embeds, device=dev, compute_dtype=dt)
    stream = CollaborativeFrameStream(wan_model=wan, flash_model=flash, wan_pipeline=pipe, prompt_embeds=wan.prompt_embeds,
                                      device=dev, compute_dtype=dt, window_size=16, seed=42)
    load_s, waiting, done = time.perf_counter() - T0, [], 0

    def source():
        for i, f in enumerate(iter_frames(src)):
            waiting.append(f)
            yield InputFrame(i, f)
    dst.parent.mkdir(parents=True, exist_ok=True)
    writer = Writer(dst, rate, color)
    try:
        with torch.no_grad():
            for r in stream.frames(source()):
                fine = F.avg_pool2d(r.rgb.float(), 4 // R.SCALE)
                low = waiting.pop(0)[None].to(dev).float().div(127.5).sub(1)
                plain = F.interpolate(low, scale_factor=R.SCALE, mode="bicubic", align_corners=False).clamp(-1, 1)
                img = (plain + a.strength * (fine - plain))[0].add(1).mul(127.5).round().clamp(0, 255)
                if not torch.isfinite(img).all():
                    fail("こわれた値のコマができました。GPU のドライバを新しくするか、ほかの方式で試してください")
                writer.write(img.to(torch.uint8).permute(1, 2, 0).contiguous().cpu().numpy())
                done += 1
                if done % PROGRESS_EVERY == 0:
                    say(f"progress {done}/{max(total, done)}")
    finally:
        writer.close()
    say(f"progress {done}/{done}")
    total_s = time.perf_counter() - T0
    say("info " + json.dumps({"width": w, "height": h, "frames": done, "strength": a.strength, "load_s": round(load_s, 1), "total_s": round(total_s, 1),
                              "vram_free_gib": round(free / R.GIB, 1), "ram_free_gib": round(ram / R.GIB, 1), "gpu_blocks": p["gpu_blocks"], "kv_blocks": p["kv_blocks"],
                              "weights": p["weights"], "ram_need_gib": p["ram_need_gib"],
                              "vram_peak_gib": round(torch.cuda.max_memory_reserved() / R.GIB, 1)}))
    say("done")


def main() -> None:
    ap = argparse.ArgumentParser(description="RelayVSR で動画を 2 倍に拡大する(映像だけ)")
    ap.add_argument("what", choices=("check", "fetch", "prepare", "run"))
    ap.add_argument("--input")
    ap.add_argument("--output")
    ap.add_argument("--home", required=True, help="道具の置き場所(<tools_dir>/relayvsr)")
    ap.add_argument("--strength", type=float, default=R.STRENGTH_DEFAULT, help="描き足した細部の強さ 0〜1")
    ap.add_argument("--weights", choices=("auto", "ram", "file"), default="auto", help="GPU に載らない段の重みの置き場所")
    ap.add_argument("--vram-cap", type=float, default=0, help="小さい PC の模擬: 使ってよい VRAM(GiB)")
    ap.add_argument("--ram-cap", type=float, default=0, help="小さい PC の模擬: 空いているとみなす RAM(GiB)")
    a = ap.parse_args()
    if a.what == "run" and not (a.input and a.output):
        ap.error("run には --input と --output が要ります")
    try:
        {"check": check, "fetch": fetch, "prepare": prepare, "run": run}[a.what](a)
    except Exception as e:  # noqa: BLE001
        text = " ".join(str(e).split())
        low = text.lower()
        if type(e).__name__ == "OutOfMemoryError" or "cuda out of memory" in low:
            fail(f"vram: {text[:300]}")
        if isinstance(e, MemoryError) or "not enough memory" in low or "defaultcpuallocator" in low:
            fail(f"ram: {text[:300]}")
        import traceback
        traceback.print_exc()
        fail(f"{type(e).__name__}: {text[:400]}")
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)                                     # 先読みのスレッドと CUDA の後始末を待たずに終わる


if __name__ == "__main__":
    main()
