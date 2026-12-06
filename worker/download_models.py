"""Download every model in schema.MODELS into the Hugging Face cache ($HF_HOME).

Runs during `docker build`, so worker pods start without downloading anything.
Only the files needed to run the model are fetched (no ONNX exports or training logs).
"""

from huggingface_hub import snapshot_download

from shared import schema

for name, hf_id in schema.MODELS.items():
    path = snapshot_download(
        hf_id,
        allow_patterns=["*.json", "*.safetensors", "*.txt", "*.jinja"],
        ignore_patterns=["onnx/*", "runs/*", "*results.json", "trainer_state.json"],
    )
    print(f"{name}: {hf_id} -> {path}", flush=True)
