"""Adapt a base language model to ChipLoom phrase text with LoRA, and measure how fast this machine trains it.

    python training/train.py exports/dataset-name --model exports/model/base/SmolLM3-3B-Base \\
        --output exports/model/runs/name (--steps 500 | --passes 1) [--hours 8] [--resume] [--scratch]

Reads `train.jsonl` and `validation.jsonl` written by `chiploom dataset build`. Each example is the prompt, the
completion and the end-of-text token; the loss counts the completion only (`--loss all` counts the prompt too),
so the model learns to write a window knowing the one before, not to recite the context. An example longer
than `--max-tokens` is left out rather than cut: a cut completion would teach an ending that is not one.

A step is one batch of examples of similar length whose padded size stays under `--batch-tokens`. The run
writes `log.jsonl` (one line per logged step and per evaluation), `summary.json` (speed in tokens per second,
peak video memory, validation loss before and after) and the adapter in `adapter/`. The base weights are never
modified, and nothing is sent anywhere: the model is read from its local folder.

A long run does not have to fit in one night. Every `--save-every` steps, and whenever it stops, the run writes
its whole state in `last/`; the same command with `--resume` goes on from there with the same options, data order
and learning rate as if it had never stopped. It stops by itself after `--hours`, on Ctrl+C, or when a file named
`STOP` appears in the run folder. `adapter/` always holds the weights of the best evaluation so far, ready to use.

`--scratch` trains a small Transformer from nothing on the same data instead: the control that tells whether the
base helps. It keeps the tokenizer of the base (losses stay comparable) with a compact vocabulary, trains every
weight, and is written to `scratch/`.

Needs the training environment (`training/requirements.txt`), not the ChipLoom core.
"""
from __future__ import annotations

import argparse
from array import array
import json
import math
import os
from pathlib import Path
import random
import signal
import sys
import time

TARGET_MODULES = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")
IGNORE = -100
sys.path.insert(0, str(Path(__file__).resolve().parent))

import checkpoint  # noqa: E402


def read_examples(path: Path, tokenizer, max_tokens: int, loss: str) -> tuple[list[tuple[array, array]], int]:
    """[(input ids, labels)] for the examples of a split that fit `max_tokens`, and how many were left out. They are
    32-bit arrays: a hundred million tokens take under 1 GB, five times less than as lists of Python integers."""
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
            examples.append((array("i", ids), array("i", labels)))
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


def epoch_batches(examples: list, batch_tokens: int, seed: int, epoch: int) -> list[list[int]]:
    """The batches of one pass over the data, in order: the same for the same seed and pass, so a resumed run finds
    its place again. The first pass starts with its largest batch: if the memory is too small, it shows at once."""
    result = batches(examples, batch_tokens, random.Random(f"{seed}:{epoch}"))
    if epoch == 0 and result:
        size = [len(batch) * max(len(examples[index][0]) for index in batch) for batch in result]
        result.insert(0, result.pop(size.index(max(size))))
    return result


