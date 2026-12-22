"""Let the model write a short new song, window after window and channel after channel, into a ChipLoom project.

    python training/write.py --model exports/model/base/SmolLM3-3B-Base --adapter exports/model/runs/name/adapter \\
        --output exports/song-name [--format mod] [--layout "kick snare hat | bass | chord | lead"] [--patterns 4]

The song starts from nothing (`start`). For each window of rows the model receives the window it wrote before
and, one channel at a time, the header of the channel with the instruments chosen in `--layout`; it writes the
lines of that channel knowing the channels already written. Three answers are drawn at once and the first one that
holds an event, is valid phrase text, stays in the rows of the window and uses only its instruments is kept (else
the channel is empty).

The instruments are the entries of a palette of a ChipLoom bank (`--bank`, default: a starter bank built in the
output folder; `--palette`): one per role, tuned by measurement, so the heard pitches of the text land on the
right written notes. The folder receives `<name>.project.json` (validated), `<name>.phrases.txt` (what the model
wrote) and `summary.json`: tries, changes made while converting, and, with `--dataset`, how many written
channels play the notes of a channel of the training songs, among those long enough to tell. Export and render it
with the normal commands.

A demonstration of the chain, not a finished composer. Needs the training environment and the checkout.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from models import PhraseModel  # noqa: E402
from sample import HEADER, check, written_block  # noqa: E402
from tracker4agents import phrases, project, starter_bank  # noqa: E402
from tracker4agents.model import Module, Pattern, Sample, validate  # noqa: E402
from tracker4agents.sample_library import SampleLibrary  # noqa: E402


COPY_NOTES, COPY_KINDS = 8, 3   # a shorter or plainer block (a kick on every beat) is commonplace, not copied


def melody(lines: str, first: int) -> str | None:
    """What a block plays: the row in its window, the note and the role of every note start. Effects, volumes and the
    numbers of the labels are left out: `lead2` in one song is `lead1` in another, and a changed volume does not make
    a phrase new. None for a block too short or too plain to say who copied whom."""
    result, kinds, label = [], set(), ""
    for line in lines.strip().split("\n"):
        row, *rest = line.split(" ")
        named = [part for part in rest if phrases.LABEL_TEXT.fullmatch(part)]
        label = named[0].rstrip("0123456789") if named else label
        if row.isdigit() and rest and phrases.NOTE_TEXT.fullmatch(rest[0]):
            result.append(f"{int(row) - first} {rest[0]} {label}")
            kinds.add((rest[0], label))
    return "\n".join(result) if len(result) >= COPY_NOTES and len(kinds) >= COPY_KINDS else None


def training_blocks(dataset: Path) -> set[str]:
    """What every channel of every training window plays (`melody`)."""
    known = set()
    for line in (dataset / "train.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        first = int(record["prompt"].rsplit("now rows ", 1)[1].split("-")[0])
        body = record["completion"][:record["completion"].rindex("end\n")]
        starts = [match.start() for match in HEADER.finditer(body)] + [len(body)]
        for begin, finish in zip(starts, starts[1:]):
            played = melody(body[begin:finish].partition("\n")[2], first)
            if played:
                known.add(played)
    return known


def first_valid(candidates: list[str], header: str, first: int, last: int) -> tuple[str, int]:
    """(the first answer that is valid phrase text with at least one event, how many were refused before it); an empty
    text when none is. An empty answer is refused like a broken one: a channel only stays silent when every draw is."""
    refused = 0
    for candidate in candidates:
        result = check(header, candidate, first, last)
        if result["parses"] and result["rows"] and result["instruments"] and result["events"]:
            return candidate, refused
        refused += 1
    return "", refused


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, help="Adapter folder written by train.py.")
    parser.add_argument("--scratch", type=Path, help="Scratch model folder written by train.py --scratch.")
    parser.add_argument("--output", type=Path, required=True, help="New folder; its name is the name of the song.")
    parser.add_argument("--format", choices=("mod", "xm"), default="mod")
    parser.add_argument("--layout", default="kick snare hat | bass | chord | lead",
                        help="Roles of each channel, channels separated by '|'.")
    parser.add_argument("--bank", type=Path, help="ChipLoom bank folder (default: a starter bank in the output).")
    parser.add_argument("--palette", default="PAL-0001")
    parser.add_argument("--patterns", type=int, default=4)
    parser.add_argument("--rows", type=int, default=64)
    parser.add_argument("--window", type=int, default=32)
    parser.add_argument("--speed", type=int, default=6)
    parser.add_argument("--bpm", type=int, default=125)
    parser.add_argument("--temperature", type=float, default=0.9)
    parser.add_argument("--top-p", type=float, default=0.95)
    parser.add_argument("--dataset", type=Path, help="Dataset the adapter was trained on, to count plain copies.")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error(f"{args.output} is not empty: choose a new folder.")
    name = args.output.name
    layout = [channel.split() for channel in args.layout.split("|")]
    channels = len(layout)

    # The project: empty patterns, then the palette of the bank, one instrument per role of the layout.
    args.output.mkdir(parents=True, exist_ok=True)
    bank_path = args.bank
    if bank_path is None:
        bank_path = args.output / "bank"
        starter_bank.build(bank_path)
    metadata = {"sample_source": "library"}
    if args.format == "xm":
        from tracker4agents.xm import blank
        module = blank(name[:20], channels, args.patterns, args.rows, args.speed, args.bpm, metadata)
    else:
        module = Module(name[:20], [Sample("", (), 0)], [Pattern(f"Pattern {index:02d}") for index in range(args.patterns)],
                        list(range(args.patterns)), metadata, channels)
    module, inserted = SampleLibrary(bank_path).use_palette(args.palette, module)
    slots: dict[str, int] = {}
    for item in inserted["slot_map"]:
        slots.setdefault(f"{phrases.LABEL_WORDS[item['role']]}1", item["slot"])   # the first entry of each role
    wanted = [[f"{phrases.LABEL_WORDS[role]}1" for role in roles] for roles in layout]
    missing = sorted({label for labels in wanted for label in labels} - set(slots))
    if missing:
        parser.error(f"The palette has no instrument for {', '.join(missing)}; it offers {', '.join(sorted(slots))}.")
    roles = {slot: label[:-1] for label, slot in slots.items()}
    bases = {slot: phrases.sample_base(module.samples[slot - 1], "unknown" if role == "inst" else role, args.format)
             for slot, role in roles.items()}

    writer = PhraseModel(args.model, args.adapter, args.scratch)
    writer.torch.manual_seed(args.seed)

    known = training_blocks(args.dataset) if args.dataset else None
    counts = {"channel_windows": 0, "invalid_answers": 0, "left_empty": 0,
              "compared_channels": 0, "copies_of_training_channels": 0, "new_tokens": 0}
    changes: dict[str, int] = {}
    text, before, started = [], None, time.perf_counter()
    for pattern in range(args.patterns):
        for first in range(0, args.rows, args.window):
            last = min(args.rows, first + args.window) - 1
            line = f"rows {first}-{last} of {args.rows} speed {args.speed} bpm {args.bpm}"
            prompt = f"{args.format} {channels}ch\n" + ("start\n" if before is None else before) + f"now {line}\n"
            blocks: list[str] = []
            for channel, labels in enumerate(wanted):
                header = f"ch{channel + 1}:" + "".join(f" {label}" for label in labels)
                # Three answers at once cost about the time of one; the first valid one is kept, not the "best".
                answers, written = writer.generate(prompt + "".join(block + "\n" for block in blocks) + header + "\n",
                                                   3, 16 * (last - first + 1), args.temperature, args.top_p)
                counts["new_tokens"] += written
                answer, refused = first_valid([written_block(text) for text in answers], header, first, last)
                counts["invalid_answers"] += refused
                counts["left_empty"] += not answer
                parsed = phrases.parse_block(header + ("\n" + answer if answer else ""))
                used = list(dict.fromkeys(event["label"] for event in parsed["events"] if event["label"]))
                blocks.append(f"ch{channel + 1}:" + "".join(f" {label}" for label in used) + ("\n" + answer if answer else ""))
                counts["channel_windows"] += 1
                played = melody(answer, first) if known is not None else None
                counts["compared_channels"] += played is not None
                counts["copies_of_training_channels"] += played is not None and played in known
                for key, value in phrases.write_block(module, pattern, channel, parsed, slots, bases).items():
                    changes[key] = changes.get(key, 0) + value
            window_text = "\n".join(blocks) + "\n"
            print(f"pattern {pattern} rows {first}-{last} written, {round(time.perf_counter() - started)} s",
                  file=sys.stderr, flush=True)
            text.append(f"pattern {pattern} {line}\n{window_text}")
            before = f"before {line}\n{window_text}"
    seconds = time.perf_counter() - started
    if args.format == "mod" and (args.speed, args.bpm) != (6, 125):   # 6 and 125 are what a MOD starts with
        from tracker4agents.model import Cell
        from tracker4agents.patch import set_initial_timing
        opening = module.patterns[module.orders[0]]
        free = [channel for channel in range(channels) if opening.get(0, channel).effect == "000"]
        for channel in [channel for channel in range(channels) if channel not in free][:max(0, 2 - len(free))]:
            old = opening.get(0, channel)   # the speed and the tempo need two effect columns of the first row
            opening.put(0, channel, Cell(old.period, old.sample, 0, 0, old.volume))
            changes["effect_left_out"] = changes.get("effect_left_out", 0) + 1
        set_initial_timing(module, args.bpm, args.speed)
    validate(module)
    project.write_json(args.output / f"{name}.project.json", project.to_dict(module))
    (args.output / f"{name}.phrases.txt").write_text("\n".join(text), encoding="utf-8", newline="\n")
    summary = {"song": name, "format": args.format, "channels": channels, "layout": wanted,
               "patterns": args.patterns, "rows": args.rows, "speed": args.speed, "bpm": args.bpm,
               "base": args.model.name, "adapter": str(args.adapter) if args.adapter else None,
               "scratch": str(args.scratch) if args.scratch else None,
               "temperature": args.temperature, "seed": args.seed, **counts,
               "tokens_per_second": round(counts["new_tokens"] / seconds, 1), "seconds": round(seconds, 1),
               "changes_while_converting": changes,
               "note": "Written by the model alone from an empty song: a demonstration, to be judged by ear."}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
