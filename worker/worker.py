"""Real worker: runs a chat model with Hugging Face transformers on one CPU core.

Env: REDIS_URL, MODEL (a key of schema.MODELS, e.g. smollm2-135m), TORCH_THREADS
(default 1, to match the pod's 1-CPU limit).

At startup it loads the model once (the weights are already in the image), runs one
tiny generation to warm up, and creates READY_FILE for the Kubernetes readiness probe.
Then it runs the shared job loop (worker/jobloop.py). For each job it trims the
conversation to MAX_PROMPT_TOKENS, applies the model's chat template and generates.
"""

import os
import time
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from transformers.utils import logging as hf_logging

from shared import schema
from shared.schema import Job, Message
from worker import jobloop

MODEL = os.environ.get("MODEL", schema.DEFAULT_MODEL)
READY_FILE = Path("/tmp/ready")

# Sampling settings for every model. Plain greedy decoding makes these small models
# repeat themselves; a little randomness and a repetition penalty keep replies readable.
GENERATION = dict(do_sample=True, temperature=0.6, top_p=0.9, repetition_penalty=1.1)

tokenizer = None
model = None


def load() -> None:
    global tokenizer, model
    if MODEL not in schema.MODELS:
        raise SystemExit(f"MODEL={MODEL!r} is not in schema.MODELS: {', '.join(schema.MODELS)}")
    torch.set_num_threads(int(os.environ.get("TORCH_THREADS", "1")))
    hf_logging.disable_progress_bar()   # keep the logs readable
    hf_id = schema.MODELS[MODEL]
    started = time.time()
    tokenizer = AutoTokenizer.from_pretrained(hf_id)
    model = AutoModelForCausalLM.from_pretrained(hf_id, dtype=torch.float32)
    model.eval()
    print(f"loaded {MODEL} ({hf_id}) in {time.time() - started:.1f} s, "
          f"{torch.get_num_threads()} thread(s)", flush=True)


def build_prompt(messages: list[Message]) -> dict:
    """Tokenize the conversation with the model's chat template. If it's longer than
    MAX_PROMPT_TOKENS, drop the oldest user/assistant turns until it fits. The system
    prompt and the new user message are always kept. Only the prompt is trimmed; the
    gateway's stored history is untouched."""
    system = messages[:1] if messages and messages[0].role == "system" else []
    rest = messages[len(system):]
    history, new = rest[:-1], rest[-1:]
    while True:
        encoded = tokenizer.apply_chat_template(
            [m.model_dump() for m in system + history + new],
            add_generation_prompt=True, return_dict=True, return_tensors="pt",
        )
        if encoded["input_ids"].shape[-1] <= schema.MAX_PROMPT_TOKENS or not history:
            return encoded
        history = history[2:]   # drop the oldest user message and the reply to it


def generate(encoded: dict, max_new_tokens: int) -> tuple[str, int]:
    prompt_len = encoded["input_ids"].shape[-1]
    with torch.inference_mode():
        output = model.generate(
            **encoded, max_new_tokens=max_new_tokens,
            pad_token_id=tokenizer.pad_token_id or tokenizer.eos_token_id, **GENERATION,
        )
    new_tokens = output[0, prompt_len:]
    return tokenizer.decode(new_tokens, skip_special_tokens=True).strip(), len(new_tokens)


def make_reply(job: Job) -> tuple[str, int, int]:
    encoded = build_prompt(job.messages)
    reply, completion_tokens = generate(encoded, job.max_new_tokens)
    return reply, encoded["input_ids"].shape[-1], completion_tokens


def main() -> None:
    load()
    generate(build_prompt([Message(role="user", content="Hi")]), max_new_tokens=2)   # warm-up
    READY_FILE.touch()
    jobloop.run(MODEL, make_reply)


if __name__ == "__main__":
    main()