def spread(examples: list, count: int) -> list:
    """`count` examples taken at even distances (all of them for 0). The file is written song after song: its first
    examples are one or two songs, not a sample of the held-out ones."""
    if not count or count >= len(examples):
        return examples
    return [examples[index * len(examples) // count] for index in range(count)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model", type=Path, required=True, help="Local folder of the base model.")
    parser.add_argument("--output", type=Path, required=True, help="New folder for the log, summary and adapter.")
    parser.add_argument("--steps", type=int, default=500, help="Length of the whole run, over all its nights.")
    parser.add_argument("--passes", type=float, help="Length as passes over the training set, instead of --steps.")
    parser.add_argument("--hours", type=float, help="Stop cleanly after this long; go on later with --resume.")
    parser.add_argument("--resume", action="store_true", help="Go on with the run in --output, with its own options.")
    parser.add_argument("--save-every", type=int, default=250, help="Write the state of the run every N steps.")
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
    parser.add_argument("--memory", type=float, metavar="GIB",
                        help="Video memory this run may hold, to leave the rest to other programs (default: all that is "
                             "free but 0.5). PyTorch keeps what it touched once, so without it a run needing 14 GiB "
                             "ends up holding the whole card.")
    parser.add_argument("--evaluate-every", type=int, default=0, help="Also evaluate every N steps (0: start and end).")
    parser.add_argument("--evaluation-examples", type=int, default=0,
                        help="Validation examples used, spread over the held-out songs (0: all).")
    parser.add_argument("--log-every", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda", help="cpu: only to try the script out, in 32 bits.")
    args = parser.parse_args()
    opened = time.perf_counter()
    saved = checkpoint.find(args.output) if args.resume else None
    if args.resume and saved is None:
        parser.error(f"{args.output} holds no saved run to resume.")
    if not args.resume and args.output.exists() and any(args.output.iterdir()):
        parser.error(f"{args.output} is not empty: choose a new folder for the run, or go on with it (--resume).")
    dataset = checkpoint.fingerprint(args.dataset / "train.jsonl")
    if saved:
        run = checkpoint.read(saved)
        if run["dataset"] != dataset:
            parser.error("This run was trained on another dataset: it cannot go on with this one.")
        if args.passes is not None:
            parser.error("--passes is fixed when the run starts.")
        options, refused = checkpoint.settle(vars(args), vars(parser.parse_args(
            [str(args.dataset), "--model", str(args.model), "--output", str(args.output)])), run["options"])
        if refused:
            parser.error(f"fixed when the run starts: {', '.join('--' + name.replace('_', '-') for name in refused)}.")
        vars(args).update(options)

    # Nothing is fetched while training: the model is read from its folder, and the compiled kernels that
    # transformers can download from the Hub stay off unless the environment turns them on.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("USE_HUB_KERNELS", "NO")
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model
    from transformers import (AutoModelForCausalLM, AutoTokenizer, LlamaConfig, LlamaForCausalLM,
                              get_cosine_schedule_with_warmup)

    from models import compact

    torch.manual_seed(args.seed)
    args.output.mkdir(parents=True, exist_ok=True)
    tokenizer = AutoTokenizer.from_pretrained(str(args.model))
    pad = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else tokenizer.eos_token_id
    train, train_left_out = read_examples(args.dataset / "train.jsonl", tokenizer, args.max_tokens, args.loss)
    validation, validation_left_out = read_examples(args.dataset / "validation.jsonl", tokenizer, args.max_tokens,
                                                    "completion")
    validation = spread(validation, args.evaluation_examples)
    if not train:
        parser.error("No training example fits --max-tokens.")
    vocabulary, unknown = [], 0
    if args.scratch:
        vocabulary = sorted({token for ids, _ in train for token in ids} | {tokenizer.eos_token_id})
        lookup = {token: index for index, token in enumerate(vocabulary, 1)}
        compact(train, lookup, IGNORE)
        unknown = compact(validation, lookup, IGNORE)
        pad = 0
    learning_rate = args.learning_rate = args.learning_rate or (5e-4 if args.scratch else 2e-4)
    if args.passes is not None:
        args.steps = max(1, round(args.passes * len(epoch_batches(train, args.batch_tokens, args.seed, 0))))
    on_gpu = args.device == "cuda"

    # Past its dedicated memory, the Windows driver lets a process spill into system memory: nothing fails,
    # every step just takes minutes. Capping the process to what is free now turns that into a clear error.
    if on_gpu:
        free, total = torch.cuda.mem_get_info()
        allowed = free - 2 ** 29
        if args.memory is not None:
            allowed = min(allowed, args.memory * 2 ** 30)
        torch.cuda.set_per_process_memory_fraction(max(0.1, min(1.0, allowed / total)))
    if args.scratch and saved:
        core = model = LlamaForCausalLM.from_pretrained(str(saved / "weights"), dtype=torch.float32).to(args.device)
    elif args.scratch:
        model = LlamaForCausalLM(LlamaConfig(
            vocab_size=len(vocabulary) + 1, hidden_size=args.hidden, intermediate_size=args.hidden * 8 // 3,
            num_hidden_layers=args.layers, num_attention_heads=args.hidden // 64, max_position_embeddings=8192,
            attention_dropout=args.dropout, tie_word_embeddings=True, pad_token_id=0, bos_token_id=None,
            eos_token_id=lookup[tokenizer.eos_token_id])).to(args.device)
        core = model
    else:
        precision = torch.bfloat16 if on_gpu else torch.float32
        model = AutoModelForCausalLM.from_pretrained(str(args.model), dtype=precision).to(args.device)
        if saved:
            model = PeftModel.from_pretrained(model, str(saved / "weights"), is_trainable=True)
        else:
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
            ids[row, :len(tokens)] = torch.frombuffer(tokens, dtype=torch.int32)
            labels[row, :len(targets)] = torch.frombuffer(targets, dtype=torch.int32)
            mask[row, :len(tokens)] = 1
        return ids.to(args.device), mask.to(args.device), labels.to(args.device)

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
        with torch.no_grad(), torch.autocast(args.device, dtype=torch.bfloat16, enabled=on_gpu):
            for indices in batches(validation, args.batch_tokens, None):
                loss, targets = loss_of(*tensors(indices, validation))
                total += float(loss) * targets
                count += targets
        model.train()
        return {"loss": round(total / count, 4), "perplexity": round(math.exp(total / count), 3), "tokens": count}

    def write_weights(folder: Path) -> None:
        model.save_pretrained(str(folder))
        if args.scratch:
            (folder / "vocabulary.json").write_text(json.dumps(vocabulary), encoding="utf-8")

    def save_best() -> None:
        checkpoint.write_folder(args.output / ("scratch" if args.scratch else "adapter"), write_weights)

    # Where the run is. `position` counts the batches of the current pass already trained on.
    progress = {"step": 0, "epoch": 0, "position": 0, "tokens": 0, "padded": 0, "training_seconds": 0.0, "sessions": 0,
                "first": None, "best": None}

    def save_state() -> None:
        def fill(folder: Path) -> None:
            write_weights(folder / "weights")
            torch.save({"optimizer": optimizer.state_dict(), "schedule": schedule.state_dict(),
                        "random": torch.get_rng_state(),
                        "random_gpu": torch.cuda.get_rng_state() if on_gpu else None}, folder / "state.pt")
            checkpoint.describe(folder, {name: getattr(args, name) for name in checkpoint.FIXED}, dataset, progress)
        checkpoint.write_folder(args.output / checkpoint.NAME, fill)

    if saved:
        state = torch.load(saved / "state.pt", map_location="cpu", weights_only=True)
        optimizer.load_state_dict(state["optimizer"])
        schedule.load_state_dict(state["schedule"])
        torch.set_rng_state(state["random"])
        if on_gpu and state["random_gpu"] is not None:
            torch.cuda.set_rng_state(state["random_gpu"])
        progress.update(run["progress"])

    log = (args.output / "log.jsonl").open("a", encoding="utf-8", newline="\n")

    def write(entry: dict) -> None:
        log.write(json.dumps(entry) + "\n")
        log.flush()
        print(json.dumps(entry), flush=True)

    def judge() -> None:
        """Evaluate, and keep the weights when no evaluation after the start was better."""
        measured = evaluate()
        write({"event": "evaluation", "step": progress["step"], **(measured or {})})
        best = progress["best"]
        if measured is None or best is None or measured["loss"] < best["loss"]:
            progress["best"] = {"step": progress["step"], **(measured or {})}
            save_best()

    progress["sessions"] += 1
    write({"event": "start", "step": progress["step"], "of": args.steps, "session": progress["sessions"],
           "seconds": round(time.perf_counter() - opened, 1)})
    if not saved:
        progress["first"] = evaluate()
        write({"event": "evaluation", "step": 0, **(progress["first"] or {})})
    if on_gpu:
        torch.cuda.reset_peak_memory_stats()
    model.train()
    stop_file = args.output / checkpoint.STOP
    stop_file.unlink(missing_ok=True)
    queue = epoch_batches(train, args.batch_tokens, args.seed, progress["epoch"])
    session_tokens, session_seconds, judged = 0, 0.0, progress["step"] if saved else -1
    window_loss, window_tokens, window_seconds = [], 0, 0.0
    reason, clock = "finished", time.perf_counter()
    interrupted: list[int] = []

    def interrupt(number, frame) -> None:
        interrupted.append(number)                              # the current step ends first; a second Ctrl+C kills
        signal.signal(signal.SIGINT, signal.default_int_handler)

    signal.signal(signal.SIGINT, interrupt)
    try:
        while progress["step"] < args.steps:
            if interrupted or stop_file.exists():
                reason = "interrupted" if interrupted else "stop_file"
                break
            if args.hours is not None and time.perf_counter() - opened >= args.hours * 3600:
                reason = "hours"
                break
            if progress["position"] >= len(queue):
                progress["epoch"] += 1
                progress["position"] = 0
                queue = epoch_batches(train, args.batch_tokens, args.seed, progress["epoch"])
            ids, mask, labels = tensors(queue[progress["position"]], train)
            for attempt in range(2):
                try:
                    with torch.autocast(args.device, dtype=torch.bfloat16, enabled=on_gpu):
                        loss, _ = loss_of(ids, mask, labels)
                    loss.backward()
                    break
                except torch.OutOfMemoryError:
                    # Often only blocks of other sizes left in PyTorch's reserve: once more with an empty one.
                    loss = None
                    optimizer.zero_grad(set_to_none=True)
                if attempt == 0:
                    torch.cuda.empty_cache()
            if loss is None:
                reason = "out_of_memory"      # nothing was learned from this batch: a resumed run starts with it again
                write({"event": reason, "step": progress["step"] + 1, "batch_tokens": ids.numel(),
                       "advice": "free video memory and --resume, or start again with a lower --batch-tokens; keep "
                                 "gradient checkpointing on"})
                break
            measured = float(loss.detach())
            if not math.isfinite(measured):
                reason = "not_finite"
                write({"event": reason, "step": progress["step"] + 1, "advice": "resume from the last saved state"})
                break
            torch.nn.utils.clip_grad_norm_(trainable, 1.0)
            optimizer.step()
            schedule.step()
            optimizer.zero_grad(set_to_none=True)
            progress["step"] += 1
            progress["position"] += 1
            real = int(mask.sum())
            progress["tokens"] += real
            progress["padded"] += ids.numel()
            session_tokens += real
            window_loss.append(measured)
            window_tokens += real
            now = time.perf_counter()          # only the time spent training: not evaluating, saving or logging
            window_seconds += now - clock
            session_seconds += now - clock
            progress["training_seconds"] += now - clock
            step = progress["step"]
            if step % args.log_every == 0 or step == args.steps:
                write({"event": "step", "step": step, "loss": round(sum(window_loss) / len(window_loss), 4),
                       "learning_rate": schedule.get_last_lr()[0],
                       "tokens_per_second": round(window_tokens / window_seconds),
                       "seconds_per_step": round(window_seconds / len(window_loss), 3),
                       "peak_memory_gib": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2) if on_gpu else None,
                       "held_memory_gib": round(torch.cuda.memory_reserved() / 2 ** 30, 2) if on_gpu else None})
                window_loss, window_tokens, window_seconds = [], 0, 0.0
            if args.evaluate_every and step % args.evaluate_every == 0 and step < args.steps:
                judge()
                judged = step
            if step % args.save_every == 0 and step < args.steps:
                save_state()
            clock = time.perf_counter()
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    if reason == "out_of_memory":
        optimizer.zero_grad(set_to_none=True)
        if on_gpu:
            torch.cuda.empty_cache()
    if reason != "not_finite":
        save_state()                           # before the evaluation: a second Ctrl+C there loses nothing
    if reason in ("finished", "hours", "stop_file") and judged != progress["step"]:
        judge()
        save_state()
    stop_file.unlink(missing_ok=True)
    write({"event": "stop", "reason": reason, "step": progress["step"], "of": args.steps})
    summary = {
        "dataset": args.dataset.name, "base": args.model.name, "scratch": args.scratch, "stopped_by": reason,
        "steps": progress["step"], "of_steps": args.steps, "sessions": progress["sessions"],
        "options": {key: getattr(args, key) for key in ("batch_tokens", "max_tokens", "loss", "rank", "alpha", "dropout",
                                                        "hidden", "layers", "warmup", "checkpointing", "seed")}
                   | {"learning_rate": learning_rate},
        "examples": {"train": len(train), "validation": len(validation),
                     "left_out_over_max_tokens": train_left_out + validation_left_out},
        "trainable_parameters": sum(parameter.numel() for parameter in trainable),
        "tokens_seen": progress["tokens"],
        "padding_share": round(1 - progress["tokens"] / max(1, progress["padded"]), 4),
        "passes_over_the_training_set": round(progress["tokens"] / sum(len(ids) for ids, _ in train), 3),
        "training_seconds": round(progress["training_seconds"], 1),
        "tokens_per_second": round(session_tokens / session_seconds) if session_seconds else None,
        "peak_memory_gib": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2) if on_gpu else None,
        "validation_before": progress["first"], "validation_kept": progress["best"],
        "vocabulary": len(vocabulary) or None, "unknown_validation_tokens": unknown,
        "torch": torch.__version__, "gpu": torch.cuda.get_device_name(0) if on_gpu else None,
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    log.close()
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if reason in ("finished", "hours", "stop_file") else 130 if reason == "interrupted" else 3


if __name__ == "__main__":
    raise SystemExit(main())
