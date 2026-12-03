"""Let the model write one channel of held-out windows, and check what it wrote.

    python training/sample.py exports/dataset-name --model exports/model/base/SmolLM3-3B-Base \\
        [--adapter exports/model/runs/name/adapter | --scratch exports/model/runs/name/scratch] [--examples 8]

For each chosen example the model receives the prompt and every channel of the window but the last one, then
the header of the last channel (`chN:` and its instruments), and writes that channel. Without `--adapter` the
base model writes alone, which is the comparison point. The result is one JSON object: how many answers are
valid phrase text (`phrases.parse_block`), stay inside the rows of the window in rising order, use only the
instruments they were given, and how many are a plain copy of the song. `--show N` adds the first N answers
next to what the song really plays.

This is a format check, not a musical judgment: only listening tells whether a phrase is good.
Needs the training environment; the ChipLoom core is imported from the checkout for the parser only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from models import PhraseModel  # noqa: E402
from tracker4agents import phrases  # noqa: E402
from tracker4agents.model import ValidationError  # noqa: E402

HEADER = re.compile(r"^ch[1-9]\d?:", re.MULTILINE)
NOW = re.compile(r"^now rows (\d+)-(\d+) of ", re.MULTILINE)


def last_channel(completion: str) -> tuple[str, str, str]:
    """(the channels before the last one, the header line of the last one, its lines) of a completion."""
    body = completion[:completion.rindex("end\n")]
    start = [match.start() for match in HEADER.finditer(body)][-1]
    header, _, lines = body[start:].partition("\n")
    return body[:start], header, lines


def written_block(text: str) -> str:
    """The lines the model wrote for the channel: up to `end`, the next channel header or the end of the text.
    Writing stops on the first letters of either, so a last line that is only `ch` or `end...` is not an event."""
    lines = []
    for line in text.split("\n"):
        if line.startswith(("ch", "end")) or not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


def check(header: str, block: str, first: int, last: int) -> dict:
    """What holds for an answer: parses, rows inside the window and rising, only the given instruments."""
    try:
        parsed = phrases.parse_block(header + ("\n" + block if block else ""))
    except ValidationError:
        return {"parses": False, "rows": False, "instruments": False, "events": 0, "notes": 0}
    rows = [event["row"] for event in parsed["events"]]
    used = {event["label"] for event in parsed["events"] if event["label"]}
    return {"parses": True, "rows": all(first <= row <= last for row in rows) and rows == sorted(set(rows)),
            "instruments": used <= set(parsed["labels"]), "events": len(rows),
            "notes": sum(event["note"] is not None and event["note"] != phrases.KEY_OFF for event in parsed["events"])}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model", type=Path, required=True, help="Local folder of the base model.")
    parser.add_argument("--adapter", type=Path, help="Adapter folder written by train.py; without it, the base alone.")
    parser.add_argument("--scratch", type=Path, help="Scratch model folder written by train.py --scratch.")
    parser.add_argument("--split", choices=("validation", "test", "train"), default="validation")
    parser.add_argument("--examples", type=int, default=8)
    parser.add_argument("--temperature", type=float, default=0.8)
    parser.add_argument("--top-p", type=float, default=0.95)
    parser.add_argument("--max-new-tokens", type=int, default=768)
    parser.add_argument("--max-tokens", type=int, default=4096, help="Longest prompt given to the model.")
    parser.add_argument("--show", type=int, default=0, help="Include the first N answers and what the song plays.")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    records = [json.loads(line) for line in (args.dataset / f"{args.split}.jsonl").read_text(encoding="utf-8").splitlines()]
    random.Random(args.seed).shuffle(records)
    writer = PhraseModel(args.model, args.adapter, args.scratch)
    writer.torch.manual_seed(args.seed)

    answers, totals = [], {"parses": 0, "rows": 0, "instruments": 0, "valid": 0, "copies": 0, "empty": 0}
    events = {"written": 0, "song": 0}
    for record in records:
        if len(answers) >= args.examples:
            break
        before, header, reference = last_channel(record["completion"])
        if not header.split(":")[1].strip() or not reference.strip():
            continue   # an empty channel is nothing to write
        first, last = (int(value) for value in NOW.search(record["prompt"]).groups())
        prompt = record["prompt"] + before + header + "\n"
        if len(writer.encode(prompt)) > args.max_tokens:
            continue
        block = written_block(writer.generate(prompt, 1, args.max_new_tokens, args.temperature, args.top_p)[0][0])
        result = check(header, block, first, last)
        valid = result["parses"] and result["rows"] and result["instruments"] and result["events"] > 0
        for key in ("parses", "rows", "instruments"):
            totals[key] += result[key]
        totals["valid"] += valid
        totals["empty"] += result["events"] == 0
        totals["copies"] += block.strip() == reference.strip()
        events["written"] += result["events"]
        events["song"] += len(reference.strip().split("\n"))
        answers.append({"id": record["id"], "header": header, "valid": valid, "written": block,
                        "song": reference.strip()})
    count = len(answers) or 1
    summary = {"model": args.model.name, "adapter": str(args.adapter) if args.adapter else None,
               "scratch": str(args.scratch) if args.scratch else None, "split": args.split,
               "answers": len(answers), "temperature": args.temperature,
               **{key: round(value / count, 3) for key, value in totals.items()},
               "events_per_answer": {key: round(value / count, 1) for key, value in events.items()},
               "note": "A format check: valid text is not good music. Listen before concluding anything."}
    if args.show:
        summary["shown"] = answers[:args.show]
    sys.stdout.reconfigure(encoding="utf-8")
    json.dump(summary, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
