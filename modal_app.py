"""Modal deployment: Qwen3-Coder-30B-A3B (FP8) behind vLLM's OpenAI-compatible server.

Stateless model server only: no repo, no git, no credentials beyond its own API key.

Setup (once):
    modal secret create qwen-bridge QWEN_BRIDGE_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
    modal deploy modal_app.py
"""

import subprocess

import modal

MODEL = "Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8"
SERVED_NAME = "qwen-coder"
PORT = 8000
MAX_MODEL_LEN = 32768  # L40S: ~31 GB weights + ~12 GB KV cache

image = (
    modal.Image.from_registry("vllm/vllm-openai:v0.11.0")
    .entrypoint([])
    .env({"HF_HUB_ENABLE_HF_TRANSFER": "1", "HF_HOME": "/cache/hf"})
)

hf_cache = modal.Volume.from_name("qwen-bridge-hf-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("qwen-bridge-vllm-cache", create_if_missing=True)

app = modal.App("qwen-bridge")


@app.function(
    image=image,
    gpu="L40S",
    scaledown_window=120,  # short idle tail; `qb warm` absorbs cold starts
    timeout=60 * 30,
    volumes={"/cache/hf": hf_cache, "/root/.cache/vllm": vllm_cache},
    secrets=[modal.Secret.from_name("qwen-bridge", required_keys=["QWEN_BRIDGE_KEY"])],
    max_containers=1,
)
@modal.concurrent(max_inputs=4)
@modal.web_server(port=PORT, startup_timeout=60 * 15)
def serve():
    import os

    cmd = [
        "vllm", "serve", MODEL,
        "--served-model-name", SERVED_NAME,
        "--host", "0.0.0.0",
        "--port", str(PORT),
        "--api-key", os.environ["QWEN_BRIDGE_KEY"],
        "--max-model-len", str(MAX_MODEL_LEN),
        "--gpu-memory-utilization", "0.92",
        "--enable-prefix-caching",
        "--enable-prompt-tokens-details",  # report cached prompt tokens in usage
        "--max-num-seqs", "4",
        "--uvicorn-log-level", "warning",
    ]
    subprocess.Popen(cmd)
