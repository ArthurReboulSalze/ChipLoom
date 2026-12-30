"""Let the model write a new song, window after window and channel after channel, into a ChipLoom project.

    python training/write.py --model exports/model/base/SmolLM3-3B-Base --adapter exports/model/runs/name/adapter \\
        --output exports/song-name [--format mod] [--layout "kick snare hat | bass | chord | lead"]
        [--patterns 4 | --plans exports/plans-name.jsonl [--plan P00012]]

The song starts from nothing (`start`). For each window of rows the model receives the window played before
and, one channel at a time, the header of the channel with the instruments chosen in `--layout`; it writes the
lines of that channel knowing the channels already written. Three answers are drawn at once and the first one that
holds an event, is valid phrase text, stays in the rows of the window and uses only its instruments is kept (else
the channel is empty).

Without a plan the song is `--patterns` patterns written one after the other. With `--plans` (a reserve written by
`plan_reserve.py`) the song follows the plan of a real song, drawn by `--seed` among those that fit the layout and
the length asked (`--plan` names one): which phrase each channel plays at each order (`tracker4agents/plans.py`).
The program does what needs no model: a silent channel stays empty, a phrase that comes back is copied, a phrase
moved up or down is transposed, and two orders that play the same phrases are one pattern. The model writes the
phrases that are new, knowing the channels already laid. Six answers are drawn; one that plays a phrase the channel
already has is passed over, and among the others the one kept starts the number of notes closest to what the plan
asks for that phrase in those rows, so the song is thin and full where the real one is (a phrase the plan leaves
without a note in a window stays silent there). When every answer plays a known phrase, six more are drawn with the
channel silent in the window before, so there is nothing to play again; when the closest answer is far from the
notes asked, six more are drawn and the closest of all is kept. For a variation of an earlier phrase the model is
shown the window of that phrase as the window before: a trial, the model was not trained for it. `summary.json`
then holds the plan, how far the written song follows it (`plan.followed`) and the notes asked and written.

The instruments are the entries of a palette of a ChipLoom bank (`--bank`, default: a starter bank built in the
output folder; `--palette`): one per role, tuned by measurement, so the heard pitches of the text land on the
right written notes. The folder receives `<name>.project.json` (validated), `<name>.phrases.txt` (the text of every
pattern, written or copied), `<name>.plan.txt` with a plan, and `summary.json`: tries, changes made while
converting, and, with `--dataset`, how many written channels play the notes of a channel of the training songs,
among those long enough to tell. Export and render it with the normal commands.

A demonstration of the chain, not a finished composer. Needs the training environment and the checkout.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from models import PhraseModel  # noqa: E402
from sample import HEADER, check, written_block  # noqa: E402
from tracker4agents import phrases, plans, project, starter_bank  # noqa: E402
from tracker4agents.model import Module, Pattern, Sample, ValidationError, validate  # noqa: E402
from tracker4agents.sample_library import SampleLibrary  # noqa: E402


COPY_NOTES, COPY_KINDS = 8, 3   # a shorter or plainer block (a kick on every beat) is commonplace, not copied
DRAWS, ROUNDS = 6, 2            # along a plan: answers drawn at once, and how many times at most
FAR = 2                         # an answer with over twice the notes asked, or under half, is far from them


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


def played(lines: str) -> tuple:
    """The note starts of a block as (row, note name): what makes two blocks of a channel the same phrase."""
    result = []
    for line in lines.split("\n"):
        row, *rest = line.split(" ")
        if row.isdigit() and rest and phrases.NOTE_TEXT.fullmatch(rest[0]):
            result.append((int(row), rest[0]))
    return tuple(result)


def sort_answers(candidates: list[str], header: str, first: int, last: int,
                 known: set[tuple]) -> tuple[list[str], list[str], int]:
    """(the valid answers with a note start that play none of `known`, those that play one of them, how many
    answers were refused as invalid)."""
    new, old, refused = [], [], 0
    for candidate in candidates:
        result = check(header, candidate, first, last)
        if not (result["parses"] and result["rows"] and result["instruments"] and result["notes"]):
            refused += 1
        else:
            (old if played(candidate) in known else new).append(candidate)
    return new, old, refused


def closest(answers: list[str], notes: int | None) -> str:
    """The answer that starts the number of notes closest to `notes`, the first drawn among equals; the first
    answer when no number is asked, an empty text when there is no answer."""
    if not answers or notes is None:
        return answers[0] if answers else ""
    return min(answers, key=lambda answer: abs(len(played(answer)) - notes))


def far(written: int, notes: int | None) -> bool:
    """Whether `written` notes are far from the `notes` asked: over `FAR` times as many, or under one in `FAR`."""
    return notes is not None and not notes <= written * FAR <= notes * FAR * FAR


def without(window: str, channel: int) -> str:
    """The text of a window with the channel silent: its header alone, without instruments or lines."""
    mine, result, skip = f"ch{channel + 1}:", [], False
    for line in window.splitlines():
        if HEADER.match(line):
            skip = line.startswith(mine)
            result.append(mine if skip else line)
        elif not skip:
            result.append(line)
    return "".join(line + "\n" for line in result)


def moved(lines: str, semitones: int) -> str:
    """The lines of a phrase with every note `semitones` higher, kept in the range of phrase text by octaves."""
    result = []
    for line in lines.split("\n"):
        parts = line.split(" ")
        if len(parts) > 1 and phrases.NOTE_TEXT.fullmatch(parts[1]):
            number = phrases.note_number(parts[1]) + semitones
            while number < phrases.LOWEST:
                number += 12
            while number > phrases.HIGHEST:
                number -= 12
            parts[1] = phrases.note_name(number)
        result.append(" ".join(parts))
    return "\n".join(result)


def draw_plan(reserve: list[dict], channels: int, rows: int, low: int, high: int, seed: int, name: str | None) -> dict:
    """The plan named `name`, or one drawn by `seed` among those of `channels` channels, patterns of `rows` rows and
    `low` to `high` orders. ValueError says what the reserve lacks."""
    if name:
        found = [plan for plan in reserve if plan["id"] == name]
        if not found or found[0]["channels"] != channels:
            raise ValueError(f"No plan {name} of {channels} channels in the reserve.")
        return found[0]
    fitting = [plan for plan in reserve
               if plan["channels"] == channels and plan["rows"] == rows and low <= plan["orders"] <= high]
    if not fitting:
        raise ValueError(f"No plan of {channels} channels, {rows} rows and {low} to {high} orders in the reserve.")
    return random.Random(seed).choice(sorted(fitting, key=lambda plan: plan["id"]))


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
    parser.add_argument("--patterns", type=int, default=4, help="Without a plan: how many patterns to write.")
    parser.add_argument("--plans", type=Path, help="Reserve of plans written by plan_reserve.py: follow one of them.")
    parser.add_argument("--plan", help="The id of the plan to follow (default: drawn by --seed).")
    parser.add_argument("--min-orders", type=int, default=8, help="Shortest plan to draw.")
    parser.add_argument("--max-orders", type=int, default=24, help="Longest plan to draw.")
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

    # The plan: the grid of the song in the channels of the layout, then its patterns and its order list.
    plan = grid = origins = None
    orders = list(range(args.patterns))
    columns: list[tuple[int, ...]] = []
    if args.plans:
        try:
            plan = draw_plan(plans.read_reserve(args.plans), channels, args.rows, args.min_orders, args.max_orders,
                             args.seed, args.plan)
        except (ValidationError, ValueError) as exc:
            parser.error(str(exc))
        followed_rows = plans.assign(plan, layout)
        grid = [plan["grid"][row] for row in followed_rows]
        origins = [plan["phrases"][row] for row in followed_rows]
        columns, orders = plans.columns(grid)
        args.patterns = len(columns)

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
        module.orders = list(orders)
    else:
        module = Module(name[:20], [Sample("", (), 0)], [Pattern(f"Pattern {index:02d}") for index in range(args.patterns)],
                        list(orders), metadata, channels)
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

    known_blocks = training_blocks(args.dataset) if args.dataset else None
    counts = {"channel_windows": 0, "written_by_the_model": 0, "copied": 0, "moved": 0, "silent": 0,
              "invalid_answers": 0, "left_empty": 0, "known_phrases_kept": 0, "asked_without_the_channel_before": 0,
              "notes_asked": 0, "notes_written": 0, "far_from_the_notes_asked": 0,
              "compared_channels": 0, "copies_of_training_channels": 0, "new_tokens": 0}
    changes: dict[str, int] = {}
    started = time.perf_counter()
    firsts = list(range(0, args.rows, args.window))
    texts: dict[int, list[tuple[str, str]]] = {}        # pattern -> (rows line, text of the window) per window
    answers: dict[tuple[int, int], list[str]] = {}      # (channel, phrase number) -> its lines per window
    home: dict[tuple[int, int], int] = {}               # (channel, phrase number) -> the pattern it was written in

    def draw(prompt: str, count: int, first: int, last: int) -> list[str]:
        drawn, written = writer.generate(prompt, count, 16 * (last - first + 1), args.temperature, args.top_p)
        counts["new_tokens"] += written
        return [written_block(text) for text in drawn]

    def ask(prompt: str, header: str, first: int, last: int, known: set[tuple] | None = None,
            notes: int | None = None, alone: str | None = None) -> str:
        """The lines the model writes under `header`. Without a plan (`known` is None), the first valid answer of
        three. Along a plan, `DRAWS` answers a round: the one kept plays no phrase of `known` and starts the number
        of notes closest to `notes`. A second round is drawn when every answer played a known phrase, then from
        `alone` (the prompt where the channel is silent in the window before), or when the closest answer is far
        from `notes`. A known phrase is only kept when no answer of any round is new."""
        if known is None:
            answer, refused = first_valid(draw(prompt + header + "\n", 3, first, last), header, first, last)
            counts["invalid_answers"] += refused
        else:
            fresh, known_again, answer = [], [], ""
            for turn in range(ROUNDS):
                bare = bool(turn) and not fresh and alone is not None
                counts["asked_without_the_channel_before"] += bare
                new, old, refused = sort_answers(draw((alone if bare else prompt) + header + "\n", DRAWS, first, last),
                                                 header, first, last, known)
                counts["invalid_answers"] += refused
                fresh += new
                known_again += old
                answer = closest(fresh, notes)
                if answer and not far(len(played(answer)), notes):
                    break
            counts["known_phrases_kept"] += not answer and bool(known_again)
            answer = answer or closest(known_again, notes)
            if answer and notes is not None:
                counts["notes_asked"] += notes
                counts["notes_written"] += len(played(answer))
                counts["far_from_the_notes_asked"] += far(len(played(answer)), notes)
        counts["written_by_the_model"] += 1
        counts["left_empty"] += not answer
        heard = melody(answer, first) if known_blocks is not None else None
        counts["compared_channels"] += heard is not None
        counts["copies_of_training_channels"] += heard is not None and heard in known_blocks
        return answer

    for pattern in range(args.patterns):
        position = orders.index(pattern)                 # the pattern is written where it is first played
        column = columns[pattern] if plan else None
        texts[pattern] = []
        for index, first in enumerate(firsts):
            last = min(args.rows, first + args.window) - 1
            line = f"rows {first}-{last} of {args.rows} speed {args.speed} bpm {args.bpm}"
            before = texts[pattern][index - 1] if index else texts[orders[position - 1]][-1] if position else None
            head = f"{args.format} {channels}ch\n"
            usual = head + ("start\n" if before is None else f"before {before[0]}\n{before[1]}") + f"now {line}\n"
            lines: dict[int, str] = {}
            to_write = []
            for channel in range(channels):
                number = column[channel] if plan else None
                if number is None:
                    to_write.append(channel)
                elif not number:
                    lines[channel] = ""
                    counts["silent"] += 1
                elif home.get((channel, number), pattern) != pattern:   # written in an earlier pattern
                    lines[channel] = answers[channel, number][index]
                    counts["copied"] += 1
                else:
                    origin = origins[channel][number - 1]
                    if origin["kind"] == "moved" and (channel, origin["from"]) in answers:
                        lines[channel] = moved(answers[channel, origin["from"]][index], origin["semitones"])
                        counts["moved"] += 1
                    elif plans.notes_in(origin, first, last) == 0:   # the phrase plays in other rows of the pattern
                        lines[channel] = ""
                        counts["silent"] += 1
                    else:
                        to_write.append(channel)
            blocks: dict[int, str] = {}
            parsed: dict[int, dict] = {}

            def lay(channel: int, answer: str) -> None:
                header = f"ch{channel + 1}:" + "".join(f" {label}" for label in wanted[channel])
                parsed[channel] = phrases.parse_block(header + ("\n" + answer if answer else ""))
                used = list(dict.fromkeys(event["label"] for event in parsed[channel]["events"] if event["label"]))
                blocks[channel] = f"ch{channel + 1}:" + "".join(f" {label}" for label in used) + ("\n" + answer if answer else "")
                lines[channel] = answer

            for channel in sorted(lines):
                lay(channel, lines[channel])
            for channel in to_write:
                header = f"ch{channel + 1}:" + "".join(f" {label}" for label in wanted[channel])
                prompt, known, notes, alone = usual, None, None, None
                laid = "".join(blocks[done] + "\n" for done in blocks)
                if plan:
                    number = column[channel]
                    origin = origins[channel][number - 1]
                    notes = plans.notes_in(origin, first, last)
                    known = {played(answers[key][index]) for key in answers
                             if key[0] == channel and home[key] != pattern}
                    shown = before
                    if origin["kind"] in ("like", "rhythm") and (channel, origin["from"]) in answers:
                        shown = texts[home[channel, origin["from"]]][index]   # the window of the phrase to vary
                        prompt = head + f"before {shown[0]}\n{shown[1]}now {line}\n"
                    if shown is not None and without(shown[1], channel) != shown[1]:
                        alone = head + f"before {shown[0]}\n{without(shown[1], channel)}now {line}\n" + laid
                lay(channel, ask(prompt + laid, header, first, last, known, notes, alone))
            for channel in range(channels):
                counts["channel_windows"] += 1
                for key, value in phrases.write_block(module, pattern, channel, parsed[channel], slots, bases).items():
                    changes[key] = changes.get(key, 0) + value
            texts[pattern].append((line, "".join(blocks[channel] + "\n" for channel in range(channels))))
            print(f"pattern {pattern + 1} of {args.patterns} rows {first}-{last}: {len(to_write)} channels written, "
                  f"{round(time.perf_counter() - started)} s", file=sys.stderr, flush=True)
            for channel in range(channels):
                if plan and column[channel]:
                    answers.setdefault((channel, column[channel]), []).append(lines[channel])
                    home.setdefault((channel, column[channel]), pattern)
    text = [f"pattern {pattern} {line}\n{window}" for pattern in range(args.patterns) for line, window in texts[pattern]]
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
    followed = None
    if plan:
        asked = "\n".join(f"ch{channel + 1:<2} {' '.join(layout[channel]):16}"
                          + "".join(f"{number if number else '-':>4}" for number in grid[channel])
                          for channel in range(channels))
        result = plans.plan(phrases.song(module))
        followed = {"id": plan["id"], "plan_row_of_each_channel": [row + 1 for row in followed_rows],
                    "cells": plans.counts({"grid": grid, "phrases": origins}),
                    "followed": round(plans.followed(grid, result["grid"]), 3),
                    "notes_asked_at_each_order": plans.energy({"grid": grid, "phrases": origins}),
                    "notes_written_at_each_order": plans.energy(result)}
        (args.output / f"{name}.plan.txt").write_text(
            f"plan {plan['id']}: {len(orders)} orders, {args.patterns} patterns\norders "
            + " ".join(str(order) for order in orders) + f"\n{asked}\n"
            + "".join(f"{label:20}" + "".join(f"{count:>4}" for count in followed[key]) + "\n" for label, key in
                      (("notes asked", "notes_asked_at_each_order"), ("notes written", "notes_written_at_each_order"))),
            encoding="utf-8", newline="\n")
    summary = {"song": name, "format": args.format, "channels": channels, "layout": wanted,
               "patterns": args.patterns, "orders": len(orders), "plan": followed,
               "rows": args.rows, "speed": args.speed, "bpm": args.bpm,
               "base": args.model.name, "adapter": str(args.adapter) if args.adapter else None,
               "scratch": str(args.scratch) if args.scratch else None,
               "temperature": args.temperature, "seed": args.seed, **counts,
               "tokens_per_second": round(counts["new_tokens"] / seconds, 1), "seconds": round(seconds, 1),
               "changes_while_converting": changes,
               "note": ("Written by the model along the plan of a real song, from an empty song" if plan else
                        "Written by the model alone from an empty song") + ": a demonstration, to be judged by ear."}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
