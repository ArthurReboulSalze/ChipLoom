"""Loss of phrase models on held-out songs: the base alone, a LoRA adapter, a scratch model, side by side.

    python training/evaluate.py exports/dataset-name --model exports/model/base/SmolLM3-3B-Base --split test \\
        [--adapter exports/model/runs/name/adapter] [--scratch exports/model/runs/name/scratch]

Prints the mean loss per completion token of every model given, and of the base. The three read the same tokens,
so the numbers compare. They measure how well a model predicts songs it never saw, not whether its music is good;
with a handful of held-out songs, a small difference means nothing.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from models import PhraseModel, compact  # noqa: E402
from train import IGNORE, batches, read_examples  # noqa: E402


def score(writer: PhraseModel, examples: list, batch_tokens: int) -> dict:
    torch = writer.torch
    total, count = 0.0, 0
    with torch.no_grad():
        for indices in batches(examples, batch_tokens, None):
            longest = max(len(examples[index][0]) for index in indices)
            ids = torch.full((len(indices), longest), writer.end, dtype=torch.long)
            labels = torch.full((len(indices), longest), IGNORE, dtype=torch.long)
            mask = torch.zeros((len(indices), longest), dtype=torch.long)
            for row, index in enumerate(indices):
                tokens, targets = examples[index]
                ids[row, :len(tokens)] = torch.frombuffer(tokens, dtype=torch.int32)
                labels[row, :len(targets)] = torch.frombuffer(targets, dtype=torch.int32)
                mask[row, :len(tokens)] = 1
            hidden = writer.model.model(input_ids=ids.to("cuda"), attention_mask=mask.to("cuda")).last_hidden_state[:, :-1]
            targets = labels[:, 1:].to("cuda")
            counted = targets != IGNORE
            scores = writer.model.lm_head(hidden[counted]).float()
            total += float(torch.nn.functional.cross_entropy(scores, targets[counted], reduction="sum"))
            count += int(counted.sum())
    return {"loss": round(total / count, 4), "perplexity": round(math.exp(total / count), 3), "tokens": count}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model", type=Path, required=True, help="Local folder of the base model.")
    parser.add_argument("--adapter", type=Path, action="append", default=[])
    parser.add_argument("--scratch", type=Path, action="append", default=[])
    parser.add_argument("--split", choices=("validation", "test"), default="test")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--batch-tokens", type=int, default=8192)
    args = parser.parse_args()
    results = {}
    runs = [("base", {})] + [(str(path), {"adapter": path}) for path in args.adapter]
    runs += [(str(path), {"scratch": path}) for path in args.scratch]
    for name, options in runs:
        writer = PhraseModel(args.model, **options)
        examples, left_out = read_examples(args.dataset / f"{args.split}.jsonl", writer.tokenizer, args.max_tokens,
                                           "completion")
        unknown = compact(examples, writer.lookup, IGNORE) if writer.lookup else 0
        results[name] = {**score(writer, examples, args.batch_tokens), "examples": len(examples),
                         "left_out": left_out, "unknown_tokens": unknown}
        writer.model = None
        writer.torch.cuda.empty_cache()
    json.dump({"dataset": args.dataset.name, "split": args.split, "models": results}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
