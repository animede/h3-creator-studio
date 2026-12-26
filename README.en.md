# YUZU Creator Studio
[日本語](README.md) | **English**

(The repository is still named `h3-creator-studio`.)

**Latest: v3.8.1 (2026-12-26 JST; includes 3.8.0 from the same day)** — video upscaling (AI) has a fourth method, **RelayVSR (video only, high quality, 2×)**. Finished music videos and short videos now have an **Upscale** (拡大) button too. The production agent no longer stops with "The LLM returned an empty reply."

- **How to use RelayVSR**: press **Install** (入れる) in **Upscale** (拡大) under a finished video, or in the export fields of the Edit tab, then choose RelayVSR as the method (from the command line: `setup.bat --only upscale-relayvsr`). You can pick one of four **detail strengths**. If you don't install it, upscaling works as before.
- **Requirements**: an NVIDIA RTX 30 series or newer with 8GB of VRAM or more. It downloads about 13GB and needs up to about 24GB of disk while installing, about 12GB afterwards.
- **How long it takes**: a 5-second 768×768 clip at 2× takes about 3 min 35 s on a Windows RTX 4060 Laptop 8GB, 2 min 40 s on an RTX 3060 12GB, and 2 min on an RTX 4060 Ti 16GB. On an 8GB PC, 768×768 needs about 7.5GB of free system RAM. Sizes that don't fit are refused with the reason before anything starts.
- **Production agent** (3.8.1): when several requests reached the bundled LLM (Gemma 4 E4B / 12B) at once, together they exceeded what it can handle and all of them failed. It now answers one at a time, and a waiting chat shows "The LLM is busy: N requests are ahead. The reply starts when your turn comes."
- See [docs/USAGE.en.md](docs/USAGE.en.md#upscale-ai); measurements and what is not yet checked are in [docs/release-notes/v3.8.1.md](docs/release-notes/v3.8.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.7.0 (2026-12-25) added** — on PCs with up to roughly 20GB of VRAM, the final decode of a video takes 40-50% less time (5-16% off the total per clip). On the full edition with under 28GiB of total VRAM, you can now choose a **Light and fast (4-bit)** video model. Nothing changes on PCs with 28GiB or more.

- **Faster decode** (video engine update, no setting needed): one music-video scene from the second on (768×448, 5 s) went from 125 to 106 s on a Windows RTX 4060 Laptop 8GB, 190 to 172 s on an RTX 3060 12GB, and 102 to 94 s on an RTX 4060 Ti 16GB. The picture looks the same to the eye, but fine details change slightly even with the same seed. A file of about 2.3GB is written once at the first start.
- **Light and fast (4-bit)**: images and music stay on the full edition's engines; only video runs in the lite edition's 4-bit. With the development PC capped to act like a 16GB card, one scene went from 57.5 to 29.4 s with about the same lip sync and likeness (not yet compared on real 12GB / 16GB cards). Existing users add it with `setup.bat --only h3 --h3-4bit` (about 31GB) and switch in the engine panel. If you do nothing, it stays int8. See [docs/USAGE.en.md](docs/USAGE.en.md#choosing-the-video-model-full-edition-under-28gib-of-vram).
- On PCs that keep the weights on an external SSD, the new decode file now stays on the internal SSD. Measurements and what is not yet checked are in [docs/release-notes/v3.7.0.md](docs/release-notes/v3.7.0.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.6.1 (2026-12-25) added** — on PCs with 2 or more GPUs, setup could stop with CUDA out of memory while preparing the image engine. Fixed ([issue #4](https://github.com/animede/h3-creator-studio/issues/4), 2x RTX 5060 Ti 16GB). Nothing changes on PCs with one GPU.

- When the image engine sees two GPUs, it puts its whole text encoder (about 17GB) on the second one. The studio kept every engine on one GPU at startup, but setup did not. The model preparation in setup now runs on that same GPU (`[gpu] devices`, GPU 0 by default).
- Checked: with the two GPUs of the development PC limited to the equivalent of 16GB, the same failure before the fix and a complete load after it. Not yet checked on a real 2x 16GB PC. Details in [docs/release-notes/v3.6.1.md](docs/release-notes/v3.6.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.6.0 (2026-12-23) added** — [ACE Music](https://acemusic.ai) v1 Flash can now be added as an optional music engine. Nothing changes unless you install it.

- **Install**: `setup.bat --only acemusic` (`./setup.sh --only acemusic` on Linux). About 4.4GB of models. setup shows the main points of the ACE Music v1 Flash Community License and downloads only if you agree, then asks whether to use it in the Music tab.
- **Light**: on GPUs under 10GB it runs in a memory-saving mode; on a Windows RTX 4060 Laptop 8GB, dedicated GPU memory during music generation was about 3GB. On the development PC a 60-second song takes about 13 seconds.
- **Differences**: the model does not write lyrics, so the bundled LLM writes them in Omakase. Details has only the seed and the number of songs.
- Checked on 2026-12-23 on a Windows RTX 4060 Laptop 8GB: setup, songs (English and Japanese vocals), a lip-synced MV from such a song (34 scenes) and another song after the MV. See "ACE Music v1 Flash (optional music engine)" below and [docs/release-notes/v3.6.0.md](docs/release-notes/v3.6.0.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.5.2 (2026-12-22) added** — the automatic quality check of a music video sometimes looked only at scene 1 and left the rest unchecked with "no frames were provided" (the bundled E4B on a laptop, 1 scene out of 10). Fixed.

- When scenes are still unchecked after a verdict, the agent fetches their frames two scenes at a time, attaches them and asks for the verdicts. A scene that was not looked at still cannot be saved. It stops after two rounds in a row that save nothing (no loop).
- Checked: a test in which every scene gets a verdict, and no regression on an 8-scene music video on the development machine (all 8 scenes in 134 s). Not yet checked on the laptop. Details in [docs/release-notes/v3.5.2.md](docs/release-notes/v3.5.2.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.5.1 (2026-12-21) added** — in the production agent, "make an image and a song, then a music video with them" no longer ends after the single trial clip, or stops after making only the song with "there is no character image".

- **Continues after the trial**: when the trial of a request that includes a music video finishes, the agent starts the music video (the approval card lets you look at the trial first). With the small bundled LLM the trial was not reviewed automatically, yet the reply said "It will be reviewed automatically when finished"; that line now appears only when a review really follows.
- **Waits until both the image and the song are ready**, and **counts a missing image or song even in a music-video request** (wording that points at existing material, such as "with that image", is still not counted).
- On 2026-12-21 on the development machine (bundled E4B UD-Q4_K_XL, auto approval): song → image → material analysis → trial → music video started, in 205 s. On 2026-12-22 on Windows with an RTX 4060 Laptop 8GB, the music-video card also appeared after the trial without being asked, and a 59 s, 10-scene music video finished in 26 min 7 s. The automatic quality check, however, looked only at scene 1 (to be fixed in a later version). Details in [docs/release-notes/v3.5.1.md](docs/release-notes/v3.5.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

**What 3.5.0 (2026-12-21) added** — the bundled Gemma 4 E4B is now the UD-Q4_K_XL quant (unsloth), which calls tools more reliably. The production agent now carries a one-sentence request such as "make an image, then a music video with it" or "make an image and a song" through without stopping halfway.

- **E4B is now UD-Q4_K_XL (~4.4GB → ~5.1GB)**: on a request that needs two tools, the old Q4_0 called only one (5 times out of 5); the new one called both every time. The loop of recording the same verdict dozens of times during the quality check is about halved. VRAM +0.17GB (4.97GB with a 32k context and the projector). The image/audio projector is still the ggml-org one. The new E4B is downloaded the first time the LLM is used after the update (or by `setup --llm`); if it cannot be downloaded, the local Q4_0 is used.
- **Continues the request when a generation finishes**: "generate an image of a black-haired woman, then make a music video with that image and the song" stopped once the image was done. When an image or song finishes and the request goes on to a music video or video, the agent now takes one more turn with the new material (the heavy generation still asks for approval on the card).
- **Starts both the image and the song, and does not ask to start in the reply**: fixed "make an image and a song" starting only one of them, and the agent listing a plan and asking "shall I start?" and then stopping (the approval card asks that).
- **Style is one of the 10 styles**: the LLM wrote `photorealistic` as the style and the studio refused it (400). It now chooses from none / real / cinema and the other 10 styles.
- On 2026-12-21 on the development machine (bundled E4B), "generate an image, then make a music video with it and the song (no trial)" went through to the finished music video and the quality check of all 8 scenes without a hand. Runs of "make an image and a song" that started both: Q4_0 0/3 → 3/3, UD-Q4_K_XL 0/3 → 2/3 (the remaining one asked about the mood of the song). Details in [docs/release-notes/v3.5.0.md](docs/release-notes/v3.5.0.md) (Japanese).

- To upgrade from v3.2.0 to v3.4.1, double-click `update.bat` (`./update.sh` on Linux). The new E4B (~5.1GB) is downloaded the first time the LLM is used. The old Q4_0 is not deleted automatically. No LLM change if you chose 26B A4B or 12B.
- On 2026-12-22 on Windows with an RTX 4060 Laptop 8GB / 16GB RAM: VRAM did not overflow, and the music-video quality check finished without looping. How fast it answers on the CPU during a generation was not measured.

**What 3.4.1 (2026-12-20) added** — on the lite edition with 8GB of VRAM, the music-video decode no longer varies from 41 to 142 s per scene (a video engine update). Also fixes `update.bat` sometimes skipping the engine update.

- **The decode settles at 40 to 53 s**: right before the decode, the engine looks at free VRAM to decide how many tiles to send through the decoder at once. On an 8GB card the free VRAM sits right at the boundary (3.8 to 4.2 GiB), and after the Windows headroom (2.5 GiB) the scenes split into batches of 3, 2 and 1. Fewer tiles per batch means re-reading the decoder weights (4.5 GiB) from the SSD more often (with 16GB of RAM they do not stay in RAM). The batch decision now treats the headroom as 1.0 GiB, so this free VRAM gives batches of 4. VRAM does not overflow (PyTorch peak 2.9 to 3.7GB, no growth in shared memory).
- Measured on 2026-12-19/20 (Windows RTX 4060 Laptop 8GB / 16GB RAM, lite edition, music-video scenes at 768x448 with 141 to 175 frames, GPU about 35 W): mean 184 s per scene (150 to 240 s) -> **about 125 s for 141 frames** (about 110 s for 5 s, the same as v3.4.0's 111 s measurement). Decode 41 to 142 s -> 40 to 53 s. The log showed batches of 4 in every scene.
- **`update.bat` no longer skips the engine**: the video engine's `scripts\install.bat` can look "changed locally" on Windows without any edit (it is stored in the repository with CRLF line endings), so when v3.4.0 changed that file the update said "a locally changed file overlaps a file the update changes" and skipped the engine. The engine now keeps that file as it was, and the studio no longer counts files that differ only in line endings as overlapping.
- SageAttention on RTX 40 cards (added in v3.4.0) was confirmed on a real Windows PC to arrive through `update.bat` and to be used (`check_install.py`, and `attn_backend: sage` in the engine log).

- From v3.2.0, v3.3.0 or v3.4.0, double-click `update.bat` (`./update.sh` on Linux). No extra model downloads. If you tried v3.4.0 with `H3_VAE_TILE_BATCH = '4'` under `[components.h3.env]` in `studio.local.toml`, you can remove that line (keeping it behaves the same).
- Not yet confirmed: decode times on real Windows PCs with other VRAM sizes (6GB, 12GB). The decision is unchanged on Linux (same output as before).

**What 3.4.0 (2026-12-19) added** — an update of the video engine (MiniMax-H3) makes video faster on the lite edition with 8GB of VRAM. On an RTX 4060 Laptop 8GB, a music-video scene (second scene onward) goes from about 167 s to about 111 s. The studio itself is unchanged; updating the engine with `update.bat` brings it in.

- **New lite defaults**: LoRA is fused into the weights (`H3_LORA_FUSE=2`) and the FF is computed in chunks of 4096 (`H3_FF_CHUNK=4096`). Denoising is about 9-10% shorter.
- **SageAttention (quantized attention) on RTX 40 cards too**: until now only RTX 50 (sm_120) used it, and RTX 40 cards ran PyTorch's standard attention. On RTX 40 (sm_89) the engine now runs one small attention against the standard one at startup (about 1 s) and uses SageAttention only if the results match. If they do not match, if it is not installed, or on other GPU generations, the engine runs standard attention as before. On Windows the engine's install now installs a prebuilt SageAttention wheel and triton-windows (`update.bat` re-runs the engine's install, so nothing extra to do). If that fails, it only warns and runs as before.
- Measured on 2026-12-19 (Windows RTX 4060 Laptop 8GB, GPU about 43 W, lite edition, a music-video scene at 768x448, 5 s, second scene onward): about 167 s per scene (v3.3.0) -> about 158 s (new defaults) -> **about 111 s** (+ SageAttention). Denoising about 117 -> 106 -> 62 s. Frames look the same, with no black-out or noise, and VRAM does not grow. RTX 50 and RTX PRO Blackwell cards already used SageAttention, so their speed does not change.

- From v3.2.0 or v3.3.0, double-click `update.bat` (`./update.sh` on Linux). Apart from the SageAttention and triton-windows wheels, there are no extra model downloads. From v3.1.0, run `git pull` in the studio folder once first, then `update.bat`.
- To check that it is active, run `venv\Scripts\python scripts\check_install.py` in the engine folder and look for "H3_ATTN_BACKEND=sage".
- Not yet confirmed: SageAttention arriving through `update.bat` on a real Windows PC (the 111 s above was measured with it installed by hand); Linux RTX 40 cards (there is no prebuilt Linux wheel, so the engine's `scripts/install.sh --sage` builds it); RTX 30 and older are not targeted (standard attention).

**What 3.3.0 (2026-12-17) added** — adds `[llm] resident`, a setting that keeps the bundled LLM on the GPU. Fixes prompt enhancement in the Video tab failing on fresh installs with "the official skill reference ... was not found".

- **Keep the bundled LLM resident on the GPU** (`resident = "auto"`, or the GiB to give the LLM, under `[llm]` in `studio.local.toml`): the bundled LLM is loaded onto the GPU at startup and stays there; the video and other engines get only the remaining VRAM. The creator agent answers at once even in the middle of a generation, at the cost of somewhat slower generation (agent quality or generation time: your choice). The default is `off`, and without the setting the studio runs exactly as before. `auto` decides by total VRAM (a 12GB card runs 26B A4B without the expert cache in about 4GB, a 16GB card in about 7GB; E4B / 12B are loaded fully). Combinations that leave the engines under 6GB (an 8GB card, 12GB + E4B and so on) are refused and the studio runs as before. The engine panel shows a "Resident on GPU x GiB" tag. Dev-box emulation on 2026-12-17 (a 48GB card made to look like 16GB / 12GB, 26B A4B): at 16GB a 5-second video takes the same 32.5 s and a chat reply during generation takes 11.5 s (12 tokens/s); at 12GB a video goes from 32.5 to 36.6 s (+13%, decode 10 to 15 s). See the `resident` row in "[Configuration](#configuration)".
- **The official skill reference for video prompt enhancement is fetched automatically**: since August 2026 the video engine (MiniMax-H3) has needed three files of the official skill (`skills_cache\h3-prompt-writing`) to enhance prompts, but the studio's setup and update never fetched them, so on a fresh install the Video tab's enhance failed with "the official skill reference ... was not found. Fetch it first with ...". Now, when you press enhance, at the end of setup and at the end of `update.bat`, the studio fetches them with the engine's own script if they are missing (a few seconds, once). If the fetch fails, it says so with the command to run by hand. Confirmed on a Windows RTX 4060 Laptop 8GB (lite edition).

- To move up from v3.2.0, double-click `update.bat` (`./update.sh` on Linux). From v3.1.0, run `git pull` in the studio folder once first, then `update.bat`. No extra model downloads.
- Not yet confirmed: `resident` measured on real 12GB / 16GB cards (on a real 8GB card, only that the refusal warning shows and the studio runs as before).

**Added in 3.2.0 (2026-12-17)** — adds `update.bat` / `update.sh`, which update the studio and its installed engines in one go. A new version of the video engine (MiniMax-H3) also makes video faster on low-VRAM PCs.

- **Update everything with `update.bat`**: double-click `update.bat` in the studio folder (`./update.sh` on Linux) to update the studio and each installed engine (separate git clones under `components\`) in turn. Until now `git pull` in the studio folder left the engines old. Local changes are never discarded; a folder that cannot be updated is skipped with the reason and a command to fix it. See "[Updating (the Studio and the engines)](#updating-the-studio-and-the-engines)".
- **Faster video on low-VRAM PCs** (video engine update): the VAE decodes several tiles per pass, so decoding, which used to take 43-115 s depending on free RAM, now takes about 43-49 s. The per-scene preparation (text-encoder reload, reference-image encode) is lighter too. On a Windows RTX 4060 Laptop 8GB (GPU at about 35 W), music-video scenes after the first go from about 228 s to about 193 s each. A decode failure after unloading is also fixed. `update.bat` updates the video engine as well.
- **No more false "VRAM overflow" warning**: on Windows, the staging buffer the engine allocates when a generation starts (about 1.5GB on an 8GB PC) counts as "shared GPU memory", so the warning showed for about 40 s on every generation even with VRAM to spare. It now shows only when dedicated VRAM is nearly full.
- **Closed engines are noticed**: when an engine started outside the studio was closed, its jobs kept failing with "cannot connect". The studio now checks that it responds before use and restarts it if not.
- **Short-video scripts**: new writing rules keep wide landscapes with a horizon (a sunset sea, say) from coming out turned on their side. If the LLM returns the same direction for consecutive scenes, it is asked to rewrite once, and any left over is shown as a warning on the project.

- To move up from v3.1.0: once, run `git pull` in the studio folder, then double-click `update.bat` (on Linux, `git pull` then `./update.sh`). No extra model downloads.
- Not yet confirmed: the warning fix on a real PC; the engine speed-up on GPUs other than 8GB (16GB, 12GB and so on).

**Added in 3.1.0 (2026-12-13)** — fixes for the lite edition and setup, and two more setups for the video engine (MiniMax-H3). The "preview" label that 3.0.0 carried is gone.

**Important fixes**

- **setup no longer turns a full install into lite**: on a small PC (under 16GiB of VRAM, under 30GiB of RAM, or short on disk), running setup to update an installed full edition asked "Install the lite edition?" with Yes as the default, so pressing Enter switched it to lite. If the full edition's engines are installed, setup now keeps the full edition without asking.
- **`setup --full` really goes back to full**: until now this was only a message; nothing removed the LITE marker and settings. Run `.\setup.bat --full` (`./setup.sh --full` on Linux). On a lite PC it first lists what is missing and how much it will download (image about 123GB, music about 15GB, video int8 about 152GB) and asks (Enter = no). A PC that used to be full reuses the engines and weights it already has.
- **Prompt enhancement works in the lite edition's Image tab**: it did not work in lite before. Without starting the image engine, the bundled LLM rewrites your text as a detailed caption for FLUX 3 (using the system prompts Black Forest Labs publishes for external LLMs, downloaded once on first use). Edits with reference images are supported too. Confirmed on a Windows laptop with an RTX 4060 8GB.

**New**

- **Four H3 setups** (3.0.0's two plus High quality (48GB) and Best quality (fast); chosen in the engine panel: Standard setup / High quality (48GB) / Best quality (fast) / Best quality): High quality (48GB) swaps the music-video model for a pruned 8-bit one so faces come closer to the reference (44GiB of total VRAM or more; add the weights with `.\setup.bat --only h3 --h3-high48` (`./setup.sh --only h3 --h3-high48` on Linux)). Best quality (fast) keeps the Best quality weights resident and compiles, cutting one music-video scene by about 45% (80GB / 96GB cards; 83.0 s to 45.7 s on a 96GB PC with a 300W power limit). Neither is confirmed on Windows or on real 80GB / 48GB cards.
- **Choose the LLM the creator agent uses**: under "LLM" at the bottom left of the agent page, pick the bundled LLM (Gemma 4 E4B / 12B / 26B A4B) or an OpenAI-compatible API registered in `studio.local.toml`. The bundled LLM's model can also be changed in the engine panel (shared by the studio and the agent).
- **Clear edit**: the Edit tab has a button that empties the clips and actions (Undo brings them back).

- To move up from v3.0.0: in the studio folder, `git pull`, then `.\setup.bat --no-models` (`./setup.sh --no-models` on Linux). The video engine needs no update. The only extra download is for High quality (48GB), if you use it (about 38GB downloaded, about 20GB kept).
- Not yet confirmed: real 32GB (RTX 5090 and the like), 48GB and 80GB cards; a real run of the setup step that adds the High quality (48GB) weights; a complete run of `setup --full`.

**Added in 3.0.0 (2026-12-12)** — the video engine (MiniMax-H3) gains a **standard setup**. Reference mode and music videos now run on 32GB GPUs (RTX 5090 and the like), and big GPUs get faster. A new install needs about 104GB of disk for the whole studio instead of about 157GB.

- **Video H3 now has three levels of speed and accuracy** (full edition with 28GiB+ total VRAM). The v2 setup is **Best quality**; the 3.0.0 **standard setup** makes it faster (the new default); the finish **Fast** is faster still and meant for previews. The faster it is, the more the face drifts from the reference image. The setup is chosen in the engine panel at the top (MiniMax-H3 row); the finish is chosen each time on the Video, Music Video and Short Video pages.

| Level | How to choose it | Accuracy | One music-video scene | Text to video |
|---|---|---|---|---|
| **Best quality** (the v2 setup, int8) | "Best quality" in the engine panel | Highest | about 60 s | about 46 s |
| **Standard setup** × finish "Standard" (default in 3.0.0) | "Standard setup" in the engine panel | Slightly lower | about 33 s (about 1.8× faster) | about 30 s (about 1.5× faster) |
| **Standard setup** × finish "Fast (for previews)" | Also choose Fast as the finish on the page where you make it | For checking | about 19 s (about 3.2× faster) | about 30 s (no reference image, so the same as Standard) |

- Measured on an RTX PRO 6000 (96GB, 600W power limit) in the studio's shared mode (H3 allowance about 50GB; Best quality then runs the 32gb tier with the turbo LoRA at 4 steps). The music-video scene is 768×448 and 6.6 s, text to video 1024×576 and 7.3 s; both are the time for one clip when making them back to back.
- A large clip (reference, 1344×768, 15 s) takes about 217 s with the standard setup and about 287 s with Best quality.
- In exclusive mode on GPUs with 40GB or more, Best quality runs without the turbo LoRA at many more steps, so it is much slower than the table (not measured). Not measured on a real 32GB GPU (RTX 5090) either; its VRAM limit was simulated.

- **Runs on 32GB-class GPUs**: the standard setup keeps 4-bit (W4A8) weights on the GPU, so reference mode, music videos and short videos run on an RTX 5090 and the like. A clip's pixels × seconds is capped at 15.5 million (15 s at 1344×768); a bigger request is refused with the size that fits and a note that Best quality can make it.
- **Look** (Crisp / Soft, chosen in the engine panel): which turbo LoRA generations with reference images use. When it has no effect, the page says so. The Video, Music Video and Short Video pages show the current setup in one line.
- **Each project records its setup**: music videos and short videos remember the setup they were made with, and redoing a scene with a different setup shows a warning. Projects made in v2 count as "Best quality / Soft".
- **Less disk and download**: a new install puts only the 4-bit weights in the video engine (about 104GB for the whole studio, about 172GB downloaded; v2's int8 was about 157GB and 290GB). The video VAE is the fp16 version (same output). The 32B text encoder is shared by the video and image engines (saves the 17GB duplicate and a 66.7GB download).
- **Clear inputs**: every tab except Edit has a button that puts all inputs back to their first values.
- **Creator agent**: `studio_status` returns the H3 setup and the size cap, and videos can be given a finish (`finish`).
- To move up from v2, follow "[Upgrading (v2.x to v3.0.0)](#upgrading-v2x-to-v300)". The only extra download is about 31GB, when you add the 4-bit weights.

Changes in earlier versions are in [docs/release-notes/](docs/release-notes/) and the GitHub releases.

The UI language can be switched between **日本語 / English** next to the Help button at the top right (the choice is remembered in the browser; by default it follows the browser language). Progress, error and engine-status messages from the server follow the chosen language too (a few untranslated messages and the engines' own logs stay as they are).

Note: the installer (`setup.bat` / `setup.sh`) prints its output and questions in Japanese. This README quotes the key messages with translations, and the two notices `setup.bat` shows about uv also carry an English line.

**Images, videos with audio, music, text-to-speech, music videos, story videos and editing, all in one browser tab. Everything runs locally, and there are no nodes to wire up.**
A creative studio for everyone that brings the ideas of the author's earlier creation tools together in one place.

## What it does

- **Image**: generate from text, or edit with reference images (MiniMax-H3-Image)
- **Video (with audio)**: from text / from first and last frames / from reference images, video and audio (MiniMax-H3). It can also make still images
- **Music**: songs with vocals or instrumentals, from a theme or genre. The bundled LLM writes the lyrics (ACE-Step)
- **Text-to-speech**: turn text into a voice to use as audio material for videos (AivisSpeech)
- **Music Video**: from one character image and one song, make a lip-sync music video or an image MV with no singing
- **Short Video**: from a story, a song, narration and reference images, make a short video with a narrative (no length limit; above 5 minutes, it warns you that generation will take a while). Narration is spoken by TTS with matching lip movement, and captions can be burned in
- **Edit**: join, cut and insert your videos, images and songs; color tones, zoom, pan, fades, replacing the music. Join the videos you made into one long video. Undo / redo, with a preview (no GPU needed). **AI upscaling** at export (2–4×; Real-ESRGAN / RTX Video Super Resolution, optional installs)
- **Prompt enhancement, lyrics and story writing**: the bundled LLM (Gemma 4) helps. It looks at an image to describe the character, and listens to a song to describe it
- **Gallery and presets**: everything you make stays in the gallery and can be reused across tabs by drag and drop. Input values can be saved as presets
- **Production agent** (optional): YUZU Creator Agent drives the studio through conversation and ships inside the studio (`creator_agent/`); say "yes" in setup and open it from the "Agent" button at the top right (nothing extra is downloaded). Generation goes through approval cards and finished work is reviewed automatically (see "Production agent" in docs/USAGE.en.md)

## Highlights

- **One tab per workflow**: the six tabs (Image / Video / Music / Music Video / Short Video / Edit) each have the full path to a finished result built in (what ComfyUI calls a workflow). Instead of wiring nodes, pick a tab and drop in your materials. Input values can be saved as presets, and bundled presets cover things like social media sizes and song styles
- **Runs on low VRAM**: uses each engine's low-VRAM path (streaming a quantized cache from disk, narrowing the aspect) and **runs from 6GB of VRAM** (12GB or more recommended). CPU memory assumes 32GB, and there is a path that makes videos even on 16GB
- **The app manages VRAM**: on GPUs under 40GB it automatically swaps engines one at a time (unload, then load); at 40GB and above it gives each engine a VRAM allocation and loads several at once. Usage meters for VRAM and CPU memory sit at the top of the screen, and on Windows it warns you when VRAM overflows into shared GPU memory
- **Faster generation**: video uses a 4-step turbo LoRA, music uses the 8-step 2B turbo, and images use W4A8 quantization, keeping waits reasonable even on entry-level cards. Work that doesn't use the GPU (audio separation, assembly, editing) proceeds without waiting for generation
- **Why these H3 defaults**: video runs on movie-server's 32GB tier (even on a 96GB machine, because the engines share VRAM) with the ref2v 4-step v1.0 LoRA at 4 steps (3 model evaluations). The rationale and the alternatives are in diffusers-movie-server `docs/h3-preset-guide-20261209.md` §5.
- **Jobs that keep running**: the bundled LLM loads only as much as fits in free VRAM and is stopped before GPU generation. If asked during generation, it answers on CPU only. Long projects (Music Video, Short Video) can be paused, resumed and redone, and continue where they left off even after the supervisor restarts
- **Also**: editing is non-destructive (source videos are never changed). Everything runs locally and nothing is sent out. The code is Apache-2.0

## Examples

| Short Video: A Day in the Harbor Town (story text only, no song or references, 60 s) | Music Video: Singing on a Starry Night (one character image and a song, lip-sync, 30 s) |
|---|---|
| [![A Day in the Harbor Town](docs/img/short-harbor-day.gif)](samples/short-harbor-day/sample.mp4) | [![Singing on a Starry Night](docs/img/mv-starry-night.gif)](samples/mv-starry-night/sample.mp4) |
| [Original video (with audio, 1024×576, 60 s)](samples/short-harbor-day/sample.mp4) | [Original video (with audio, 768×448, 30 s)](samples/mv-starry-night/sample.mp4) |

The GIFs show the first 14 seconds (click for the original video). The original videos and the inputs and materials used to make them are in [samples/](samples/), and can be loaded as-is with the **Sample** button in each tab of the app.

## VRAM and memory requirements

| Item | Details |
|---|---|
| GPU | NVIDIA. There is no hard VRAM minimum. 6GB works with a narrowed aspect, but it is slow. **12GB or more recommended** |
| CPU memory | **Assumes 32GB or more.** With less, video preparation (quantization) and the bundled LLM for music get tight |
| Storage | **NVMe recommended.** Free space needed: with video on the standard setup's 4-bit weights only (the default for a new install on the full edition, 28GiB+ VRAM), **about 104GB** (setup asks for 110GB free); with Best quality too (4-bit + int8), about 191GB (195GB asked; about 159GB / 160GB with `--no-ref`); int8 only (the older flow, e.g. PCs under 28GiB of VRAM), **about 157GB** (165GB asked; about 125GB / 130GB with `--no-ref`). These are what stays on disk for the whole studio at the end of setup (models and Python environments for the four engines combined; breakdown below), measured on real installs on 2026-12-12. The download is larger: about 172GB (4-bit only), about 325GB (Best quality too; about 258GB with `--no-ref`), about 290GB (int8 only; about 224GB with `--no-ref`). Originals are quantized and deleted as they arrive, so only about one shard (about 5GB) is extra at any time. On **PCs with up to roughly 20GB of VRAM** (Windows, or Linux with under 48GB of RAM), the video engine adds an int8 copy of the video VAE decoder (about 2.3GB) at its first start. It speeds up decoding and fits within the free space setup asks for. |

Storage breakdown (model sizes as installed through each engine's low-VRAM preparation path. Each file is quantized and the original deleted as it downloads, so usage never balloons temporarily):

| Engine | Models | Python env |
|---|---|---|
| MiniMax-H3 (video) | The standard setup (4-bit) alone: **about 35GB** (the two 4-bit weights about 25GB + turbo LoRAs about 4.1GB + the fp16 video VAE about 4.85GB and the audio VAE and other small files about 0.6GB; the official fp32 VAE and the bf16 transformer are not downloaded; about 34GB downloaded). This is the default for a new install on the full edition (28GiB+ VRAM). **With Best quality too (4-bit + int8): about 122GB** (about 90GB with `--no-ref`; about 185GB downloaded). The two int8 weights (+about 87GB) are installed only if you choose Best quality. **int8 only (the older flow, e.g. PCs under 28GiB of VRAM): about 88GB** (the int8 main weights 32GB + VAE and other files 15GB (fp32 VAE 9.8GB, its fp16 copy 4.6GB, audio VAE 0.6GB) + the projection text encoder 9GB, plus 32GB of int8 for reference mode (Ref2VA / Vocal Lock); about 56GB with `--no-ref`; the bf16 originals are fetched one shard at a time, quantized and deleted; about 152GB downloaded). The fp16 video VAE is always installed whenever the 4-bit weights are (also when you add them to an existing int8 install, or install Best quality too) | About 5GB |
| MiniMax-H3-Image (image) | About 31.5GB (text encoder about 17GB, main-model cache about 11GB (per step count used; setup builds only the default, 6), LoRA about 1.3GB, HF cache about 2.2GB). The bf16 text encoder (about 57GB downloaded) and main model (about 62GB) they are built from are fetched and deleted one shard at a time, so they do not stay (about 123GB downloaded in total: text encoder about 57GB (the 12 of the 14 shards, 66.7GB, that are used) + main model about 62GB + small files about 2.2GB + LoRAs about 1.4GB; the "about 67GB" below is the first-start download of the video engine's own text encoder original, 14 shards, 66.7GB). If the video engine has already built the 32B text encoder (it does so when it ran in its 32gb / 48gb tier, i.e. on cards of roughly 20–48GB or in the studio's share mode; the unpruned encoder its 80gb / 96gb tiers build is not reused), setup uses it and skips the text encoder download and quantization (the 32B text encoder, about 17GB, is shared by the video and image engines as one copy, so it is counted only once, under the image engine; the video engine would otherwise fetch the 66.7GB original on its first start) | About 5GB |
| ACE-Step (music) | About 15GB (2B models; +about 30GB with `--ace-xl`) | About 9GB |
| AivisSpeech (TTS) | About 1.2GB (release build; includes its own runtime and the standard voice model. The download is about 0.3GB) | — (included in the release build) |
| Bundled LLM / Music Video tools | About 5.6GB (Gemma 4 E4B + projector file) / about 1.3GB | — |

On PCs with a small internal SSD, the model weights can live on an external SSD (`setup --storage <folder>`; only the weights read on every generation are copied to the internal SSD). See "[Keeping model weights on an external SSD](docs/USAGE.en.md#keeping-model-weights-on-an-external-ssd)" in docs/USAGE.en.md.


## Supported OS

- **Windows 10 / 11** (x64, NVIDIA GPU and driver. The studio itself has been verified on Windows 11 (RTX 4060 Laptop 8GB, 16GB RAM) and Windows 10 (RTX 3060 12GB, 32GB RAM): setup, music videos, image edit, music and short videos. Each engine on its own has also been verified on real RTX 3050 6GB / 3060 12GB / 4060 Laptop 8GB machines)
- **Linux** (x64. Debian / Ubuntu family; verified on an RTX A4000 16GB and an RTX PRO 6000 96GB)

### Prerequisites

- **An NVIDIA driver that supports CUDA 13 (580 or later).** The image engine uses torch 2.11 (cu130), and the video and music engines use cu128 torch builds. With an older driver, the engines cannot use CUDA and fail to start.
- **On Windows 10**, the one-line install below (`winget`) needs the **App Installer** from the Microsoft Store (Windows 11 ships with it). Without it, install it from the Store, or install Git, Python 3.12 and ffmpeg by hand (`setup.bat` installs uv itself).

## Engines under the hood

The studio runs the following four engines as separate processes (the config file calls them `[components.<name>]`). Each one is an existing repository, used as-is.

| Engine | Role |
|---|---|
| [MiniMax-H3](https://github.com/animede/Diffusers_minimax-h3) | Video + audio (from text / first and last frames / references) and still images |
| [MiniMax-H3-Image](https://github.com/animede/minimax-h3-image-server) | Images (from text, editing with reference images) |
| [ACE-Step](https://github.com/animede/ACE-Step-1.5-fast) | Music (with vocals, instrumental) |
| [AivisSpeech](https://github.com/Aivis-Project/AivisSpeech-Engine) | Text-to-speech (voice material for videos) |

The **Music Video tab** makes a music video with matching mouth movement (lip-sync MV), or an image MV with no singing, from one character image and one song. It uses MiniMax-H3's Ref2VA per scene (plus Vocal Lock for lip-sync), and Demucs for vocal separation (installed by setup by default).
The **Short Video tab** makes a short video with a narrative from a story, a song, narration and reference images (the length depends on the song or text; above 5 minutes it warns you that generation will take a while). It is built on the Music Video tab's machinery and uses only H3.
The **Edit tab** does simple editing: join, cut, recolor your videos, images and songs, and swap their audio. It runs on ffmpeg alone and never uses the GPU (no engine needs to be running).

What the engines can't do on their own is **manage VRAM and CPU memory**, and that is this app's job (see "[VRAM and CPU memory management](#vram-and-cpu-memory-management-what-this-app-is-for)").

## Installation

- **Installing for the first time** → "[New install](#new-install)"
- **Already on v2.x** → "[Upgrading (v2.x to v3.0.0)](#upgrading-v2x-to-v300)". No reinstall needed.

### New install

The first run spends **several hours downloading models**. Even on a fast connection, plan for more than an hour. If you stop partway, run setup again and it picks up where it left off.

What goes into the video engine (MiniMax-H3) depends on the GPU's total VRAM (setup measures it and decides). The figures are for the whole studio (models of the four engines plus Python environments), measured on 2026-12-12. Weights are quantized while downloading and the originals deleted, so the temporary extra is only about 5GB (one shard).

| PC | Video engine gets | Stays on disk | Downloaded | Free space setup asks for |
|---|---|---|---|---|
| 28GiB+ total VRAM (default) | Standard setup (4-bit) only | about 104GB | about 172GB | 110GB |
| 28GiB+ total VRAM, Best quality too | Standard (4-bit) + Best quality (int8) | about 191GB (`--no-ref` about 159GB) | about 325GB (`--no-ref` about 258GB) | 195GB (`--no-ref` 160GB) |
| Under 28GiB total VRAM (default) | int8 (same as v2) | about 157GB (`--no-ref` about 125GB) | about 290GB (`--no-ref` about 224GB) | 165GB (`--no-ref` 130GB) |
| Under 28GiB total VRAM, video on "Light and fast (4-bit)" only | 4-bit | about 115GB | about 180GB | 120GB |
| Lite edition (`setup --lite`) | Engines swapped for small weights | [docs/LITE.md](docs/LITE.md) | same | same |

- On 28GiB+ PCs, setup asks one question: also install the Best quality setup (the two int8 weights)? The default is no. `--h3-best` installs it without asking, and you can add it later with `setup --h3-best`.
- On PCs under 28GiB, a new install asks one question: use only the "Light and fast (4-bit)" video model? Pressing Enter keeps int8 as before. `--h3-4bit` picks 4-bit without asking. The image and music engines are the same either way. You can add the other model later (`--only h3 --h3-4bit` / `--only h3 --h3-best`), and with both installed you switch in the engine panel (MiniMax-H3 row). See [docs/USAGE.en.md](docs/USAGE.en.md#choosing-the-video-model-full-edition-under-28gib-of-vram).
- With Best quality installed, the default setting becomes Best quality. You can switch to the standard setup at any time in the engine panel (MiniMax-H3 row).

#### Windows (quick version)

1. Open **PowerShell** (type "PowerShell" in the Start menu), paste the line below and run it (installs Git, Python and ffmpeg).

   ```powershell
   winget install --id Git.Git -e --source winget; winget install --id Python.Python.3.12 -e --source winget; winget install --id Gyan.FFmpeg -e --source winget
   ```

2. **Close and reopen** PowerShell, then paste the following (clones into `C:\` and starts setup; downloading the models takes several hours).

   ```powershell
   cd C:\; git clone https://github.com/animede/h3-creator-studio.git; cd h3-creator-studio; .\setup.bat
   ```

   The audio processing tools used by the Music Video tab and the Short Video tab (when using a song), about 1.3GB, are installed by the same line. To skip them, use `.\setup.bat --no-mv`. You can add them later with the **Install tools** button on the Music Video tab or `.\setup.bat --only mvtools`.

   If it tells you to reopen PowerShell and run it again ("PowerShell を開き直してもう一度実行"), reopen it and run `cd C:\h3-creator-studio; .\setup.bat` again. If it stops for another reason, the reason is shown at the end (the progress is also kept in `logs\setup.log`).

3. At the end setup asks whether to create a desktop launcher (YUZU Creator Studio) — press Enter. From then on, **double-click the desktop icon**: the studio starts and opens **http://127.0.0.1:8700** in your browser once it is ready (if it is already running, it just opens the browser). Without the icon, start it with `.\run.bat` and open the address in your browser. If the question did not appear, or to create only the icon later, run `.\setup.bat --shortcut` (it tells you why when it cannot create one).

If you run into trouble, see "Windows (detailed)" and "Troubleshooting" below.

#### Windows (detailed)

Open PowerShell (type "PowerShell" in the Start menu) and run the following in order.

```powershell
winget install --id Git.Git -e --source winget
winget install --id Python.Python.3.12 -e --source winget
winget install --id Gyan.FFmpeg -e --source winget
```

When they are installed, **close PowerShell and reopen it** (so it picks up what you installed). Then:

```powershell
cd C:\
git clone https://github.com/animede/h3-creator-studio.git
cd C:\h3-creator-studio
.\setup.bat
```

- **Put it in a short, ASCII-only path such as `C:\h3-creator-studio`.** Some tools fail under long paths or a user name with Japanese characters.
- **Get it with `git clone` (not the GitHub ZIP).** With the ZIP, the line endings (CRLF) of the `.bat` files can break and they may not run.
- Pressing Ctrl+C in the console asks "Terminate batch job (Y/N)?" (「バッチ ジョブを終了しますか」). Answer **Y**. Also, clicking inside the window while QuickEdit mode is on pauses output, and the server looks frozen (press Enter to resume).

`setup.bat` installs uv (a Python tool), clones the engines into `components\`, and prepares the environments and models.
If it tells you to reopen PowerShell and run it again right after installing uv, do just that (only uv has been installed at that point).

#### Linux

```bash
sudo apt install git ffmpeg curl      # Debian / Ubuntu example
git clone https://github.com/animede/h3-creator-studio.git
cd h3-creator-studio
./setup.sh
```

#### Main setup options

| Option | Meaning |
|---|---|
| `--no-models` | Create the environments only. Models come later (run setup again to download them) |
| `--only h3,ace` | Only the given engines (`h3` `h3image` `ace` `aivis`; the Music Video audio tools are `mvtools`, the upscaling tools are `upscale-realesrgan` / `upscale-rtxvsr` / `upscale-seedvr2` / `upscale-relayvsr`; `upscale-rtxvsr` also needs `--accept-nvidia-license` to agree to NVIDIA's terms). With `--only`, only what you list is handled, so the tools are skipped too unless `mvtools` is listed |
| `--llm` | Also download the bundled LLM (about 5GB) and the projector file that reads images and audio (about 0.56GB; used by "From image" and "From song" in Music Video) up front. Without it, they are downloaded on first use |
| `--llm-model e4b`/`12b`/`26b-a4b` | Choose the bundled LLM's model and download it (see "[Installing the bundled LLM (Gemma 4)](#installing-the-bundled-llm-gemma-4)" below). Written to `[llm] model` in `studio.local.toml` |
| `--no-mv` | Skip the Music Video tab's audio processing (Demucs, librosa, CPU torch; about 0.3–0.4GB download, about 1.3GB on disk), which is installed into `components/mvtools/` by default. `--only mvtools` installs just this. `--mv` is still accepted but does nothing |
| `--ace-xl` | Also install the XL models for music (about 45GB; the default is 2B only, about 15GB) |
| `--h3-4bit` | Install the video engine's **standard setup weights** (Kijai's two W4A8 weights: about 24GB downloaded and converted, about 25GB on disk; the fp16 video VAE, about 5GB, and turbo LoRAs come with them). **Full edition under 28GiB of VRAM**: the same two weights serve "Light and fast (4-bit)"; a PC with int8 just gets them added (about 31GB, and it stays on int8 until you switch on screen), and a new install gets 4-bit instead of int8. **Full edition with 28GiB+**: a new install gets only the 4-bit weights without any option (one question asks whether to add Best quality; default no). If you already have int8, plain setup asks once "add the 4-bit weights?" (default no); with this option they are added without asking (int8 is not deleted). Adding them makes the standard setup the default (Best quality can be switched back in the settings). Both weights are installed even with `--no-ref` |
| `--h3-best` | Also install the video engine's **Best quality setup** (the two int8 weights): +about 87GB on disk (int8 weights 64 + projection text encoder 9 + fp32 VAE and its fp16 copy 14), +about 150GB to download; originals are quantized and deleted as they arrive; hours. Installs without asking; the 4-bit weights come too, and `config = "best"` is written under `[h3]` in `studio.local.toml` (only if unset) |
| `--no-ref` | Skip the int8 cache (about 32GB) for video reference mode (from references, Vocal Lock); it does not apply to the two 4-bit weights of the standard setup. For people who won't use reference mode (on Windows and on PCs with less than 48GB of RAM, this also rules out music videos and short videos that use reference images (lip-syncing narration to a person image, or using scenery images); to build it later, see "Troubleshooting") |
| `--storage <folder>` / `--refresh-storage` | Put the model weights in a folder on an external SSD or similar (the warehouse), e.g. `.\setup.bat --storage D:\yuzu-models`. Only the weights read on every generation are copied to a work area on the internal SSD. setup checks that it is writable, the file system (exFAT gets a warning), free space, and speed before writing `[storage]`. Weights already on the internal SSD are not moved. `--storage local` makes later installs go to the internal SSD again. `--refresh-storage` rewrites the weights on the external SSD when old data has become slow to read. Details: "[Keeping model weights on an external SSD](docs/USAGE.en.md#keeping-model-weights-on-an-external-ssd)" in docs/USAGE.en.md |
| `--components-dir <path>` | Change where engines are cloned |
| `--clone-anyway` | Clone again even if the folders described in "Already have minimax-h3 etc." below exist |

Rough sizes: MiniMax-H3 models about 88GB (int8 only, including reference mode; takes the longest; the bf16 originals are fetched one shard at a time, quantized and deleted, so about 152GB is downloaded) or, with the standard setup's 4-bit weights only, about 35GB (about 34GB downloaded; about 122GB with Best quality too, about 185GB downloaded), MiniMax-H3-Image about 25GB + a main-model cache of about 11GB (quantized from the bf16 text encoder, about 57GB, and main model, about 62GB, among others: about 123GB downloaded in total; uses the GPU), ACE-Step about 15GB, AivisSpeech about 0.3GB (download; about 1.2GB extracted).

#### Installing the bundled LLM (Gemma 4)

The LLM used for prompt enhancement, lyrics, music-video directions, reading images and songs, and the production agent. It runs on llama.cpp's llama-server and goes into `components\llm`.

- **Nothing to do**: it is downloaded automatically the first time it is used (Gemma 4 E4B by default). To fetch it in advance, run `.\setup.bat --llm`.
- **Three models**:

  | Model | Download (with the projector file) | Suited PC | What it is for |
  |---|---|---|---|
  | `e4b` Gemma 4 E4B (default) | about 5GB | Any PC | Enough for the studio's own help. The production agent runs degraded (ask one step at a time; its image verdicts are advisory) |
  | `12b` Gemma 4 12B | about 7.4GB | 8GB-class VRAM or more and 24GB RAM or more | The production agent's quality checks are more thorough than with E4B |
  | `26b-a4b` Gemma 4 26B A4B | about 12.5GB | 32GB RAM or more | **The production agent's baseline**. It thinks first and calls tools accurately |

- **setup recommends one**: when you answer yes to the production agent in setup, it recommends 12B or 26B A4B from your RAM and VRAM and asks once (on PCs where the recommendation is E4B it does not ask). Yes downloads it in that setup run; n keeps E4B (it writes `[llm] model = "e4b"` and does not ask again).
- **Choose or change it later**: `.\setup.bat --llm-model 26b-a4b` (`e4b` / `12b` / `26b-a4b`). It writes `[llm] model` in `studio.local.toml` and downloads the model in that setup run.
- **Install several and switch**: running setup again with a different `--llm-model` keeps each model's weights (the last one given is used). The installed models can be switched from "LLM to use" at the bottom left of the production agent's page (the studio's prompt enhancement and so on switch to the same model).
- **Use your own LLM with the production agent**: register another llama-server or an OpenAI-compatible API as `[agent.llms.<name>]` in `studio.local.toml`, and it appears in the same "LLM to use" list. An online service's API key is not written into the settings file; give it as an environment variable (`api_key_env`) or a key file (`api_key_file`). setup appends a commented-out template to the end of `studio.local.toml` (remove the leading `# `, edit it and restart the studio). See [the production agent in docs/USAGE.en.md](docs/USAGE.en.md#production-agent-optional-component).

#### Already have minimax-h3 etc. installed

You can use that location. Nothing is copied or downloaded again. Copy `studio.local.toml.example` to `studio.local.toml`, and
put the folder in `dir` for each engine you want to use.

Windows example (wrapping the path in `'...'` lets you write `\` as-is):

```toml
[components.h3]
dir = 'C:\AI\minimax-h3'
[components.h3image]
dir = 'C:\AI\minimax-h3-image-server'
```

Linux example:

```toml
[components.h3]
dir = "/home/you/minimax-h3"
[components.ace]
dir = "/home/you/ACE-Step-1.5-fast"
```

- For engines with `dir` set, setup skips both cloning and model downloads. The environment and models in that folder are assumed to be ready.
- Even without `dir`, setup looks for engines you already installed (your home folder and its `AI`, `Documents`, `github`, `src` subfolders; on Windows also each drive root and `\AI`; aliases such as `Diffusers_minimax-h3` included). When it finds one it asks "Use this? [Y/n]" — **press Enter (yes) and it writes the path into `studio.local.toml` for you**, skipping clone and model download. Answer n to leave the file alone and skip that engine (it never re-clones on its own; use `--clone-anyway` for that).
- For an existing MiniMax-H3, setup checks its quantized caches (in the engine's `models\prequant`: the main `transformer_int8` and the reference-mode `transformer_ref_int8`). If both are there, it just prints "キャッシュ: 本体 ✓ 参照用 ✓" (caches: main ✓ reference ✓). On Windows and on PCs with less than 48GB of RAM, if any are missing it lists them (main about 32GB, reference mode about 32GB; building takes hours) and asks "いま作りますか? [Y/n]" (build them now?). **Press Enter (yes) and it runs the engine's `scripts\prepare_lowvram.py --ref`** (with `--no-ref`, without `--ref`, and the reference-mode cache isn't counted). If you answer n, or setup runs without a terminal, it only prints the command and moves on. If the engine has no venv, it asks you to run the engine's install first; if the engine is too old to have `prepare_lowvram.py`, it asks you to update it first (see "Updating (the Studio and the engines)"). On Linux with 48GB of RAM or more, the engine can build the caches itself at startup, so setup doesn't ask; it only prints the command with `--keep-source` (prepare deletes the bf16 weights it has quantized, which such a PC may still use). On the full edition (28GiB+ total VRAM) it also checks the 4-bit weights (the standard setup: `transformer_base_pruned_ck_w4a8` and `transformer_ref_pruned_ck_w4a8`); if int8 is there and the 4-bit weights are not, it asks "add the two 4-bit weights of the standard setup (about 25GB)? [y/N]" (default no; adding them makes the standard setup the default; int8 is not deleted; `--h3-4bit` adds them without asking). It does not ask people who have only the 4-bit weights whether to build int8 (use `--h3-best` for Best quality).
- For an existing MiniMax-H3-Image, setup checks its main-model cache (in the engine's `models\cache`, e.g. `ckw4a8_adaln_table`; default step count 6, or `H3IMG_STEPS` if you set it in `[components.h3image.env]`) and its text encoder (`models\te`). If either is missing, setup asks "いま作りますか? [Y/n]" (build it now?); Enter (yes) runs the engine's `scripts\prepare_models.py --build-cache 6` (about an hour, uses the GPU; another about 57GB download if the text encoder is missing too). On n, or when not run from a terminal, it only prints the command.
- If MiniMax-H3-Image has no text encoder and MiniMax-H3 has the 32B one (`models\prequant\te_bnb-4bit_prune1`, built when MiniMax-H3 ran in its 32gb / 48gb tier, i.e. on cards of roughly 20–48GB or in the studio's share mode, which gives it the 32gb tier even on 80–96GB cards; the unpruned encoder built by the 80gb / 96gb tiers is not reused), setup points the image engine at it by writing `H3IMG_TE_DIR` under `[components.h3image.env]` in `studio.local.toml` (the two engines use the same text encoder; this skips the download and the quantization). `unify_te`: when both engines are installed, in the same place (not an external warehouse), with 20GB+ of total VRAM, setup makes the 32B text encoder a single copy: if neither has it, the image engine's preparation builds it at `<H3's te_prequant_dir>/te_bnb-4bit_prune1` (`H3IMG_TE_DIR`) and the video engine uses it on its first start; if only the image engine has it, setup moves it to the video engine's place (same file system only); if only the video engine has it, the image engine uses it; if both have separate copies, nothing is deleted and setup only says so.

### Upgrading (v2.x to v3.0.0)

Your outputs, settings and installed models carry over; no reinstall is needed. The standard setup of 3.0.0 is a feature of the video engine (MiniMax-H3), so **update both the studio and the video engine**.

**Know the way back first**: before upgrading, note how to go back to the current version (v2.5.9). setup does not delete the int8 weights, so going back needs no new download (a PC newly installed with only the 4-bit weights has no int8, so v2 would have to download the video engine's weights).

To go back (with the studio stopped):

```powershell
cd C:\h3-creator-studio
git checkout v2.5.9
cd components\minimax-h3
git checkout 6cedc6e
.\scripts\install.bat
```

To return to the latest, run `git checkout main` and then `git pull` in each.

**Steps** (Windows; on Linux read `.bat` as `.sh` and `\` as `/`):

1. Stop the studio (`Ctrl+C` in the `run.bat` window).
2. Update the studio.

   ```powershell
   cd C:\h3-creator-studio
   git pull
   ```

3. Update the video engine (if `dir` in `studio.local.toml` points elsewhere, do it there).

   ```powershell
   cd components\minimax-h3
   git pull
   .\scripts\install.bat
   cd ..\..
   ```

   On Linux, `bash scripts/install.sh`.

4. Run setup. On a 28GiB+ PC, add `--h3-4bit` to use the standard setup (without it setup asks once whether to add it; the default is no).

   ```powershell
   .\setup.bat --h3-4bit
   ```

   On PCs under 28GiB and the lite edition, plain `.\setup.bat` is enough (nothing extra is downloaded). Only if you also want "Light and fast (4-bit)" on a full edition under 28GiB, add it with `.\setup.bat --only h3 --h3-4bit`.

   setup keeps the edition (full or lite) that is installed. A PC that an earlier setup switched to the lite edition can go back with `setup.bat --full` (Linux: `./setup.sh --full`). This removes the LITE marker and the `[edition]` and `H3_PROFILE` lines setup wrote; the full engines and weights already installed are reused, and missing ones are installed. `--full` first shows what is missing and how much it will download, and asks (Enter = no; `--yes` skips the question). On a PC that was lite from the start this is a large download: about 123GB for images, 15GB for music and 152GB for video int8 (about 85GB with `--no-ref`).

**What is downloaded on top**

| PC | Added | Download | Disk |
|---|---|---|---|
| 28GiB+ and adding the 4-bit weights (`--h3-4bit`, or y to the question) | The three below plus the pruned model's config files (a few MB) | about 31GB | +about 31GB |
| 28GiB+ without adding them | Nothing; it keeps running Best quality (int8) as in v2 | 0 | 0 |
| Full edition under 28GiB, adding "Light and fast (4-bit)" (`--only h3 --h3-4bit`) | The two 4-bit weights and the video VAE below, plus the pruned model's config files | about 30GB | +about 30GB |
| Under 28GiB without adding anything, lite edition | Nothing | 0 | 0 |

Weights added with the 4-bit setup (inside the video engine's folder):

| Weight | Source | Download | Disk | Location |
|---|---|---|---|---|
| 4-bit (W4A8) base (text to video, first/last frames) | `minimax_h3_fl2va_pruned_w4a8_mixed.safetensors` from Kijai/MiniMax-H3-experimental | about 12GB | about 12.5GB | `models\prequant\transformer_base_pruned_ck_w4a8` (converted) |
| 4-bit (W4A8) reference model (reference mode, music videos, short videos) | `minimax_h3_ref2va_pruned_w4a8_mixed.safetensors` from the same repository | about 12GB | about 12.5GB | `models\prequant\transformer_ref_pruned_ck_w4a8` (converted) |
| fp16 video VAE | `vae/minimax_h3_video_vae_fp16.safetensors` from unsloth/MiniMax-H3-GGUF | about 5.2GB | about 5.2GB | `models\vae_fp16` (converted) |
| turbo LoRA (look "Crisp") | `minimax_h3_ref2v_turbo_8step_v1.0_768p_bf16.safetensors` from lightx2v/Minimax-h3-Turbo | about 1.4GB | about 1.4GB | Hugging Face cache |

- The downloaded originals are deleted after conversion. During conversion, the original and the converted file take about 12GB extra for a while.
- The turbo LoRAs for "Soft" and for text to video (4-step) are already there from v2; if not, they are fetched too (about 1.4GB each).
- The int8 weights are not deleted. Choosing Best quality in the engine panel runs the same setup as v2.
- Adding the 4-bit weights makes the standard setup the default. Switch back to Best quality in the engine panel, MiniMax-H3 row.
- You can add the 4-bit weights later as well (`setup --h3-4bit`).

**What setup also does**

- In the video engine's Hugging Face cache, it deletes bf16 originals left behind although the quantized version exists, and folders of unused revisions (it prints how much it freed).
- If the 32B text encoder (about 17GB) exists only in the image engine, it moves it to the video engine's location so both use one copy (no download or copy; the video engine then skips a 66.7GB download on its first start). If each engine has its own copy, it only tells you that one can be deleted; setup deletes nothing.

**After upgrading**

- Music videos and short videos made in v2 count as made with "Best quality / Soft". Redoing a scene with the standard setup can change the look, so a warning is shown.
- In the standard setup on 32GB-class GPUs, a clip's pixels × seconds is capped at 15.5 million. Resuming a project that exceeds it is refused; switch to Best quality in the engine panel first, then resume.

## Starting and using it

```powershell
.\run.bat        # Linux: ./run.sh
```

Open **http://127.0.0.1:8700** in your browser. With `.\run.bat --open` (Linux: `./run.sh --open`) the browser opens by itself once the studio is ready (the Windows desktop icon runs this). To stop, press `Ctrl+C` in the window where you started it, or close that window (the engines stop too).

**The first time, engines take a few minutes to start while loading models.** Progress shows in the **Engines** (エンジン) row on screen. Just wait and they become ready automatically.

### The screen

- **Top**: memory usage meters (VRAM and CPU memory; on Windows, shared GPU memory too) and the list of **Engines** (エンジン). You can see which engine is on the GPU, which is starting and which has an error. Below that are the GPU mode (one engine at a time / several at once) and each engine's running and queued jobs.
- **Help** (使い方, top right): opens the usage guide (docs/USAGE.en.md) in a floating window, starting at the section for the current tab.
- **Six tabs**: Image / Video / Music / Music Video (lip-sync MV / image MV) / Short Video / Edit.
- **Presets**: top left of every tab except Edit. Save input values under a name and recall them just by selecting it (see "Presets" below).
- **Sample**: the **Sample** (サンプル) button under the presets field (only on tabs that have samples; see "Samples" below).
- **Left: controls**. **Top right: outputs** (shows the result large, with a save button). **Bottom right: history** (what you made in that tab).
- The **Gallery** (ギャラリー) button in history switches the right side to the **gallery** (all outputs, filterable by All / Image / Video / Music). **Back** (戻る) returns to history.
- **Drag and drop**: input fields accept files from your PC and outputs from the gallery or history **the same way**. Use what you made as the next input.
- **Delete**: the "×" on thumbnails in history and gallery, **Delete** (削除) in the output viewer, or pick several with **Select** (選択) and delete them together. The files are removed too, and this cannot be undone. Outputs used by running or queued jobs, or by a Music Video project that can still continue, cannot be deleted. When deleting a Music Video or Short Video project, you can choose whether to delete the finished video as well.
- **Upscale** (拡大): while a video or image is shown in the output viewer of the Image or Video tab, **Upscale** makes a new output upscaled 2–4× with AI (videos become MP4, images PNG; the original stays; methods and installs are shared with the Edit tab's upscaling).

![Screen (Music Video tab: controls on the left, outputs and scenes top right, history bottom right)](docs/img/screen-mv.png)

### Image tab (MiniMax-H3-Image)

Pick the mode with the two buttons at the top (named as in MiniMax-H3-Image).

- **T2I (from text)**: set a prompt and size, then **Generate** (生成).
- **edit (edit with reference images)**: drop in reference images (up to 16) and point to them by number in the prompt, like `<Picture 1>`.

**Enhance prompt** (プロンプト強化) rewrites a short instruction into a detailed prompt (bundled LLM).
**Visual style** (画風) adds an English style instruction at generation (not written into the prompt box; in edit mode the reference's look is kept and the background, lighting and materials follow the style).
In edit mode, **Camera angle** (アングル: None / Front / Three-quarter, facing left / Three-quarter, facing right / Side profile / From behind / High angle / Low angle) adds an English instruction to redraw the reference from that angle (the person and place are kept; left/right are as seen in the picture; low angle becomes a full-body shot; works even with an empty prompt).
**Steps** (ステップ数): each step count uses its own main-model cache (about 11GB). The default is 6 (the model's own schedule; 3 and 2 are faster shortcuts that can leave a grid-like grain on wide areas such as landscapes). Setup builds only the default, 6, so the first time you pick 2 or 3, that first run starts by building the cache (a 62GB download, over an hour). A note appears under the field, and the job shows "Building the main-model cache (first time only)". To build them ahead, stop the studio and run `cd <h3image folder>; .\.venv\Scripts\python.exe scripts\prepare_models.py --build-cache 2 3`.

### Video tab (MiniMax-H3)

Pick the mode with the four buttons at the top (using MiniMax-H3's abbreviations).

- **T2VA (from text)**: make video and audio from text.
- **FL2VA (from first and last frames)**: give the first image (and optionally the last) and animate between them. Either one alone is fine.
- **Ref2VA (from references)**: generate using images, video and audio as references.
- **T2I / Ref2I (still image)**: make a single still image instead of a video. Ref2I if there are references, otherwise T2I.

The native resolution is 768 on the short side. On 6GB cards, 512² to 768×512 is realistic. Length is 5–15 seconds.

**Create audio (TTS)** (音声を作る(読み上げ)) has AivisSpeech read text aloud. Drop that into "from references" as **reference audio** to get a video with that voice.
Check **Vocal Lock** to use the reference audio as the output audio as-is, with the mouth movement matched to it.

**Visual style** (画風) is a setting that appends an English instruction to the prompt at generation (the prompt box is unchanged, and prompt enhancement does not include it).

| Visual style | Instruction added (English) |
|---|---|
| None (match the reference) | (nothing; the default) |
| Realistic | photorealistic, natural lighting, real camera, true-to-life skin and materials |
| Cinematic | cinematic film look, anamorphic framing, shallow depth of field, graded color |
| TV drama | TV drama look, naturalistic lighting, handheld-feel camera, everyday locations |
| Anime | Japanese anime style, clean line art, flat cel shading, expressive eyes |
| Illustration | digital illustration, clean shapes, bold colors, polished finish |
| Sketch | pencil sketch, hand-drawn lines, hatching, paper texture, mostly monochrome |
| Watercolor | watercolor painting, soft bleeding edges, paper texture, muted palette |
| Oil painting | oil painting, visible brush strokes, rich impasto texture |
| 3D CG | 3D CG render, stylized characters, soft global illumination |

Without a reference, `Visual style: <instruction>.` is appended to the prompt; with one (Ref2VA / Ref2I / FL2VA, Image tab edit, music videos, short videos with images), `Keep the referenced subject exactly as in the reference image; render the scene, background, lighting and materials in <instruction>.`

### Music tab (ACE-Step)

Choose one of two options under **Mode** (作り方) at the top.

- **Simple (from genre)**: just pick a genre. Theme, lyrics and caption are written by the AI at generation time, **only for the empty ones** (anything you wrote yourself is kept).
  The three buttons next to the fields let you create and tweak them one by one before generating: **✨ Create theme** / **✍️ Write lyrics** (also creates the theme if it's empty) / **🎵 Create caption**.
  **Auto caption** (on by default) has the AI write the caption at generation time when it's empty. You can also pick mood, vocals (press again to deselect), vocal language, length, and **Instrumental only** (no vocals).
  A caption you wrote yourself also guides the mood of the AI-written theme and lyrics (if you picked a mood, the mood is explicit and the caption supplements it), and when no mood is picked, the spectrum colors come from it too.
  **✍️ New lyrics and generate** (shown only when there are lyrics) clears the lyrics and rewrites the lyrics and caption while keeping the theme.
  **＋ Add** in the genre chips creates your own genre (enter a name and the LLM writes and saves a definition of its world, scenes and emotions; it becomes a chip marked ✦, whose contents you can edit or delete). **✎ Free text** replaces the chips with a sentence like "a wistful end-of-summer song mixing 90s city pop with shamisen" (up to 200 characters), and **Save as genre** turns that into a chip too.
- **✨ Auto (from one line)**: make a song from just one line, like "a sad ballad for a rainy night". The supervisor's LLM is not used; ACE-Step's own LM decides the lyrics, caption, BPM and key.

**Details** (collapsed) holds the model (from ACE's list; an unloaded model is loaded automatically before generating, and models that don't fit in VRAM can't be selected), STEP (8 for Turbo, 50 otherwise),
Thinking, seed (random / fixed / **remake with the same skeleton** = the previous seed), negative prompt, Shift, Sampler, and number of songs (1 / 2 / 4; two or more become separate outputs).
The plan (theme, caption, start of the lyrics) is shown below during generation. The song title is the theme (the one-liner for Auto), and the LLM is not called after generation.
While a song plays, a **spectrum** animates on the song card in the output viewer (its colors come from your custom genre's mood, otherwise the song's mood, otherwise the caption's wording, otherwise the genre. The selector at the top right of the card switches to waveform, ring, particles, pulse, aurora, fireworks, matrix, orbit, flame or auto, and remembers your choice. It stops on pause or end).

#### ACE Music v1 Flash (optional music engine)

The music engine can be replaced with [ACE Music](https://acemusic.ai) v1 Flash ([acemusic.cpp](https://github.com/ServeurpersoCom/acemusic.cpp) + GGUF). It can be added to the full or the lite edition, and the music engine you already have stays installed.

```
setup.bat --only acemusic        (Linux: ./setup.sh --only acemusic)
```

- **What is installed**: about 4.4GB of models (GGUF for the LM, the DiT and the audio decoder) and the executables. Windows downloads a prebuilt executable (the CUDA runtime is copied from the lite edition's music engine when that is installed). Linux builds from source (needs cmake and the CUDA toolkit; about 13 minutes).
- **Consent to the terms**: the weights are under the [ACE Music v1 Flash Community License](https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/blob/main/LICENSE). setup shows the main points and downloads only if you agree (`--accept-acemusic-license` skips the question).
- **Switching**: at the end, setup asks whether to use it in the Music tab. Yes writes `music = 'acemusic'` into `[edition]` of `studio.local.toml`. To go back, delete that line and restart the studio. There is no switch in the UI.
- **VRAM**: on GPUs under 10GB it starts in the memory-saving mode (`--low-vram`). Measured on the development PC (RTX PRO 5000): about 6.6GB normally, about 3.2GB in the memory-saving mode, a 60-second song in about 13 seconds. On a Windows RTX 4060 Laptop 8GB, dedicated GPU memory during music generation was about 3GB; making a song, a lip-synced MV from it (34 scenes, about 2 min to 2 min 10 s per scene) and another song after the MV were confirmed (2026-12-23).
- **Differences from the usual engine**: this model does not write lyrics. In **Omakase** the bundled LLM writes the lyrics and the caption (an LLM is required). **Details** has only the seed and the number of songs (no model, steps, Thinking, negative prompt, Shift or Sampler). The model decides BPM and key. Output is mp3.
- **Single user**: the studio is built for you to use on your own PC (it listens on `127.0.0.1`). If you open it on a network for other people, the obligations of the ACE Music terms apply (binding users to the terms, a way to report abuse, and so on), and offering it as a service whose main purpose is music generation needs a separate agreement with ACE Music.
- **Generated songs**: the terms prohibit imitating a real singer without consent and using the songs to train other AI. Above USD 500,000 in annual revenue, notice and a separate agreement are required. ACE Music claims no rights in the songs (you are responsible for their use).

### Music Video tab (lip-sync MV / image MV)

Make a music video with matching mouth movement from one character image and one song (setup installs the audio tools by default; without them, the tab shows a notice and an **Install tools** button). On Windows and on PCs with less than 48GB of RAM, it also needs MiniMax-H3's reference-mode cache (without it, a notice with the command to build it appears above the form and **Make music video** is disabled; see "Troubleshooting").
Choosing "no singing (image MV)" under **Vocals** (歌わせ方) makes an image video where the character doesn't sing (a so-called image PV). The song is added at assembly (see "no singing" below).
**Visual style** (画風) keeps every scene's direction in that style (the character keeps the look of the image).

1. Drop in a **song** (from the Music tab, the gallery, or an audio file on your PC) and a **character image** (from the Image tab, the gallery, or an image on your PC).
   When dropped from the gallery, the image's prompt goes into **Character description** and the song's theme and caption go into **Song concept** (only if empty; feel free to rewrite them).
   For **images and songs brought in from elsewhere** (no prompt or theme), fill them with **🔍 From image** next to the field (the bundled LLM looks at the image and writes one line in Japanese about hair, eyes, clothes and art style only; about 15 seconds on CPU, and the first time it downloads the projector file for reading images and audio, about 0.56GB) and
   **🎧 From song** (the bundled LLM listens to up to two 30-second parts of the song, picks up language, genre, mood, instruments, vocals and tempo, and drafts the song description and world. About 30 seconds on CPU. ACE-Step is not used and no GPU swap is needed. What it heard appears collapsed under "What it heard (reference)". It does not transcribe lyrics and doesn't use them in the draft).
   Check and fix the text before generating (text you wrote is never replaced without confirmation). If you press **Make music video** (MV を作る) with these empty, the project does the same thing automatically, and the project screen shows which descriptions were automatic (if it can't listen to the song, it proceeds without a song description).
2. Pick the **aspect** (landscape 16:9 / portrait 9:16 / square 1:1 / portrait 4:5 / landscape 4:5 / custom), **quality** (Low VRAM / Fast / Standard / High) and scene length (5–10 seconds), then **Make music video**.

| Aspect | Low VRAM | Fast | Standard | High |
|---|---|---|---|---|
| Landscape 16:9 | 512×288 | 768×448 | 1024×576 | 1344×768 |
| Portrait 9:16 | 288×512 | 448×768 | 576×1024 | 768×1344 |
| Square 1:1 | 384×384 | 512×512 | 768×768 | 960×960 |
| Portrait 4:5 | 416×512 | 512×640 | 640×800 | 768×960 |
| Landscape 4:5 | 512×416 | 640×512 | 800×640 | 960×768 |
| Custom | Width and height directly (256–1344, rounded to multiples of 32; quality is not used) | | | |

Low VRAM is a small 512-on-the-long-side image, for GPUs with 6GB or less or for a quick first try.

Internally it goes through these steps (the top right shows each scene's status and finished clips).

- **Separation and splitting** (CPU): Demucs separates the vocals, and the song is split into 5–10 second scenes at silences, breaths and bars.
- **Listening to the song** (bundled LLM; only when the song description is empty and the song has no info in the database): listens to part of the song and drafts the song description and world (using the BPM found in analysis as well).
- **Direction** (bundled LLM): if the character description is empty, it first writes one from the image, then organizes the character's appearance (without location or lighting) and writes per-scene direction in the official MiniMax-H3 Ref2VA format. Sung ranges get frontal or 3/4 shots where the mouth is visible. Ranges without singing (intro, interludes, outro) cycle through a wide shot, a side tracking shot, a low angle and a view from behind (a walk away from the camera when the song ends on such a range), with the mouth closed.
- **Scene generation** (MiniMax-H3): Ref2VA + Vocal Lock with the image and that scene's vocals as references. The next scene is queued only after each one finishes, so generations from other tabs can cut in between.
  With **no singing**, no vocals are passed; scenes are made from the image alone with the scene length (seconds) specified (the audio H3 adds is not used). What moves the mouth is the audio reference itself, so without it the "not singing, mouth closed" instruction works (confirmed with the author's earlier tool). The direction also drops the singing assumption and uses any composition: walking, gazing, scenery and so on. Scene cuts are the same (dips in the separated vocals, breaths, bars).
  The mouth won't move, but the LLM writing the direction may still pick singing scenes like a microphone or stage because it's an "MV" (in testing, a scene with a mic and a slightly open mouth appeared). **If you want only scenery or everyday shots, write what to leave out in "Song concept", such as "No microphones or stages. No singing scenes."** (it goes straight to the LLM; choosing no singing shows the same tip under the field).
- **Assemble**: join the clips and replace the audio with the original song to make an MP4 (it goes into the gallery).

Every scene is instructed to show no subtitles, captions, lyric text, titles or logos (H3 sometimes draws subtitles in MV-like scenes). For **background text** such as signs and screens, choose from "auto / large text only / no text" (video can draw large, short text, but small text tends to break up).

You can pause / resume / cancel, and per scene **Redo** (changes the seed) and **Edit prompt**. After a redo it re-assembles automatically. An unfinished MV survives a supervisor restart as paused.

Time estimates (the bundled sample "Singing on a starry night": 30-second song, landscape, singing, 5 scenes of 6.3 / 5.4 / 6.5 / 6.5 / 5.2 seconds; measured 2026-11-26):

| GPU | Quality (size) | Time per scene | Scenes total |
|---|---|---|---|
| RTX PRO 6000 96GB (Linux, share mode) | Fast (768x448) | 1:33 / 1:12 / 1:13 / 1:14 / 1:12 | 6:25 (7:30 including analysis, script and assembly) |
| RTX 3080 Ti 12GB (Windows) | Fast (768x448) | 2:12 / 1:43 / 1:58 / 2:01 / 1:45 | 9:39 |
| RTX A4000 16GB (Linux) | Fast (768x448) | about 3 min each | about 17 min |
| RTX 4060 8GB (Windows) | Fast (768x448) | 5:23 / 3:48 / 4:09 / 4:05 / 3:36 | 21:01 |
| RTX 3060 12GB (Windows) | Fast (768x448) | 4:43 / 3:58 / 4:31 / 4:31 / 3:58 | 21:41 |
| RTX 3050 6GB (Windows) | Low VRAM (512x288) | 4:14 / 3:36 / 3:06 / 3:59 / 3:39 | 18:34 |
| RTX 4060 Laptop 8GB (Windows, 16GB RAM, SATA-class SSD) | Fast (768x448) | 5.5–6.5 min each | about 31 min |

**The RTX 3050 6GB (Windows) was measured again on 2026-12-26 with the newer version** (Low VRAM, portrait 288x512, one run each with int8 and 4-bit):

| Video model | 5.4-second scene | Whole music video |
|---|---|---|
| As before (int8) | 3:05 (3:36 on 2026-11-26, table above) | 19:51 |
| Light and fast (4-bit) | **2:00** | **12:30** |

The first scene includes loading the model, so it takes longer. Longer songs take proportionally longer. On cards under 14GB and on Windows the studio lowers the reference-image size (`H3_REF_IMAGE_SHORT_EDGE`) by itself (the RTX 4060 Laptop stayed at 7–7.7GB VRAM with shared GPU memory steady at 0.8GB).

### Short Video tab

Make a short video with a narrative from a story. It uses the same machinery as the Music Video tab (analysis → direction → per-scene generation → assembly), with H3 only. A video with only a song uses the same audio separation (Demucs) as Music Video, so only that case needs the audio tools (installed by setup by default; not needed with narration or with neither).
**Visual style** (画風) keeps every scene's direction in that style (reference images keep their look).

**Inputs** (left)

- **Story / visual idea**: what to depict. The LLM uses it to write the overall plot and scene breakdown. Required when there's no song and no narration; optional otherwise.
- **Song** (optional; from the Music tab, the gallery, or an audio file on your PC): becomes background music if given.
- **Narration** (セリフ・ナレーション, optional): spoken by AivisSpeech; with a character image the character lip-syncs to it, and without one it plays as an **off-screen voice-over** over the scenery scenes (no lip-sync; see the table). **📝 From story** drafts narration from the story text (check and fix before generating; text you wrote is never replaced without confirmation). Empty means a video with no narration. Choose the **Voice** (話者) from the same AivisSpeech list as the Video tab's TTS (required when there is narration).
- **Reference images** (0–4; from the Image tab, the gallery, or images on your PC): choose a **role** for each. Dropped images start as **Scenery / object** (a reference for scenes showing that place or thing); for a person, switch the role to **Character** (the same person in every scene; one at most, multiple cast members aren't supported). For images made with the Image tab edit, the edit instruction (such as "extend the surroundings") is not used as a description (an empty description is made by looking at the image during the project). Adding a character image shows a **Character description** field (🔍 From image works as in Music Video).
- **Length**: the song's length if there's a song, the TTS length if there's narration; set it yourself only when there is neither (30 seconds to 1 hour, default 60 seconds). With both narration and a song, the TTS length wins and the song is laid underneath as background music.
- **Aspect, quality, scene length (5–10 seconds), background text and seed** work as in Music Video. No subtitles or captions are drawn by the model.
- **Final audio**: **Auto** / **No audio** (video-only MP4, for people who want to add sound in another tool). After it's done, change it with the selector next to **Re-assemble** (結合し直す) and assemble again (the previous video stays in the gallery).
- **Narration captions (subtitles)**: check "Burn in narration captions (subtitles)" (「セリフのテロップ(字幕)を焼き込む」) to burn white captions at the bottom of the frame (a bit higher for portrait), timed to the TTS sentences (no speech recognition; it uses the timing of the synthesized sentences, so they never drift). An **SRT** with the same content is saved next to the final video (for subtitles on video sites), and an **SRT** link appears on the finished screen. After it's done, toggle them with "Captions" next to **Re-assemble**. The font is `[mv] subtitle_font` in `studio.local.toml` (empty means Noto Sans CJK JP; if that's missing, ffmpeg (libass) substitutes a font that has the characters, e.g. Meiryo on Windows). Projects without narration ignore this.

**The timeline is decided by the inputs as follows.**

| Input | Length | How scenes are cut | Scene audio |
|---|---|---|---|
| Narration + character image (song optional) | TTS length | Grouped into 5–10 seconds at sentence breaks | Character image + that scene's TTS (Ref2VA + Vocal Lock). Lip-synced to the TTS |
| Narration without a character image (voice-over) | TTS length | Same | Scenery images (Ref2VA if any, otherwise T2VA), made silent with the scene length given; the TTS (+ the song as background music) is laid on at assembly. The direction follows the narration sentences and shows no people |
| Song only | Song length | Same as Music Video (separated with Demucs, cut at silences, breaths and bars) | Generated without audio, replaced with the song at assembly |
| Neither | The length you set | The LLM splits the story into 5–10 second scenes | The audio H3 makes (ambience, sound effects) is kept as-is |

- **Narration without a character image** becomes an off-screen voice-over (the screen says so: "There is no person image, so the narration plays as an off-screen voice over the scenery"). To lip-sync, add an image with the role **Character**. With a character image, the TTS runs through the whole video, so scenes without the character can't be made.
- **When final audio is Auto**: with narration, the TTS (the song mixed in quietly as background music and cut to the TTS length; a short song is not looped); with a song only, the song; with neither, H3's audio.
- **Above 5 minutes you get a warning** (it doesn't stop you). On an RTX A4000 at Fast, one scene takes about 3.5 minutes, so a 5-minute video (about 40 scenes) takes about 2.3 hours, and 10 minutes about 4.7 hours. Time grows with the number of scenes. A PRO 6000 or 5090 takes a fraction of that. Narration length isn't known until the TTS is made, so the warning is an estimate from the character count.

The project screen on the right (progress, per-scene videos, final video, history, delete) is the same as in the Music Video tab. Each scene also shows its location, its narration (if any) and the references used. **seed, Redo, Edit prompt, pause, resume and cancel** work the same as in Music Video (a redo re-assembles automatically; an unfinished project survives a supervisor restart as paused). The finished video is `outputs/video/short_<ID>.mp4` (re-assembling gives `_2`…).

### Edit tab

Simple editing of gallery videos, images and songs: **join, cut ranges, insert in the middle, change colors, change the transitions at cuts, and swap the music**. **Source videos are never changed** (non-destructive). An edit is just settings ("which part of which clip, in what order, with what effects"), and ffmpeg (CPU) rebuilds the result. **No GPU and no running engine are needed**, so you can use it while Music Video or video generation runs.

1. Pick an **edit project** from the selector at the top, or create one with **New** (新規) and give it a name (rename and delete are here too).
2. Drop videos and images into the **Clips** (クリップ) field (outputs of the Video, Music Video and Short Video tabs, the gallery, or files on your PC). **They are added at the end.**
3. **The preview rebuilds every time** you pick a range or an action. When you're happy, **Export** (書き出し).

| Action | What it does |
|---|---|
| Clip rows | **in / out** (the part of the video to use, in seconds of the source video); for images, **duration** (3 seconds when dropped). **▲▼** to reorder, **×** to remove (the source video stays). Click a thumbnail to play from that point |
| **Delete range** | Cut from start to end and join what's before and after. Clips that overlap are split at that point (into two with different in / out from the same video) |
| **Insert at position** | Insert another video or image at the **start** position (a clip there gets split). Set the duration for images |
| **Color tone / adjust** | Tone (looks): monochrome / sepia / warm / cool / film (faded) / vignette / invert / blur. Adjust (values): saturation (0–3, 1 = unchanged) / contrast (0–3, 1 = unchanged) / brightness (-1–1, 0 = unchanged). **Apply to range** or **Apply to all**. Remove with **×** in the applied list. They stack without limit |
| **Range effects** | Act from the start to the end of the range (outside the range is unchanged): fade to black / fade from black / black / fade to white / fade from white / zoom in / zoom out (1.05–2×, toward the center) / pan right, left, down, up (scaled up by the factor, moving the visible window from edge to edge) / zoom in while panning right or left. All are good for animating inserted stills (Ken Burns). For stills that came in with black borders (square ones, etc.), set the factor high enough for the borders to disappear (1.75× or more for a square in 16:9 landscape). To separate with black, chain "fade to black" → "black" → "fade from black" |
| **Transitions** | Per cut between clips: cut / crossfade / dip to black, and duration (0.5–2 seconds, up to half the shorter adjacent clip). **Apply to cuts in range** applies one to every cut inside the selected range, using the range length. Splits from range deletes or inserts become plain cuts |
| **Fade in at start / fade out at end** | Seconds. 0 for none |
| **Audio** | Original audio / replace with song / original + song (the song is mixed at -14dB) / no audio. For the song, drop **a song from the Music tab, the gallery, or an audio file on your PC** into the field (dropping one switches original audio or no audio to "replace with song") |

**Setting a range**: type the **start** and **end** seconds (arrow keys and Tab work). Or play the preview on the right, stop at the spot you want, and press **Set start** (ここから) / **Set end** (ここまで) right under the preview (also available in the range field on the left) to set the start and end (the current range shows on the right as "range a–b s"). **◀ 1 frame** / **1 frame ▶** move the stopped position one frame (1/fps seconds) at a time. **Clear** removes the start and end. **Grab this frame** (このコマを画像に) turns the frame at the stopped position into a PNG at the source resolution, taken from the source video, and adds it to the gallery (images) (color tones and other effects are not applied; use it directly as an Image tab reference or an edit insert). **All** is 0 to the end. Click on the scale on the right (one band per clip) to play from that point; the current range is overlaid as a blue band.

**Adding from the gallery**: open the **Gallery** at the bottom right (in the Edit tab, the preview above stays visible and the gallery appears at the bottom right), then just click a video or image to add it to the end of the clips, or click a song to put it in the audio (the gallery stays open, so you can keep picking; **Back** returns to history). To insert, drop onto the insert field. **Range seconds count the plain joined time of the clips, before crossfades shorten it** (from the preview's playback position, "Set start" corrects this automatically). Deleting a range also shifts color-tone ranges by the removed amount.

**Preview and export**:

- Every action rebuilds the **preview** (a light MP4, 480 on the short side). While it's building, the video is blurred and progress shows. If you keep editing, the half-built one is cancelled and a new one starts. If it says the preview is out of date ("プレビューは古い版です"), press **Rebuild** (作り直す).
- **Export** makes an MP4 at the source resolution (`outputs/video/edit_<ID>.mp4`; `_2`… from the second time) and adds it to the gallery. It can take a few minutes (progress shows). Save it from "Last exported video" under the preview, or drop it into other tabs' input fields.
- Output size and frame rate follow **the first clip** (1024×576 at 24fps if there are only images). Videos of different sizes are scaled down and letterboxed with black.
- **Upscale (AI)** (拡大(AI アップスケール)): at the bottom of the left pane, choose a **Size** (original / 2× / 3× / 4×) and a **Method**, and the resolution is raised with AI at export only (not in the preview). Methods: **Real-ESRGAN (anime)** (any GPU; crisp lines, best for anime and illustration styles) and **RTX Video Super Resolution** (NVIDIA RTX 20 series or newer with driver 570+; faithful to the source, good for realistic footage; proprietary NVIDIA license, so it isn't bundled: you agree to NVIDIA's terms and install it) and **SeedVR2 (high quality, slow)** (an NVIDIA GPU with 6GB VRAM or more; a diffusion model that draws in fine detail — the best-looking but slow) and **RelayVSR (video only, high quality, 2×)** (NVIDIA RTX 30 series or newer with 8GB VRAM or more; draws in fine detail while looking at neighbouring frames, with a selectable strength; about 13GB). All are optional installs: the **Install** (入れる) button in the field, or `.\setup.bat --only upscale-realesrgan` / `.\setup.bat --only upscale-rtxvsr --accept-nvidia-license` / `.\setup.bat --only upscale-seedvr2` / `.\setup.bat --only upscale-relayvsr` (Linux: `./setup.sh --only ...`). The long edge is limited to 3840px. The original-size video stays in the gallery too. Making several small versions and upscaling only the good take is the fast way. See "Upscale (AI)" in docs/USAGE.en.md.

**Undo / redo**: one action is one step (up to 100 steps). It still works after a supervisor restart.

The history at the bottom right is the **list of edit projects** (click a card to open it, × to delete, **Gallery** to switch). Videos, images and songs used by an edit project **can't be deleted from the gallery**. Deleting a project leaves the exported videos in the gallery.

**Not included**: subtitle input, speed changes, picture-in-picture, fine volume control, keyframes, a mouse-draggable timeline. No presets either (each edit depends on its materials).

### Presets

The field at the top left of every tab except Edit saves input values (prompt, size, duration, STEP, model, genre and so on) under a name (Edit has no presets because every edit depends on its materials). Selecting one fills in the inputs (it doesn't generate). Dropped outputs such as reference images and songs are not included in presets.

- **Bundled presets** (image styles, social media sizes, song styles, Music Video and Short Video aspects, etc.) can't be changed. Duplicate one with **Save as** (別名で保存) and edit that.
- For your own presets: **Save** (overwrites the selected one) / **Save as** / **Rename** / **Delete**. **Export** saves them as JSON, and **Import** moves them to another PC.

### Samples

Press **Sample** under the presets field in the Short Video and Music Video tabs to list the bundled examples (`samples/<id>/`). Each card shows the finished video (playable right there), a description and the materials used. **Load** (読み込む) sets the input fields (story, aspect, quality, length, etc.) and materials (reference images, song) to match the example. It doesn't generate, so check things and then press **Make Short Video** or **Make music video** to make one under the same conditions (your current song, reference images, story, narration and character description are replaced by the sample's).

- There are two samples now: the Short Video "A Day in the Harbor Town" (story text only; no song, narration or reference images) and the Music Video "Singing on a Starry Night" (a lip-sync MV from one character image and a Music tab song, with mouths matched in the sung ranges). Tabs without samples don't show the button.
- Materials (images, songs) are copied **into the gallery once** when loaded (`outputs/samples/<id>/`). Loading the same sample again doesn't add more. Once in the gallery they behave like any other output and can be deleted (delete and reload, and they come back).
- The sample videos, images and songs are CC0 (free to use). The sample materials were generated by the author with the engines themselves (the image with MiniMax-H3-Image, the song with ACE-Step, the videos with MiniMax-H3).
- To add your own sample, place `samples/<id>/sample.json` (tab, title, description, input values, materials, video, thumbnail) along with those files (`<id>` matches the folder name). Unreadable samples or ones with missing files are skipped with a warning when the supervisor starts.

## VRAM and CPU memory management (what this app is for)

There is never enough GPU memory. Load all four engines at once and it overflows right away. So:

1. **Load what fits; if it doesn't fit, wait.** Generations queue per engine (one at a time per engine). Generations on different engines run in parallel if they fit on the GPU together. Jobs are looked at in the order received, and whatever can start, starts. But when the head of the queue is waiting for GPU space, later jobs are not let into the engine it wants to unload (so it doesn't get overtaken forever).
   - **12–24GB (`[gpu] mode` default `auto` → one engine at a time)**: only one engine on the GPU. MiniMax-H3-Image for images, MiniMax-H3 for video, ACE-Step for music.
   - **40GB and above (`auto` → several at once)**: each engine gets a VRAM allocation, passed to it at startup (`H3_PROFILE` and `H3_VRAM_LIMIT_GB` for MiniMax-H3, `H3IMG_VRAM_GB` for MiniMax-H3-Image, `ACESTEP_GPU_PROFILE` for ACE-Step). Nothing is unloaded while the allocations add up to what the GPU holds. When space runs out, idle engines are unloaded, least recently used first. Default allocations: MiniMax-H3 = half of total VRAM (up to 48GB), MiniMax-H3-Image = 35% (up to 31GB), ACE-Step = 14GB. Change them with `[components.<name>] vram_budget_gb`.
   - Work that doesn't use the GPU (Music Video separation, splitting, assembly) runs in parallel with GPU generation (up to two at a time).
2. **Swapping is automatic.** When there isn't room, the supervisor goes through these steps.
   1. Free the engine currently on the GPU. **Image and video engines are offloaded** (the model is unloaded from the GPU; the process stays). **Music is stopped** (ACE-Step has no way to unload, so the process is stopped). It can't switch while an engine is generating ("生成中のエンジンがあるので…" appears). Press again once it's done.
   2. Confirm the VRAM is free.
   3. Start or reload the next engine and wait until it's ready (the steps show in the outputs area).
3. **The bundled LLM (Gemma 4 E4B)** is a single instance held by the supervisor for prompt enhancement, lyrics, Music Video direction, writing character descriptions from images (image input) and song descriptions from listening (audio input). If asked while the GPU is generating, **it runs on CPU only to answer** (GPU generation isn't stopped). It is started on first use and **loads onto the GPU only as much as fits in the free VRAM next to the engine currently there** (the rest runs on CPU). **It is stopped right before GPU generation** to give back the VRAM, and isn't started during generation. The engines' built-in LLMs are not used.
4. **With less than 10GB of VRAM (8GB cards, etc.), memory-saving settings are applied to music automatically.** These five:
   - `ACESTEP_GPU_PROFILE=12gb` (2B model profile)
   - `ACESTEP_LM_OFFLOAD_TO_CPU=1` (keep the language model on CPU)
   - `ACESTEP_RESIDENT_COMPONENTS=none` (no resident components. Not left empty: on Windows, empty is the same as unset)
   - `ACESTEP_VAE_DECODE_CHUNK_SIZE=128` (split the final decode into small chunks)
   - `ACESTEP_QUANTIZATION=int8_weight_only` (int8 quantization)

   To change them yourself, write them in `[components.ace.env]` in `studio.local.toml`.
5. **Warning on spill into Windows "shared GPU memory".** When VRAM overflows, Windows starts using CPU memory in place of GPU memory. It doesn't stop, but it gets extremely slow. If **"VRAM があふれて共有 GPU メモリに退避しています…"** (VRAM has overflowed into shared GPU memory) appears at the top of the screen, use a smaller aspect or close other apps that use the GPU.

6. **PCs with 2 or more GPUs.** The supervisor counts VRAM on one GPU only (the first entry of `CUDA_VISIBLE_DEVICES` in the supervisor's environment, or GPU 0). By default (`[gpu] devices = "auto"`) every engine and the bundled LLM get `CUDA_VISIBLE_DEVICES=<that index>`, so they all stay on the same GPU (this prevents, for example, MiniMax-H3-Image putting its text encoder on a smaller 2nd GPU and running out of memory). The model preparation in setup runs on that same GPU too. The top bar shows "GPU in use: 0 <name>". To use another GPU, write an index such as `devices = "1"`; to not pin at all, `devices = "all"` (in `[gpu]` of `studio.local.toml`; VRAM accounting still covers one GPU). If you set `CUDA_VISIBLE_DEVICES` in the supervisor's environment or in `[components.<name>.env]`, that wins.

### Reading the usage meters

- **VRAM**: GPU memory usage (reads nvidia-smi every 2 seconds).
- **Shared GPU memory**: Windows only. Rising to about 2GB while a video is being generated is normal (the engine's working buffer). Well beyond that, VRAM is overflowing.
- **CPU memory**: total PC usage, including the engine processes. Near 32GB, quantization and the LLM slow down.

## Updating (the Studio and the engines)

**Double-click `update.bat`** in the Studio folder (from PowerShell: `.\update.bat`; Linux: `./update.sh`). **The Studio itself and every installed engine are updated in one go.**

Each engine is a **separate git clone** inside `components\`. A `git pull` in the Studio folder updates only the Studio; the engines stay as they were ("Already up to date." says nothing about the engines). `update` updates the Studio and then the engines.

**Stop the Studio first** (`Ctrl+C` in the `run.bat` window, or close that window). If it is running, `update` changes nothing, says so and ends.

```powershell
.\update.bat              # update the Studio and every installed engine
.\update.bat --check      # only look whether updates exist (no file is changed; the Studio may keep running)
.\update.bat --only h3    # only the given targets (studio, h3, h3image, ace; comma-separated)
```

A window opened by double-clicking stays open until you press a key, so you can read the result (`--no-pause` does not wait).

**What it does**

1. Takes what is new from the source, first for the Studio and then for the installed engines (MiniMax-H3, MiniMax-H3-Image, ACE-Step; the lite edition normally uses MiniMax-H3 only). Engines pointed elsewhere with `dir` in `studio.local.toml` are updated in that folder.
2. If the Studio itself was updated, installs its `requirements.txt` into the supervisor's environment (`.venv`) (the same as setup's step [2/3]; only what is missing or at the wrong version). An engine's install is run again only when its dependency files (`requirements.txt`, the install scripts) changed, and only for **engines the current edition uses that already have their environment**. It never creates environments, adds parts or downloads models (that is `setup`'s job), and asks no questions.
3. Prints a summary at the end: **what went from which version to which** (or that there were no updates). The progress is also appended to `logs\update.log`.

The messages are in Japanese. The words of the summary: 更新しました = updated, 更新はありません = already up to date, 更新があります = an update is available (`--check`), 飛ばしました = skipped (that folder was left as it was), 確かめられませんでした = could not check (the source was unreachable), 対処 = what to do (a command you can paste).

```text
== 更新の結果 ==
[スタジオ本体] 更新はありません(v3.8.0、1a2b3c4、2026-12-25)
[MiniMax-H3(動画・静止画)] 更新しました: 5d6e7f8(2026-12-12)→ 9a8b7c6(2026-12-16)、2 件の変更
    ・(subject of a change that was taken)
    ・(subject of a change that was taken)
    install のやり直し: 要りません(依存関係のファイルは変わっていません)

更新が入りました: MiniMax-H3(動画・静止画)
スタジオの起動: .\run.bat
```

(The Studio had no updates; MiniMax-H3 went from `5d6e7f8` to `9a8b7c6` with 2 changes and needed no reinstall because no dependency file changed.)

**When something cannot be taken, nothing is broken**

- **Local changes are never discarded.** Only fast-forwards are taken (the same as `git pull --ff-only`); there is no `stash` and no `reset`. In these cases the folder is **skipped**, with the reason and commands you can paste as they are (the other folders go on):
  - a file you changed is also changed by the update (changes that do not overlap are kept, and the update is taken)
  - a file with the same name as one the update adds already exists locally (files ignored by `.gitignore` are not overwritten either)
  - there are local-only commits, and the folder and its source have diverged
  - the folder is pinned to a specific version (left at `git checkout <commit>`), or is on a branch with no upstream
- **No network, or no `git`**: nothing is changed; it says so and ends.
- **Only an engine is running**: that engine is skipped (stop it and run again).
- **A file cannot be rewritten** (another app has it open, for example): what was rewritten so far is put back, and `update` says so (close that app and run again).
- **If it stops midway, run it again.** An environment update left over after the changes were taken (the supervisor's `.venv`, an engine's install) is continued.

**What `update` does not touch**

- **Models**: only the code and the Python environments are updated. When an update needs models rebuilt (noted in that engine's README / changelog), run the "only when models changed" command in the table below.
- **AivisSpeech** (a release build), **the lite edition's image and music engines** (`sdcpp`, `acecpp`; they stay at the version setup installed) and **the bundled LLM**: not targets.
- **Engines that are not installed**: none is added (that is `setup`'s job).
- **Engines without an environment yet, and engines the current edition does not use** (for example the image and music engines left on a PC that moved from the full to the lite edition): their code is updated, but their environment is not created or touched.
- **A Studio installed from a ZIP** (no `.git`): the Studio itself cannot be updated (extract the new version's ZIP again, or install it again with `git clone`). Its engines are updated.

When moving up from a version that does not have `update.bat` / `update.sh` yet, run `git pull` in the Studio folder once, and then run it.

### Updating by hand (when `update` cannot be used)

These are the steps `update` performs. For an engine, `git pull` in its folder and **run that engine's setup again** (finished steps are skipped, so it's quick).

**Stop the supervisor before updating** (`Ctrl+C` in the `run.bat` window). For engines pointed elsewhere with `dir` in `studio.local.toml`, do it in that folder.

| Engine | Folder | Update |
|---|---|---|
| MiniMax-H3 | `components\minimax-h3` | `git pull` → `.\scripts\install.bat` (Linux: `bash scripts/install.sh`) → only when models changed, `.\venv\Scripts\python.exe scripts\prepare_lowvram.py --ref` (Linux: `venv/bin/python scripts/prepare_lowvram.py --ref`; if you installed with `--no-ref`, leave out `--ref`) |
| MiniMax-H3-Image | `components\minimax-h3-image-server` | `git pull` → `uv pip install --python .venv\Scripts\python.exe -r requirements-windows.txt` (Linux: `uv pip install --python .venv/bin/python -r requirements.txt`) → only when models changed, `.venv\Scripts\python.exe scripts\prepare_models.py` (Linux: `.venv/bin/python scripts/prepare_models.py`) |
| ACE-Step | `components\ACE-Step-1.5-fast` | `git pull` → `.\setup.bat --12gb` (Linux: `./setup.sh --12gb --no-client`). If you also installed the XL models, drop `--12gb` |
| AivisSpeech | `components\AivisSpeech-Engine` | Not git (a release build). Delete the folder and run the Studio's `setup` again to download it fresh |
| Creator agent | `creator_agent\` (bundled) | Updated together with the Studio (`update`, or `git pull` → `setup --no-models` below). The `components\agent` folder from v2.4 and earlier is no longer used and can be deleted |

For example, to update MiniMax-H3 on Windows:

```powershell
cd components\minimax-h3
git pull
.\scripts\install.bat
cd ..\..
```

- Whether the models changed is noted in that engine's README / changelog. When in doubt, just run the preparation command (finished items are skipped in seconds).
- If `git pull` stops because of local changes ("手元の変更があるので…"), something in that folder was modified by hand. Check with `git status`, then `git stash` or revert the changes.

**Updating the Studio itself**:

```powershell
git pull
.\setup.bat --no-models
```

`--no-models` updates the supervisor's environment (`.venv`), clones any missing engines, and checks each engine's environment (quick if already done). Engine models are left alone. (`update` does not run setup: it only installs `requirements.txt` into the supervisor's environment, and does not clone anything missing or rebuild environments. Use this `setup --no-models` for that.)

setup keeps the edition (full or lite) that is installed (if the full engines are installed, it does not ask about the lite edition). A PC that an earlier setup switched to the lite edition can go back with `setup.bat --full` (Linux: `./setup.sh --full`). This removes the LITE marker and the `[edition]` and `H3_PROFILE` lines setup wrote; the full engines and weights already installed are reused, and missing ones are installed. `--full` first shows what is missing and how much it will download, and asks (Enter = no; `--yes` skips the question). On a PC that was lite from the start this is a large download: about 123GB for images, 15GB for music and 152GB for video int8 (about 85GB with `--no-ref`).

To move from v2.x to v3.0.0, the video engine is updated too and the standard setup's weights are added, so follow "[Upgrading (v2.x to v3.0.0)](#upgrading-v2x-to-v300)".

**To reinstall an engine**, delete its folder and run `setup` again (only the deleted folder is set up from cloning onward). setup never deletes folders pointed to by `dir` in `studio.local.toml`; delete those yourself.

## Using it from an AI agent (optional)

AI agents such as Claude Code and Claude Desktop can also drive the studio with plain-language instructions (MCP server, prototype). This is separate from the "Agent" button at the top right (the bundled creator agent) and does not need `setup --agent`. **If you do not use it, there is nothing to do** (the studio works the same).

One-time setup:

1. Run this in the studio folder. It prints the steps with this PC's paths filled in (whether the MCP package is installed, the one line that registers the server with Claude Code, and an example Claude Desktop config).

   Linux:

   ```bash
   .venv/bin/python agent/mcp_server.py --setup
   ```

   Windows (PowerShell):

   ```powershell
   .venv\Scripts\python.exe agent\mcp_server.py --setup
   ```

2. If `[1]` says "not installed", install the MCP package (`mcp`) with the printed command. PCs where setup's creator-agent question was answered "yes" already have it.
3. For Claude Code, run the `claude mcp add -s user yuzu-studio -- …` line from `[2]` once. **It works in conversations started after that** (a conversation already in progress does not gain the tools). For Claude Desktop, put the `[3]` config into the settings file and restart the app.

Start the studio before using it (`run.sh` / `run.bat`), then ask something like "With YUZU Creator Studio, make a music video of the person in this image singing." To use `check_character` (checks by numbers that the person matches the reference image), also install the face-check tool (`./setup.sh --only facecheck`, on Windows `.\setup.bat --only facecheck`; see "Face check" in the [usage guide](docs/USAGE.en.md)). For the tool list, environment variables and more, see [agent/README.en.md](agent/README.en.md).

## Configuration

`studio.toml` holds the defaults (included in the repository). Put settings for your own PC in **`studio.local.toml`** (not tracked by git; only the keys you write override the defaults. See `studio.local.toml.example`).

| Key | Meaning |
|---|---|
| `host` / `port` | Where the supervisor listens. Default `127.0.0.1` / `8700`. Not exposed to other PCs (first release) |
| `components_dir` | Where engines are cloned. Default `components` |
| `dir` in `[components.<name>]` | Points directly at an engine's location. When set, cloning and model downloads are skipped |
| `enabled` (same section) | `false` disables that engine (e.g. you don't need music) |
| `port` (same section) | The engine's port (change it on conflicts) |
| `env` (same section) | Environment variables passed to the engine. Written as `[components.h3.env]` |
| `port` / `tools_dir` in `[llm]` | Port of the bundled LLM (llama-server; default 8701) and its download folder |
| `gpu` in `[llm]` | Where to load the bundled LLM. `auto` (as much as fits on the GPU) / `off` (CPU only) / `all` / number of layers |
| `resident` in `[llm]` | Load the bundled LLM onto the GPU at startup and keep it there; the engines get only the remaining VRAM (the agent answers at once even during generation, at the cost of somewhat slower video: you choose agent quality or generation time). `off` (default) / `auto` (by total VRAM: a 12GB card runs `model = "26b-a4b"` without expert cache in about 4GB, a 16GB card in about 7GB; E4B / 12B are loaded fully) / the GiB to give the LLM. Combinations that leave the engines less than 6GB (12GB + E4B, say) are refused and the studio runs as before. 26B A4B needs 32GB of RAM. The engine panel shows a "Resident on GPU" tag. In a dev-box emulation on 2026-12-17, 16GB + 26B A4B cost nothing in video time and 12GB + 26B A4B cost +14% per music-video scene (not yet confirmed on a real card) |
| `gguf` / `llama_server` / `mmproj` in `[llm]` | When set, those files are used instead of downloading (`mmproj` is the projector file that reads images and audio. Empty means search automatically, and if none is found, download it once for "From image" / "From song") |
| `mode` in `[gpu]` | `auto` (several at once if total VRAM is 40GiB or more, otherwise one engine at a time) / `exclusive` (one engine at a time) / `share` (several at once) |
| `devices` in `[gpu]` | On PCs with 2 or more GPUs, which GPU the engines run on. `auto` (pin every engine to the one GPU the supervisor counts VRAM on) / `all` (don't pin) / an index such as `"1"` |
| `free_cpu_engines` in `[gpu]` | Whether to stop idle text-to-speech (AivisSpeech) and the bundled LLM before a GPU job to free RAM. `auto` (only on PCs with under 32GiB of RAM) / `always` / `never` |
| `vram_budget_gb` in `[components.<name>]` | That engine's VRAM allocation (GB) when several are loaded at once |
| `tools_python` in `[mv]` | Python that runs the Music Video audio processing (Demucs, librosa). Empty means `components/mvtools/.venv` created by setup |
| `device` in `[mv]` | Where vocal separation runs. Default `cpu` (runs in parallel with GPU generation) |
| `subtitle_font` in `[mv]` | Font for Short Video narration captions. Empty means Noto Sans CJK JP (if missing, libass substitutes a font with the same glyphs; on Windows, `"Meiryo"` etc.) |
| `tools_dir` / `max_edge` / `rtxvsr_quality` / `relayvsr_strength` in `[upscale]` | Where the Edit tab's upscaling tools live (default `components/upscale`) / upper limit of the long edge after upscaling (default 3840px) / RTX Video Super Resolution quality (default `ULTRA`) / how strongly RelayVSR draws in detail (0 to 1, default 0.6) |

Engine names are `h3` / `h3image` / `ace` / `aivis`.

## Troubleshooting

- **You cannot tell where setup stopped**: the progress is appended to `logs\setup.log` (Linux: `logs/setup.log`). Just above the last "===== 終わり … 終了コード N =====" line you find the step that stopped and why (the engines' own scripts print only to the screen). The previous setup.bat could wipe its last messages off the screen in Windows Terminal (fixed on 2026-11-28).
- **An engine shows "Error"**: open "Log" on that row. The same content is in `logs\<name>.log` (`logs/h3.log`, etc.). If the model or environment is missing, run setup again.
- **"The Python environment of ... is incomplete (module uvicorn is missing)"**: that engine's virtual environment was only partly installed (its log has `No module named ...`). Stop the studio, then run `.\setup.bat --only <name>` (Linux: `./setup.sh --only <name>`). The name (h3 / h3image / ace, etc.) is in the message.
- **Port already in use**: another app is using one of 8700 (supervisor), 8701 (bundled LLM), 8611 (video), 8633 (image), 8001 (music) or 10101 (TTS). Stop it, or change the port in `studio.local.toml`.
- **The "VRAM があふれて…" warning appears**: lower the aspect (size, resolution). Close other GPU apps (video playback in the browser, games, other generation tools).
- **"Cancel" doesn't stop right away**: cancel **stops after the current step**. For music, the language model (LM) stage and the final decode may not stop mid-way.
- **Externally running engines are not stopped**: the supervisor only stops what it started. If a separately started engine is already listening on the port, it is used as-is and never stopped (the screen shows "external"). Image and video engines can be unloaded from the GPU even when external, but ACE-Step has no way to unload and can only be stopped. When an external ACE-Step is on the GPU and a swap is needed, the next engine coexists without stopping it if the GPU has room for it (roughly: video 12GB, image 13.5GB, music 14GB + 1GB); otherwise it refuses with "can't coexist" ("同居できません"). In that case, stop it yourself first, or write a different `port` in `[components.ace]` in `studio.local.toml` so the supervisor starts its own.
- **Not enough CPU memory**: if it crashes during video preparation (quantization), close other apps. Under 32GB, video and the bundled LLM are tight. On PCs with under 32GiB of RAM, before a GPU job (image, video, music, or a Music Video / Short Video scene) the studio stops idle AivisSpeech (started by the studio and not speaking) and the bundled LLM (not in use); the job shows "Freeing memory (stopping text-to-speech and the bundled LLM)", and both restart the next time they are needed. Choose `"auto"` (default) / `"always"` / `"never"` with `[gpu] free_cpu_engines` in `studio.local.toml`. The bundled LLM also has a row in the engine panel (Stopped / Starting / Ready (GPU / CPU), RAM) with a **Stop** button.
- **"Video (MiniMax-H3) had exited (possibly out of RAM). Last log lines: …"**: the engine process ended in the middle of a job (usually the OS killed it for lack of RAM, e.g. the log stops in the middle of "Loading checkpoint shards"). The studio marks the engine stopped and **restarts it and tries once more automatically** (Music Video / Short Video scenes and Image / Video / Music jobs). If it exits again, the job fails. Close other apps to free RAM, then retry or resume. The job's detailed log (`log_tail`) holds the end of the engine log.
- **The Music Video tab says the MV audio tools were not found** (set up with `--no-mv`, or with an older setup): press **Install tools (about 1.3GB)** on the tab, or install them with `.\setup.bat --only mvtools` (Linux: `./setup.sh --only mvtools`). If you already have a Python with Demucs and librosa, set it in `[mv] tools_python` and skip the install.
- **"The MiniMax-H3 cache for the reference modes (transformer_ref_int8, about 32GB) is missing" appears** (the same notice also appears above the Music Video and Short Video tabs and on the Video tab for Ref2VA and stills with references; on the Music Video tab, **Make music video** is disabled): on Windows and on PCs with less than 48GB of RAM, the engine streams its weights from the quantized cache files, so the reference modes (music videos, short videos that use reference images, and the Video tab's Ref2VA / Ref2I) need this cache (short videos without reference images don't, even with narration only). Engines installed by setup have it, but an engine you already had (set in `dir`, or found by setup) may not. If you installed with `--no-ref`, you don't have it either (this cache is exactly what `--no-ref` skips). Build it once:
  1. Stop the studio (`Ctrl+C` in the `run.bat` window). This frees RAM; building it does not use the GPU.
  2. In PowerShell, run `cd <h3 folder>; .\venv\Scripts\python.exe scripts\prepare_lowvram.py --ref` (on Linux, `cd <h3 folder> && venv/bin/python scripts/prepare_lowvram.py --ref`). The h3 folder is `dir` under `[components.h3]` in `studio.local.toml`; if it isn't set, it's `components\minimax-h3` in the studio folder (for example `C:\h3-creator-studio\components\minimax-h3`). The on-screen notice and the error show the exact command for this PC.
  3. It downloads transformer_ref (66GB) one shard at a time, quantizes each shard and deletes it, and writes about 32GB to `models\prequant\transformer_ref_int8`. It needs about 37GB of free disk, takes hours depending on your connection, and works with 16GB of RAM. Caches that already exist (such as the main `transformer_int8`) are skipped. Interrupting it is safe: just run the same command again (the partly built reference-mode cache is then rebuilt from the start).
  4. When it's done, start the studio with `run.bat` and press **Resume** on the failed project. The song analysis and direction are kept; only the scenes are redone (if it was refused before it started, just make it again).
  5. Alternatively, run `.\setup.bat --only h3` (`./setup.sh --only h3` on Linux). It checks the caches, asks "いま作りますか?" (build them now?), and runs the same command.
- **Music Video / Short Video / "From reference" fails with "CUDA out of memory. Tried to allocate 6.87 GiB … 6.88 GiB allowed"** (Windows; reported on 8GB, 12GB and 16GB cards): by default the video engine reads reference images upscaled to a 2048px short edge, and on Windows that attention step allocates about 6.9GB at once (Windows builds of PyTorch appear to lack the memory-saving path the Linux builds use; on Linux the same work peaks at 7GB even under a 16GB Windows-like cap). The studio now sets `H3_REF_IMAGE_SHORT_EDGE=768` on cards under 14GB (any OS) and `1024` on Windows cards of 14GB and up, so this no longer happens after updating (768 is what ran the Music Video on an RTX 4060 Laptop 8GB; memory falls with the square of the upscale, so 1024 needs about 1/16). If it still happens, write `H3_REF_IMAGE_SHORT_EDGE = "768"` under `[components.h3.env]` in `studio.local.toml` (slightly less reference detail; smaller is faster). 6GB cards are untested on real hardware (a Linux emulation with a 6GB cap passed, but it cannot reproduce the heavier Windows attention step).
- **Setup printed 「原本を削除できません…」 (cannot delete the source) / the disk shrank more than expected**: the video engine's preparation fetches the bf16 shards (about 4.6GB each) one at a time, quantizes them and deletes each one, but on Windows a Defender scan or the search indexer can hold the file so the delete fails and the shard is left behind (the cache itself is fine). A current engine deletes them again at the end, and setup, on its next run, removes snapshot folders of versions no longer in use (`snapshots\\<hash>` fetched before the publisher updated the model; not the one named in `refs\\main`) and the shards whose int8 cache is complete (`%USERPROFILE%\.cache\huggingface\hub\models--MiniMaxAI--MiniMax-H3\snapshots\...\transformer` and `transformer_ref`, files named `diffusion_pytorch_model-*.safetensors`), printing how many GB it freed. The original text encoder (the `model-*-of-00014.safetensors` files under `text_encoder` in the same place, 14 files, 66.7GB; the video engine fetches all of it on its first start if the image engine is absent) is deleted too, on any OS, when the video engine has the quantized one (`models\prequant\te_bnb-4bit_prune1`) and the image engine does not need it (it has the quantized one, or is not installed). On PCs with 70GB (decimal) or more of total VRAM (the 80gb / 96gb tiers), which build the text encoder from the bf16 original without pruning it, setup does not offer to delete the original and keeps it. If you delete them by hand, delete only those files, with the engine and the studio stopped (keep the small `.json`, `vae` etc.).
- **Image generation fails with "The image engine (MiniMax-H3-Image) has not finished preparing its models (the text encoder is missing)"** (the Image tab shows the same note): setup was stopped midway, or an engine that was already there was accepted without its models being prepared. Stop the studio, then run `.\setup.bat --only h3image` (Linux: `./setup.sh --only h3image`) to the end (preparing the text encoder downloads about 57GB).
- **The first image takes over an hour / downloads keep going** (RAM fills up repeatedly): MiniMax-H3-Image's main-model cache (per step count, about 11GB) is missing, so the first generation fetches the bf16 model (about 62GB) one shard at a time and quantizes it. Earlier versions of setup did not build this cache. If you wait, it is fast afterwards (the job shows "Building the main-model cache (first time only)"). To build it ahead, stop the studio and run in PowerShell `cd <h3image folder>; .\.venv\Scripts\python.exe scripts\prepare_models.py --build-cache 6` (Linux: `cd <h3image folder> && .venv/bin/python scripts/prepare_models.py --build-cache 6`; uses the GPU). `.\setup.bat --only h3image` also checks and builds it. If you use 2 or 6 steps, list those too.
- **A job says "GPU の空きを待っています"** (waiting for free GPU): another engine is generating and the next one can't load until it finishes. It starts automatically when that's done (you can also cancel).
- **setup failed partway**: the failed step and a command to redo just that step are shown on screen. Fix the cause and run setup again to continue from there.
- **Reporting problems**: open an issue at [GitHub Issues](https://github.com/animede/h3-creator-studio/issues). What to gather is listed in [docs/USAGE.en.md, "Reporting a problem"](docs/USAGE.en.md#reporting-a-problem).

## Uninstall

setup puts almost nothing outside the cloned folder.

1. Stop the studio (`Ctrl+C` in the `run.bat` window) and **delete the cloned folder (such as `C:\h3-creator-studio`) as a whole**. The engines (`components\`), the bundled LLM (`components\llm`), the Music Video audio tools (`components\mvtools`), your outputs (`outputs\`), the logs (`logs\`) and the supervisor's environment (`.venv\`) are all inside it. Move any outputs you want to keep out of `outputs\` first. If you pointed `dir` or `components_dir` in `studio.local.toml` elsewhere, delete that too.
2. What remains outside the folder can be removed by hand if you don't need it.
   - **uv** (the Python tool): on Linux `~/.local/bin/uv`; on Windows either the winget package (`winget uninstall --id astral-sh.uv`) or `%USERPROFILE%\.local\bin\uv.exe`. `uv python dir` and `uv cache dir` show where the Python it installed and its cache live (`uv cache clean` empties the cache).
   - **The Hugging Face cache**, used by the video and image engines when they download models: `~/.cache/huggingface` on Linux, `%USERPROFILE%\.cache\huggingface` on Windows.
   - **The Demucs weights** (Music Video audio tools), in the torch cache: `~/.cache/torch` on Linux, `%USERPROFILE%\.cache\torch` on Windows.
   - Git, Python and ffmpeg (installed with winget) are general tools; remove them with `winget uninstall` if nothing else uses them.

## Layout

```
h3-creator-studio/
├── README.md / README.en.md  This document (Japanese / English)
├── docs/USAGE.md / docs/USAGE.en.md  User guide (also shown in the in-app Help window; Japanese / English)
├── docs/img/              Images for the docs (screen example and sample GIFs)
├── setup.bat / setup.sh   Setup (installs uv, then calls scripts/setup.py)
├── run.bat / run.sh       Starts the supervisor
├── scripts/setup.py       Clones the engines and prepares their environments and models (calls each engine's own scripts)
├── agent/                 For using the studio from AI agents (MCP server and skill; optional, not needed otherwise)
├── creator_agent/         The bundled creator agent (YUZU Creator Agent: drives the MCP through conversation; skills/ is CC BY-NC-SA)
├── studio/                The supervisor (FastAPI): engine start / stop, swapping, memory monitoring, jobs, LLM, Music Video / Short Video projects, editing
├── studio/mvtools/        Music Video / Short Video audio processing (vocal separation, scene splitting; run with the Python in components/mvtools)
├── presets/               Bundled presets (one JSON per tab)
├── samples/               Bundled samples (per `<id>/`: sample.json, the finished video, a thumbnail, the image and song used. CC0)
├── web/                   The UI (plain HTML / JavaScript / CSS, no build step)
├── studio.toml            Default settings
├── studio.local.toml      Your settings (not tracked by git)
├── studio.local.toml.example  Example of your settings
├── pyproject.toml / requirements.txt  Python dependencies of the supervisor
├── LICENSE / NOTICE       Apache-2.0, and the record of ported files and third-party software used
├── components/            Cloned engines (each an independent git repository; not tracked by git), llm (the bundled LLM), mvtools (the audio-processing environment) and upscale (the Edit tab's upscaling tools)
├── outputs/               Outputs and the ledger (studio.db) (not tracked by git)
├── logs/                  Engine logs (not tracked by git)
├── tests/                 Tests (`python -m unittest discover -s tests -t .`)
└── docs/SPEC.md           Specification
```

## Credits

- **This app**: © 2026 YUZUKI (ゆずき, GitHub: animede). Code under the Apache License 2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)).
- **[MiniMax-H3 / MiniMax-H3-Image](https://huggingface.co/MiniMaxAI)** (MiniMax): models for video, audio, stills and images. The model weights are under the MiniMax Community License (free for non-commercial use; commercial use allowed up to $20M annual revenue, credit required; check the official model cards). This app runs [Diffusers_minimax-h3](https://github.com/animede/Diffusers_minimax-h3) and [minimax-h3-image-server](https://github.com/animede/minimax-h3-image-server) as engines (Diffusers_minimax-h3 is Apache-2.0, minimax-h3-image-server is MIT).
- **[ACE-Step](https://github.com/ace-step/ACE-Step)** (ACE Studio / StepFun): music model (MIT). The engine is [ACE-Step-1.5-fast](https://github.com/animede/ACE-Step-1.5-fast) (MIT).
- **[ACE Music](https://acemusic.ai)** v1 Flash (optional music engine; used only when installed with setup --only acemusic): the weights are under the [ACE Music v1 Flash Community License](https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/blob/main/LICENSE) (not Apache or MIT; see "ACE Music v1 Flash" above). The engine is [acemusic.cpp](https://github.com/ServeurpersoCom/acemusic.cpp) (MIT); the GGUF files are from [Serveurperso/ACE-Music-V1-Flash-GGUF](https://huggingface.co/Serveurperso/ACE-Music-V1-Flash-GGUF).
- **[AivisSpeech-Engine](https://github.com/Aivis-Project/AivisSpeech-Engine)** (Aivis Project): text-to-speech (LGPL-3.0; only called over HTTP as a separate process, not embedded). Voice models (aivm) follow their respective authors' terms.
- Others: [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) and Google's Gemma 4 (the bundled LLM. The GGUF (Gemma 4 E4B, UD-Q4_K_XL) is downloaded by `setup --llm`, or on first use, from [unsloth/gemma-4-E4B-it-GGUF](https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF), and the image/audio projector from [ggml-org/gemma-4-E4B-it-GGUF](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF). It is governed by the [Gemma Terms of Use](https://ai.google.dev/gemma/terms) and their Prohibited Use Policy; downloading and using it means accepting them), [Demucs](https://github.com/facebookresearch/demucs) (MIT), [librosa](https://librosa.org/) (ISC), [ffmpeg](https://ffmpeg.org/) (LGPL/GPL; the one on PATH is used).

The copyright and credits for the main engines are also shown at the bottom of the screen.

## License

Apache License 2.0 ([LICENSE](LICENSE)). © 2026 YUZUKI (ゆずき). When redistributing, keep the copyright notice and [NOTICE](NOTICE) (Apache-2.0 Section 4).

- **Companies and sole proprietors using it for profit**: a short note via an Issue or X ([@uzuki425](https://x.com/uzuki425)) would be appreciated. This is a request, not a condition (no permission is needed).
- **Building a new application on this code**: keep NOTICE (Apache-2.0 Section 4(d)) and show the credit "Based on YUZU Creator Studio by YUZUKI" in its documentation and, if it has one, on its About screen. Keep the copyright line at the top of each file. Engines and models follow their own licenses. The Music Video scene splitting and direction assembly (`studio/mvtools/`, `studio/mvscript.py`, `studio/mvclip.py`, `studio/mvdescribe.py`, `studio/mvsub.py`) are ported from the same author's [Minimax-H3-lipsync-mv](https://github.com/animede/Minimax-H3-lipsync-mv) (Apache-2.0) ([NOTICE](NOTICE)).

## Acknowledgments

- The [MiniMax-H3 / MiniMax-H3-Image](https://huggingface.co/MiniMaxAI) (MiniMax) models and their diffusers support.
- [minimax-h3 (Diffusers_minimax-h3)](https://github.com/animede/Diffusers_minimax-h3), [minimax-h3-image-server](https://github.com/animede/minimax-h3-image-server), [ACE-Step-1.5-fast](https://github.com/animede/ACE-Step-1.5-fast) (uses the original ACE-Step's published models).
- [AivisSpeech-Engine](https://github.com/Aivis-Project/AivisSpeech-Engine) (Aivis Project).
- [llama.cpp](https://github.com/ggml-org/llama.cpp) and Google's Gemma 4 (the bundled LLM).
- [Demucs](https://github.com/facebookresearch/demucs) (Meta, vocal separation) and [librosa](https://librosa.org/) (scene splitting).
