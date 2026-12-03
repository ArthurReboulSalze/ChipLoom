"""Measure a phrase dataset with the tokenizer of the base model: how long the examples really are.

    python training/tokens.py exports/dataset-name --model exports/model/base/SmolLM3-3B-Base

Reads `train.jsonl`, `validation.jsonl` and `test.jsonl` written by `chiploom dataset build` and prints one JSON
object: tokens per example (prompt, completion, both), characters per token, how many examples fit a few
context lengths, and how a handful of phrase lines are cut into tokens. Nothing is trained and nothing leaves
the machine: the tokenizer is read from the local folder of the base model.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys

SPLITS = ("train", "validation", "test")
LIMITS = (1024, 2048, 3072, 4096, 6144, 8192)
SAMPLE_LINES = ("xm 8ch", "now rows 32-63 of 64 speed 4 bpm 125", "ch2: bass1", "00 C-4 kick1", "06 A#2 bass1 v30 A04",
                "07 ===", "13 047", "end")


def percentiles(values: list[int]) -> dict:
    ordered = sorted(values)
    return {f"p{p}": ordered[min(len(ordered) - 1, round((len(ordered) - 1) * p / 100))] for p in (10, 50, 90, 99)} | {
        "max": ordered[-1], "mean": round(statistics.fmean(ordered), 1)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model", type=Path, required=True, help="Local folder of the base model (its tokenizer).")
    args = parser.parse_args()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")   # the tokenizer is read from its folder
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(str(args.model))
    result: dict = {"dataset": args.dataset.name, "tokenizer": args.model.name, "vocabulary": len(tokenizer),
                    "splits": {}}
    prompts, completions, characters = [], [], 0
    for split in SPLITS:
        path = args.dataset / f"{split}.jsonl"
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if not records:
            result["splits"][split] = {"examples": 0, "tokens": 0}
            continue
        before = len(prompts)
        for start in range(0, len(records), 256):
            batch = records[start:start + 256]
            prompts += [len(ids) for ids in tokenizer([item["prompt"] for item in batch],
                                                      add_special_tokens=False)["input_ids"]]
            completions += [len(ids) for ids in tokenizer([item["completion"] for item in batch],
                                                          add_special_tokens=False)["input_ids"]]
            characters += sum(len(item["prompt"]) + len(item["completion"]) for item in batch)
        result["splits"][split] = {"examples": len(records),
                                   "tokens": sum(prompts[before:]) + sum(completions[before:])}
    totals = [first + second for first, second in zip(prompts, completions)]
    tokens = sum(totals)
    result["examples"] = len(totals)
    result["tokens"] = tokens
    result["characters_per_token"] = round(characters / tokens, 3)
    result["tokens_per_example"] = {"prompt": percentiles(prompts), "completion": percentiles(completions),
                                    "both": percentiles(totals)}
    result["examples_within"] = {str(limit): round(sum(total <= limit for total in totals) / len(totals), 4)
                                 for limit in LIMITS}
    result["lines"] = {line: tokenizer.convert_ids_to_tokens(tokenizer(line, add_special_tokens=False)["input_ids"])
                       for line in SAMPLE_LINES}
    sys.stdout.reconfigure(encoding="utf-8")
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
