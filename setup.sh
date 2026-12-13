#!/usr/bin/env bash
# YUZU Creator Studio のセットアップ(Linux)。uv を用意し、管理役の .venv を作って、scripts/setup.py に渡す。
#
#   ./setup.sh                  # エンジンの取り込み + 環境 + モデル + MV の音声処理の道具(スタジオ全体でディスクに残る量: 動画が int8 だけ(従来の流れ)なら約 157GB(求める空きは 165GB。--no-ref は約 125GB / 130GB)、VRAM 28GiB 以上のフル版で動画を標準の構成の 4bit だけにすると約 104GB(求める空きは 110GB)、最高画質も入れる(--h3-best)と約 191GB(求める空きは 195GB。--no-ref は 160GB)。ダウンロードは 4bit だけで約 172GB、最高画質も約 325GB、int8 だけで約 290GB で、取得しながら量子化して元を消す。回線次第で数時間)
#   ./setup.sh --no-models      # 環境だけ(モデルは後で)
#   ./setup.sh --only h3,ace    # 指定したエンジンだけ
#   ./setup.sh --only h3 --h3-high48   # 動画(h3)の高画質(48GB)の重みを足す(既定では入れない。約 38GB を取得して変換、残るのは約 20GB)
#   ./setup.sh --llm            # 同梱 LLM(約 5GB)も先に取得する
#   ./setup.sh --no-mv          # MV の音声処理の道具(Demucs + librosa、CPU 版 torch。約 1.3GB。既定で入れる)を入れない
#   ./setup.sh --only mvtools   # その道具だけ
# 何度実行してもよい。済んでいる所は飛ばし、途中で止まっても続きから進む。
set -e
cd "$(dirname "$0")"

UV_NEW=0
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  echo "[1/3] uv を入れます"
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://astral.sh/uv/install.sh | sh
  else
    echo "curl も wget も見つかりません。どちらかを入れてからやり直してください(例: sudo apt install curl)" >&2
    exit 1
  fi
  UV_NEW=1
else
  echo "[1/3] uv: $(uv --version)"
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "uv を入れましたが見つかりません。ターミナルを開き直して ./setup.sh をもう一度実行してください。" >&2
  exit 1
fi

echo "[2/3] 管理役の Python 環境(.venv)"
if [ ! -x .venv/bin/python ]; then
  uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python -r requirements.txt

echo "[3/3] エンジンの取り込みと準備"
rc=0
.venv/bin/python scripts/setup.py "$@" || rc=$?

if [ "$UV_NEW" = "1" ]; then
  echo
  echo "============================================================"
  echo " 今回 uv を新しく入れました。"
  echo " このターミナルで uv コマンドを自分で使うなら、ターミナルを"
  echo " 開き直してください(./run.sh だけなら、このままで動きます)。"
  echo "============================================================"
fi
exit "$rc"
