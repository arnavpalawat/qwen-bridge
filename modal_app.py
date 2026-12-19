"""Modal deployment: abliterated Qwen3-Coder-30B-A3B, FP8, behind vLLM's OpenAI-compatible server.

Stateless model server only: no repo, no git, no credentials beyond its own API key.

Setup (once, on the active Modal profile):
    modal secret create qwen-bridge QWEN_BRIDGE_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
    modal run modal_app.py::quantize     # one-time: BF16 (61 GB) -> FP8 (~31 GB) into a Modal volume
    modal deploy modal_app.py            # serve it

Weights: huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated (Apache-2.0), pinned to a
commit. It ships only BF16, which does not fit an L40S, so `quantize` converts it once with
llm-compressor's model-free PTQ (shard by shard, no transformers model load, CPU only).
"""

import subprocess

import modal

SOURCE_REPO = "huihui-ai/Huihui-Qwen3-Coder-30B-A3B-Instruct-abliterated"
SOURCE_REVISION = "b84c58d52ac44041774fe9542e1943e4d971b5f4"  # pinned; bump deliberately
SCHEME = "FP8_DYNAMIC"  # FP8 per-channel weights, dynamic per-token activations (native on Ada/L40S)
# Model-free PTQ quantizes every `.weight` except *norm modules unless ignored. Keep the
# embeddings, output head and the MoE router gates (128-way, small, precision-sensitive) in BF16.
IGNORE = ["lm_head", "model.embed_tokens", r"re:.*mlp\.gate$"]

MODELS_DIR = "/models"
MODEL_DIR = f"{MODELS_DIR}/qwen3-coder-30b-a3b-abliterated-fp8"
MARKER = "QB_SOURCE.json"  # written last; its presence means the conversion completed

SERVED_NAME = "qwen-coder"
PORT = 8000
MAX_MODEL_LEN = 32768  # L40S: ~31 GB weights + ~12 GB KV cache

# vLLM 0.34.0 reads compressed-tensors 0.17.x; llmcompressor 0.12.0.3 writes 0.17.1. Keep paired.
# Pip-installed rather than the vllm/vllm-openai registry image: Modal cannot detect that image's Python.
serve_image = modal.Image.debian_slim(python_version="3.12").uv_pip_install("vllm==0.34.0")
quant_image = modal.Image.debian_slim(python_version="3.12").pip_install("llmcompressor==0.12.0.3")

hf_cache = modal.Volume.from_name("qwen-bridge-hf-cache", create_if_missing=True)
models = modal.Volume.from_name("qwen-bridge-models", create_if_missing=True)
vllm_cache = modal.Volume.from_name("qwen-bridge-vllm-cache", create_if_missing=True)

app = modal.App("qwen-bridge")


@app.function(
    image=quant_image,
    cpu=8,
    memory=65536,
    timeout=60 * 60 * 3,
    volumes={"/cache/hf": hf_cache, MODELS_DIR: models},
    env={"HF_HOME": "/cache/hf"},
)
def quantize(force: bool = False):
    import json
    import os
    import shutil

    from huggingface_hub import snapshot_download
    from llmcompressor import model_free_ptq

    if os.path.exists(f"{MODEL_DIR}/{MARKER}") and not force:
        print(f"already converted: {MODEL_DIR} (pass --force to redo)")
        return

    import time

    # HF drops long unauthenticated downloads; retry, resuming from files already in the cache.
    for attempt in range(1, 9):
        try:
            src = snapshot_download(
                SOURCE_REPO,
                revision=SOURCE_REVISION,
                allow_patterns=["*.safetensors", "*.json", "*.txt", "*.jinja", "LICENSE"],  # no .py / Modelfile
                max_workers=4,
            )
            break
        except Exception as e:  # network errors surface as several exception types
            print(f"download attempt {attempt} failed: {type(e).__name__}: {e}")
            if attempt == 8:
                raise
            time.sleep(min(30 * attempt, 180))
        finally:
            hf_cache.commit()  # persist finished files even if this attempt failed

    tmp = MODEL_DIR + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    model_free_ptq(model_stub=src, save_directory=tmp, scheme=SCHEME, ignore=IGNORE, max_workers=4, device="cpu")

    with open(f"{tmp}/{MARKER}", "w") as f:
        json.dump({"source": SOURCE_REPO, "revision": SOURCE_REVISION, "scheme": SCHEME, "ignore": IGNORE}, f, indent=2)
    shutil.rmtree(MODEL_DIR, ignore_errors=True)
    os.rename(tmp, MODEL_DIR)
    models.commit()
    print(f"converted -> {MODEL_DIR}")


@app.function(
    image=serve_image,
    gpu="L40S",
    scaledown_window=120,  # short idle tail; `qb warm` absorbs cold starts
    timeout=60 * 30,
    volumes={MODELS_DIR: models, "/root/.cache/vllm": vllm_cache},
    secrets=[modal.Secret.from_name("qwen-bridge", required_keys=["QWEN_BRIDGE_KEY"])],
    max_containers=1,
)
@modal.concurrent(max_inputs=4)
@modal.web_server(port=PORT, startup_timeout=60 * 15)
def serve():
    import os

    if not os.path.exists(f"{MODEL_DIR}/{MARKER}"):
        raise RuntimeError("weights not converted yet: run `modal run modal_app.py::quantize` first")
    cmd = [
        "vllm", "serve", MODEL_DIR,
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
