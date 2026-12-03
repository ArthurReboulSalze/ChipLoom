"""Adapt a base language model to ChipLoom phrase text with LoRA, and measure how fast this machine trains it.

    python training/train.py exports/dataset-name --model exports/model/base/SmolLM3-3B-Base \\
        --output exports/model/runs/name --steps 500 [--scratch]

Reads `train.jsonl` and `validation.jsonl` written by `chiploom dataset build`. Each example is the prompt, the
completion and the end-of-text token; the loss counts the completion only (`--loss all` counts the prompt too),
so the model learns to write a window knowing the one before, not to recite the context. An example longer
than `--max-tokens` is left out rather than cut: a cut completion would teach an ending that is not one.

A step is one batch of examples of similar length whose padded size stays under `--batch-tokens`. The run
writes `log.jsonl` (one line per logged step and per evaluation), `summary.json` (speed in tokens per second,
peak video memory, validation loss before and after) and the adapter in `adapter/`. The base weights are never
modified, and nothing is sent anywhere: the model is read from its local folder.

`--scratch` trains a small Transformer from nothing on the same data instead: the control that tells whether the
base helps. It keeps the tokenizer of the base (losses stay comparable) with a compact vocabulary, trains every
weight, and is written to `scratch/`, at its best evaluation when `--evaluate-every` is given.

Needs the training environment (`training/requirements.txt`), not the ChipLoom core.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import random
import sys
import time

TARGET_MODULES = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")
IGNORE = -100


def read_examples(path: Path, tokenizer, max_tokens: int, loss: str) -> tuple[list[tuple[list[int], list[int]]], int]:
    """[(input ids, labels)] for the examples of a split that fit `max_tokens`, and how many were left out."""
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    examples, left_out = [], 0
    for start in range(0, len(records), 256):
        batch = records[start:start + 256]
        prompts = tokenizer([item["prompt"] for item in batch], add_special_tokens=False)["input_ids"]
        completions = tokenizer([item["completion"] for item in batch], add_special_tokens=False)["input_ids"]
        for prompt, completion in zip(prompts, completions):
            ids = prompt + completion + [tokenizer.eos_token_id]
            if len(ids) > max_tokens:
                left_out += 1
                continue
            labels = list(ids) if loss == "all" else [IGNORE] * len(prompt) + completion + [tokenizer.eos_token_id]
            examples.append((ids, labels))
    return examples, left_out


def batches(examples: list, batch_tokens: int, generator: random.Random | None) -> list[list[int]]:
    """Indices grouped so that (longest example x examples) stays under `batch_tokens`. With a generator the
    examples are shuffled, grouped by length inside chunks of 256, and the batches shuffled again."""
    order = list(range(len(examples)))
    if generator is not None:
        generator.shuffle(order)
    result = []
    for start in range(0, len(order), 256):
        chunk = sorted(order[start:start + 256], key=lambda index: len(examples[index][0]))
        current: list[int] = []
        for index in chunk:
            if current and len(examples[index][0]) * (len(current) + 1) > batch_tokens:
                result.append(current)
                current = []
            current.append(index)
        if current:
            result.append(current)
    if generator is not None:
        generator.shuffle(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model", type=Path, required=True, help="Local folder of the base model.")
    parser.add_argument("--output", type=Path, required=True, help="New folder for the log, summary and adapter.")
    parser.add_argument("--steps", type=int, default=500)
    parser.add_argument("--batch-tokens", type=int, default=8192, help="Padded tokens per step.")
    parser.add_argument("--max-tokens", type=int, default=4096, help="Longest example kept.")
    parser.add_argument("--loss", choices=("completion", "all"), default="completion")
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--dropout", type=float, default=0.05)
    parser.add_argument("--learning-rate", type=float, help="Default: 2e-4 for LoRA, 5e-4 from scratch.")
    parser.add_argument("--scratch", action="store_true", help="Train a small Transformer from nothing (control).")
    parser.add_argument("--hidden", type=int, default=512, help="--scratch: width.")
    parser.add_argument("--layers", type=int, default=8, help="--scratch: layers.")
    parser.add_argument("--warmup", type=float, default=0.05, help="Share of the steps spent warming up.")
    parser.add_argument("--checkpointing", action=argparse.BooleanOptionalAction, default=True,
                        help="Gradient checkpointing (on by default): far less video memory, some more time "
                             "per step. Without it a 24 GB card cannot hold a 4,096-token batch of this model.")
    parser.add_argument("--evaluate-every", type=int, default=0, help="Also evaluate every N steps (0: start and end).")
    parser.add_argument("--evaluation-examples", type=int, default=0, help="Validation examples used (0: all).")
    parser.add_argument("--log-every", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error(f"{args.output} is not empty: choose a new folder for the run.")

    # Nothing is fetched while training: the model is read from its folder, and the compiled kernels that
    # transformers can download from the Hub stay off unless the environment turns them on.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("USE_HUB_KERNELS", "NO")
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import (AutoModelForCausalLM, AutoTokenizer, LlamaConfig, LlamaForCausalLM,
                              get_cosine_schedule_with_warmup)

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from models import compact

    torch.manual_seed(args.seed)
    generator = random.Random(args.seed)
    args.output.mkdir(parents=True, exist_ok=True)
    tokenizer = AutoTokenizer.from_pretrained(str(args.model))
    pad = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else tokenizer.eos_token_id
    train, train_left_out = read_examples(args.dataset / "train.jsonl", tokenizer, args.max_tokens, args.loss)
    validation, validation_left_out = read_examples(args.dataset / "validation.jsonl", tokenizer, args.max_tokens,
                                                    "completion")
    if args.evaluation_examples:
        validation = validation[:args.evaluation_examples]
    if not train:
        parser.error("No training example fits --max-tokens.")
    vocabulary, unknown = [], 0
    if args.scratch:
        vocabulary = sorted({token for ids, _ in train for token in ids} | {tokenizer.eos_token_id})
        lookup = {token: index for index, token in enumerate(vocabulary, 1)}
        compact(train, lookup, IGNORE)
        unknown = compact(validation, lookup, IGNORE)
        pad = 0
    learning_rate = args.learning_rate or (5e-4 if args.scratch else 2e-4)

    # Past its dedicated memory, the Windows driver lets a process spill into system memory: nothing fails,
    # every step just takes minutes. Capping the process to what is free now turns that into a clear error.
    free, total = torch.cuda.mem_get_info()
    torch.cuda.set_per_process_memory_fraction(max(0.1, min(1.0, (free - 2 ** 29) / total)))
    if args.scratch:
        model = LlamaForCausalLM(LlamaConfig(
            vocab_size=len(vocabulary) + 1, hidden_size=args.hidden, intermediate_size=args.hidden * 8 // 3,
            num_hidden_layers=args.layers, num_attention_heads=args.hidden // 64, max_position_embeddings=8192,
            attention_dropout=args.dropout, tie_word_embeddings=True, pad_token_id=0, bos_token_id=None,
            eos_token_id=lookup[tokenizer.eos_token_id])).to("cuda")
        core = model
    else:
        model = AutoModelForCausalLM.from_pretrained(str(args.model), dtype=torch.bfloat16).to("cuda")
        model = get_peft_model(model, LoraConfig(task_type="CAUSAL_LM", r=args.rank, lora_alpha=args.alpha,
                                                 lora_dropout=args.dropout, target_modules=list(TARGET_MODULES)))
        core = model.get_base_model()   # the causal model itself, with the LoRA layers in place
    if args.checkpointing:
        model.gradient_checkpointing_enable()
    trainable = [parameter for parameter in model.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(trainable, lr=learning_rate, weight_decay=0.05 if args.scratch else 0.0)
    schedule = get_cosine_schedule_with_warmup(optimizer, max(1, round(args.steps * args.warmup)), args.steps)

    def tensors(indices: list[int], examples: list) -> tuple:
        longest = max(len(examples[index][0]) for index in indices)
        ids = torch.full((len(indices), longest), pad, dtype=torch.long)
        labels = torch.full((len(indices), longest), IGNORE, dtype=torch.long)
        mask = torch.zeros((len(indices), longest), dtype=torch.long)
        for row, index in enumerate(indices):
            tokens, targets = examples[index]
            ids[row, :len(tokens)] = torch.tensor(tokens)
            labels[row, :len(targets)] = torch.tensor(targets)
            mask[row, :len(tokens)] = 1
        return ids.to("cuda"), mask.to("cuda"), labels.to("cuda")

    def loss_of(ids, mask, labels) -> tuple:
        """(mean loss, counted tokens). The vocabulary scores are computed only where a token is counted: over
        128,000 words they are the largest tensors of a step, and the prompt needs none."""
        hidden = core.model(input_ids=ids, attention_mask=mask).last_hidden_state[:, :-1]
        targets = labels[:, 1:]
        counted = targets != IGNORE
        scores = core.lm_head(hidden[counted])
        return torch.nn.functional.cross_entropy(scores.float(), targets[counted]), int(counted.sum())

    def evaluate() -> dict | None:
        """Mean loss per completion token over the validation examples."""
        if not validation:
            return None
        model.eval()
        total, count = 0.0, 0
        with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16):
            for indices in batches(validation, args.batch_tokens, None):
                loss, targets = loss_of(*tensors(indices, validation))
                total += float(loss) * targets
                count += targets
        model.train()
        return {"loss": round(total / count, 4), "perplexity": round(math.exp(total / count), 3), "tokens": count}

    def save() -> None:
        if args.scratch:
            model.save_pretrained(str(args.output / "scratch"))
            (args.output / "scratch" / "vocabulary.json").write_text(json.dumps(vocabulary), encoding="utf-8")
        else:
            model.save_pretrained(str(args.output / "adapter"))

    log = (args.output / "log.jsonl").open("w", encoding="utf-8", newline="\n")

    def write(entry: dict) -> None:
        log.write(json.dumps(entry) + "\n")
        log.flush()
        print(json.dumps(entry), flush=True)

    started = time.perf_counter()
    first = evaluate()
    write({"event": "evaluation", "step": 0, **(first or {}), "seconds": round(time.perf_counter() - started, 1)})
    torch.cuda.reset_peak_memory_stats()
    model.train()
    queue: list[list[int]] = []
    step, epochs = 0, 0
    seen_tokens = padded_tokens = 0
    window_loss, window_tokens, window_started = [], 0, time.perf_counter()
    training_started = time.perf_counter()
    evaluation_seconds = 0.0
    last, best = first, None   # the best evaluation after the start; its weights are the ones kept
    while step < args.steps:
        if not queue:
            queue = batches(train, args.batch_tokens, generator)
            epochs += 1
            if epochs == 1:   # the largest batch first: if the memory is too small, the run says so at once
                size = [len(batch) * max(len(train[index][0]) for index in batch) for batch in queue]
                queue.append(queue.pop(size.index(max(size))))
        indices = queue.pop()
        ids, mask, labels = tensors(indices, train)
        try:
            with torch.autocast("cuda", dtype=torch.bfloat16):
                loss, _ = loss_of(ids, mask, labels)
            loss.backward()
        except torch.OutOfMemoryError:
            write({"event": "out_of_memory", "step": step + 1, "batch_tokens": ids.numel(),
                   "advice": "lower --batch-tokens, and keep gradient checkpointing on"})
            log.close()
            return 3
        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        optimizer.step()
        schedule.step()
        optimizer.zero_grad(set_to_none=True)
        step += 1
        real = int(mask.sum())
        seen_tokens += real
        padded_tokens += ids.numel()
        window_loss.append(float(loss.detach()))
        window_tokens += real
        if step % args.log_every == 0 or step == args.steps:
            torch.cuda.synchronize()
            elapsed = time.perf_counter() - window_started
            write({"event": "step", "step": step, "loss": round(sum(window_loss) / len(window_loss), 4),
                   "learning_rate": schedule.get_last_lr()[0], "tokens_per_second": round(window_tokens / elapsed),
                   "seconds_per_step": round(elapsed / len(window_loss), 3),
                   "peak_memory_gib": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2)})
            window_loss, window_tokens, window_started = [], 0, time.perf_counter()
        if args.evaluate_every and step % args.evaluate_every == 0 and step < args.steps:
            clock = time.perf_counter()
            last = evaluate()
            evaluation_seconds += time.perf_counter() - clock
            write({"event": "evaluation", "step": step, **(last or {})})
            if last and (best is None or last["loss"] < best["loss"]):
                best = {"step": step, **last}
                save()
            window_started = time.perf_counter()
    torch.cuda.synchronize()
    training_seconds = time.perf_counter() - training_started - evaluation_seconds
    last = evaluate()
    write({"event": "evaluation", "step": step, **(last or {})})
    if last is None or best is None or last["loss"] <= best["loss"]:
        best = {"step": step, **last} if last else None
        save()
    summary = {
        "dataset": args.dataset.name, "base": args.model.name, "scratch": args.scratch, "steps": step,
        "options": {key: getattr(args, key) for key in ("batch_tokens", "max_tokens", "loss", "rank", "alpha", "dropout",
                                                        "hidden", "layers", "warmup", "checkpointing", "seed")}
                   | {"learning_rate": learning_rate},
        "examples": {"train": len(train), "validation": len(validation),
                     "left_out_over_max_tokens": train_left_out + validation_left_out},
        "trainable_parameters": sum(parameter.numel() for parameter in trainable),
        "tokens_seen": seen_tokens, "padding_share": round(1 - seen_tokens / padded_tokens, 4),
        "passes_over_the_training_set": round(seen_tokens / sum(len(ids) for ids, _ in train), 3),
        "training_seconds": round(training_seconds, 1),
        "tokens_per_second": round(seen_tokens / training_seconds),
        "tokens_per_hour": round(seen_tokens / training_seconds * 3600),
        "peak_memory_gib": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2),
        "validation_before": first, "validation_after": last, "validation_kept": best,
        "vocabulary": len(vocabulary) or None, "unknown_validation_tokens": unknown,
        "torch": torch.__version__, "gpu": torch.cuda.get_device_name(0),
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    log.close()
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
