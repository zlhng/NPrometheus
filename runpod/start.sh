#!/usr/bin/env bash
# Start the NPrometheus model servers on a RunPod GPU pod.
#
# Pod: "RunPod PyTorch" template (any CUDA 12 image with Python 3.10+), 48 GB GPU
# (L40S / RTX 6000 Ada / A6000) or larger. Expose HTTP ports 8001,8002,8003.
# Volume: at least 120 GB, mounted at /workspace (kept when the pod is stopped).
#
#   export API_KEY=...            # same value as CHAT_API_KEY in the OCI .env
#   bash /workspace/NPrometheus/runpod/start.sh
#
# The first run installs vLLM into /workspace/venv and downloads the models into
# /workspace/hf (about 15-25 min); later starts take 2-5 min while the models load.
# Logs: /workspace/logs/{chat,embed,rerank}.log
set -euo pipefail

: "${API_KEY:?set API_KEY (the key clients must send; CHAT_API_KEY on the OCI server)}"

CHAT_MODEL=${CHAT_MODEL:-Qwen/Qwen3.8-27B}
EMBED_MODEL=${EMBED_MODEL:-Qwen/Qwen3-Embedding-4B}
RERANK_MODEL=${RERANK_MODEL:-Qwen/Qwen3-Reranker-0.6B}
# Must match NUM_CTX on the OCI server.
MAX_MODEL_LEN=${MAX_MODEL_LEN:-32768}
# "fp8" quantizes the chat model on load (halves its memory); empty = full precision.
CHAT_QUANT=${CHAT_QUANT:-fp8}
# Fractions of GPU memory per server (weights + cache). Defaults fit a 48 GB GPU;
# on an 80 GB GPU try 0.60 / 0.20 / 0.08 with Qwen3-Embedding-8B.
CHAT_MEM=${CHAT_MEM:-0.68}
EMBED_MEM=${EMBED_MEM:-0.20}
RERANK_MEM=${RERANK_MEM:-0.07}
VLLM_VERSION=${VLLM_VERSION:-}   # empty = latest

export HF_HOME=/workspace/hf
VENV=/workspace/venv
LOGS=/workspace/logs
mkdir -p "$HF_HOME" "$LOGS"

if [ ! -x "$VENV/bin/vllm" ]; then
  echo "installing vLLM into $VENV (first run only)..."
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip
  "$VENV/bin/pip" install "vllm${VLLM_VERSION:+==$VLLM_VERSION}"
fi

pkill -f "vllm serve" 2>/dev/null || true
sleep 2

wait_ready() {  # port name
  echo -n "waiting for $2 on :$1 "
  for _ in $(seq 1 360); do
    if curl -sf -H "Authorization: Bearer $API_KEY" "http://127.0.0.1:$1/v1/models" >/dev/null; then
      echo " ready"; return 0
    fi
    if ! pgrep -f "vllm serve.*--port $1" >/dev/null; then
      echo " FAILED, see $LOGS/$2.log"; tail -n 30 "$LOGS/$2.log"; exit 1
    fi
    echo -n "."; sleep 5
  done
  echo " timed out, see $LOGS/$2.log"; exit 1
}

# Started one at a time: vLLM sizes its cache from the memory that is free at start.
nohup "$VENV/bin/vllm" serve "$CHAT_MODEL" --port 8001 --api-key "$API_KEY" \
  --max-model-len "$MAX_MODEL_LEN" --gpu-memory-utilization "$CHAT_MEM" \
  ${CHAT_QUANT:+--quantization "$CHAT_QUANT"} --limit-mm-per-prompt '{"image": 1}' \
  > "$LOGS/chat.log" 2>&1 &
wait_ready 8001 chat

nohup "$VENV/bin/vllm" serve "$EMBED_MODEL" --port 8002 --api-key "$API_KEY" \
  --runner pooling --max-model-len 8192 --gpu-memory-utilization "$EMBED_MEM" \
  > "$LOGS/embed.log" 2>&1 &
wait_ready 8002 embed

nohup "$VENV/bin/vllm" serve "$RERANK_MODEL" --port 8003 --api-key "$API_KEY" \
  --runner pooling --max-model-len 8192 --gpu-memory-utilization "$RERANK_MEM" \
  --hf-overrides '{"architectures": ["Qwen3ForSequenceClassification"], "classifier_from_token": ["no", "yes"], "is_original_qwen3_reranker": true}' \
  > "$LOGS/rerank.log" 2>&1 &
wait_ready 8003 rerank

POD=${RUNPOD_POD_ID:-<pod-id>}
cat <<EOF

All three model servers are up. Put these in the OCI server's .env:

CHAT_URL=https://$POD-8001.proxy.runpod.net/v1
EMBED_URL=https://$POD-8002.proxy.runpod.net/v1
RERANK_URL=https://$POD-8003.proxy.runpod.net/v1
CHAT_API_KEY=<the API_KEY you set here>
EOF
