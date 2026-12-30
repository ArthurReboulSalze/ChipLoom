"""The plan of a song: which phrase each channel plays at each order of its first playback cycle.

A song is built from phrases that come back. `plan(song)` reads a `phrases.Song` and numbers, channel by channel,
what is played at every order: 0 for a silent channel, else the number of the phrase, counted in order of first
appearance in that channel. A phrase is the note starts of the channel in the pattern, with their rows; effects,
volumes and instruments do not make a phrase new. The first time a phrase is heard, the plan also says where it
comes from:

- `new`: nothing like it was played before in the channel;
- `moved`: the rows of an earlier phrase, every note higher or lower by the same interval (`semitones`);
- `like`: a variation, sharing at least `LIKE` of its notes (same row, same pitch) with an earlier phrase;
- `rhythm`: at least `RHYTHM` of the rows of an earlier phrase, with other notes.

The thresholds are choices, not measurements. Each phrase also keeps how many notes it starts in every bar of `BAR`
rows (`notes`): how busy it is, not what it plays. A plan holds numbers only: no note, no file name, no sample
name. It still describes one song, so a reserve of plans read from modules stays with those modules.

`text` shows a plan as a grid, `followed` compares the plan of a written song with the plan it was asked to follow,
`assign` gives the rows of a plan to the channels of a layout and `columns` turns the grid into patterns and orders.
`notes_in` gives the notes a phrase starts in a span of rows and `energy` the notes started at each order.
`reserve` reads the plans of modules the owner supplies into one file, a plan per line, for a writer to draw from.
Standard library only.
"""
from __future__ import annotations

from collections import Counter
import hashlib
from itertools import permutations
import json
from pathlib import Path

from . import formats, usage
from .model import ValidationError
from .norms import _payloads
from .phrases import Song, song

SCHEMA = "chiploom.plan.v1"
LIKE = 0.5           # share of (row, pitch) in common that makes a phrase a variation of another
RHYTHM = 0.8         # share of rows in common that makes it the same rhythm
MOVED_NOTES = 3      # under this many notes, a transposed copy says nothing
BAR = 16             # rows of a bar: a phrase keeps the notes it starts in each of them
KINDS = ("new", "moved", "like", "rhythm")
# What a channel mostly plays, from the steadiest family to the one that changes most.
FAMILIES = (frozenset(usage.PERCUSSION), frozenset({"bass"}), frozenset({"chord", "pad", "texture"}),
            frozenset({"lead", "pluck"}))
ASSIGN_CHANNELS = 8  # above this, every order of the channels is too many to try


def _shared(first: set, second: set) -> float:
    return len(first & second) / len(first | second)


def origin(phrase: tuple, earlier: list[tuple]) -> dict:
    """Where a phrase comes from among the earlier phrases of its channel: `{"kind", "from", "semitones"}` with
    `from` the number (1-based) of the earlier phrase, absent for a new one. `phrase` is not in `earlier`."""
    rows = [row for row, _ in phrase]
    if len(phrase) >= MOVED_NOTES:
        for number, old in enumerate(earlier, 1):
            if [row for row, _ in old] == rows:
                gaps = {note - other for (_, note), (_, other) in zip(phrase, old)}
                if len(gaps) == 1:
                    return {"kind": "moved", "from": number, "semitones": gaps.pop()}
    notes = set(phrase)
    best, source = max(((_shared(notes, set(old)), -number) for number, old in enumerate(earlier, 1)),
                       default=(0.0, 0))
    if best >= LIKE:
        return {"kind": "like", "from": -source}
    beats = set(rows)
    for number, old in enumerate(earlier, 1):
        if _shared(beats, {row for row, _ in old}) >= RHYTHM:
            return {"kind": "rhythm", "from": number}
    return {"kind": "new"}


def plan(source: Song) -> dict:
    """The plan of the song: `grid[channel][order]` is 0 or a phrase number, `phrases[channel][number - 1]` says
    where that phrase comes from (`origin`) and how many notes it starts in each bar (`notes`), `patterns` numbers
    the patterns of the order list in order of first appearance, `roles` gives what each channel mostly plays (None
    for a channel that never plays) and `rows` the usual number of rows of a pattern."""
    count = source.channels
    known: list[list[tuple]] = [[] for _ in range(count)]
    origins: list[list[dict]] = [[] for _ in range(count)]
    grid: list[list[int]] = [[] for _ in range(count)]
    played = [Counter() for _ in range(count)]
    for section in source.sections:
        for channel, events in enumerate(section.channels):
            phrase = tuple((event.row, event.note) for event in events if event.starts)
            played[channel].update(source.roles.get(event.slot, "unknown") for event in events if event.starts)
            if not phrase:
                grid[channel].append(0)
            elif phrase in known[channel]:
                grid[channel].append(known[channel].index(phrase) + 1)
            else:
                bars = [0] * max(-(-section.pattern_rows // BAR), max(row for row, _ in phrase) // BAR + 1)
                for row, _ in phrase:
                    bars[row // BAR] += 1
                origins[channel].append(origin(phrase, known[channel]) | {"notes": bars})
                known[channel].append(phrase)
                grid[channel].append(len(known[channel]))
    numbers: dict[int, int] = {}
    lengths = Counter(section.pattern_rows for section in source.sections)
    return {"schema": SCHEMA, "format": source.format, "channels": count, "orders": len(source.sections),
            "rows": lengths.most_common(1)[0][0] if lengths else 0,
            "patterns": [numbers.setdefault(section.pattern, len(numbers)) for section in source.sections],
            "roles": [roles.most_common(1)[0][0] if roles else None for roles in played],
            "grid": grid, "phrases": origins}


def counts(value: dict) -> dict:
    """How many cells of the plan are silent, play a phrase again, or bring one of each kind."""
    result = Counter()
    for row, origins in zip(value["grid"], value["phrases"]):
        seen: set[int] = set()
        for number in row:
            if not number:
                result["rest"] += 1
            elif number in seen:
                result["again"] += 1
            else:
                seen.add(number)
                result[origins[number - 1]["kind"]] += 1
    return {key: result[key] for key in ("rest", "again") + KINDS}


def notes_in(phrase: dict, first: int, last: int) -> int | None:
    """The notes a phrase of a plan starts in the bars that begin in rows `first` to `last`; None for a plan read
    before phrases kept their notes."""
    bars = phrase.get("notes")
    if bars is None:
        return None
    return sum(count for bar, count in enumerate(bars) if first <= bar * BAR <= last)


def energy(value: dict) -> list[int]:
    """The notes all channels start at each order: where the song is thin and where it is full."""
    return [sum(sum(origins[number - 1].get("notes", ())) for number, origins in zip(column, value["phrases"]) if number)
            for column in zip(*value["grid"])]


def text(value: dict) -> str:
    """The plan as a grid, one line per channel: `-` for a silence, the number of the phrase, and after its first
    appearance a letter when it comes from an earlier one (`m` moved, `l` like, `r` rhythm)."""
    lines = []
    for channel, (row, origins) in enumerate(zip(value["grid"], value["phrases"])):
        seen: set[int] = set()
        cells = []
        for number in row:
            mark = "" if not number or number in seen else origins[number - 1]["kind"][0].replace("n", "")
            seen.add(number)
            cells.append(f"{number if number else '-':>3}{mark:1}")
        lines.append(f"ch{channel + 1:<2} {(value['roles'][channel] or '-'):8}" + "".join(cells).rstrip())
    return "\n".join(lines)


def _first_heard(row: list[int]) -> list[int]:
    """For each order, -1 for a silence, else the order where the phrase played there was first heard."""
    first: dict[int, int] = {}
    return [-1 if not number else first.setdefault(number, order) for order, number in enumerate(row)]


def followed(asked: list[list[int]], written: list[list[int]]) -> float:
    """The share of the cells of `asked` that `written` respects: silent where asked, and playing a phrase first
    heard at the same order. Phrase numbers themselves may differ. Both grids are `grid[channel][order]`."""
    total = same = 0
    for wanted, got in zip(asked, written):
        pairs = list(zip(_first_heard(wanted), _first_heard(got)))
        total += len(wanted)
        same += sum(first == second for first, second in pairs)
    return same / total if total else 1.0


def _family(roles) -> int | None:
    found = [index for index, family in enumerate(FAMILIES) if any(role in family for role in roles)]
    return found[0] if found else None


def assign(value: dict, layout: list[list[str]]) -> list[int]:
    """For each channel of the layout (its roles), the row of the plan it follows. A row goes to a channel of its
    family when there is one (a percussion row to the drums); the others go by steadiness, the row that repeats
    most to the steadiest family. Needs as many channels as the plan has."""
    count = value["channels"]
    if len(layout) != count:
        raise ValueError(f"The plan has {count} channels and the layout {len(layout)}.")
    again = []
    for row in value["grid"]:
        playing = [number for number in row if number]
        again.append(1 - len(set(playing)) / len(playing) if playing else 0.0)
    by_steadiness = sorted(range(count), key=lambda channel: (-again[channel], channel))
    rank = {channel: position for position, channel in enumerate(by_steadiness)}
    wanted = [_family(roles) for roles in layout]
    place = {channel: position for position, channel in
             enumerate(sorted(range(count), key=lambda channel: (len(FAMILIES) if wanted[channel] is None
                                                                else wanted[channel], channel)))}
    families = [_family([role] if role else []) for role in value["roles"]]
    if count > ASSIGN_CHANNELS:
        return [by_steadiness[place[channel]] for channel in range(count)]

    def score(order: tuple[int, ...]) -> tuple:
        matches = sum(wanted[channel] is not None and families[row] == wanted[channel]
                      for channel, row in enumerate(order))
        distance = sum(abs(rank[row] - place[channel]) for channel, row in enumerate(order))
        return (-matches, distance, order)
    return list(min(permutations(range(count)), key=score))


def columns(grid: list[list[int]]) -> tuple[list[tuple[int, ...]], list[int]]:
    """(the different columns of the grid in order of first appearance, the order list that plays them): two orders
    where every channel plays the same phrases are one pattern played twice."""
    found: dict[tuple[int, ...], int] = {}
    orders = [found.setdefault(column, len(found)) for column in zip(*grid)]
    return list(found), orders


def reserve(sources: list[Path], output: Path, min_orders: int = 6, overwrite: bool = False) -> dict:
    """Write the plan of every MOD and XM of `sources` (files, folders, ZIP archives, as `dataset build` reads them)
    to `output`, one JSON object per line with a neutral `id`, and return counts. A file read twice gives one plan;
    a song of fewer than `min_orders` orders is too short to have a plan worth following."""
    for source in sources:
        if not source.exists():
            raise ValidationError(f"{source}: no such file or folder.", "PLAN_INPUT")
    if output.exists() and not overwrite:
        raise ValidationError(f"{output} exists: choose another file or ask to overwrite it.", "PLAN_OUTPUT")
    seen: set[str] = set()
    skipped: Counter = Counter()
    cells: Counter = Counter()
    by_channels: Counter = Counter()
    lines = []
    for source in sources:
        for _, payload in _payloads(source):
            if payload is None:
                skipped["too_large"] += 1
                continue
            digest = hashlib.sha256(payload).hexdigest()
            if digest in seen:
                skipped["duplicate_file"] += 1
                continue
            seen.add(digest)
            try:
                value = plan(song(formats.decode(payload)))
            except (ValidationError, ValueError) as exc:
                skipped[getattr(exc, "code", None) or "unreadable"] += 1
                continue
            if value["orders"] < min_orders:
                skipped["too_short"] += 1
                continue
            cells.update(counts(value))
            by_channels[value["channels"]] += 1
            lines.append(json.dumps({"id": f"P{len(lines) + 1:05d}"} | value, separators=(",", ":")))
    if not lines:
        raise ValidationError("No plan could be read from the given sources.", "PLAN_INPUT")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    total = sum(cells.values()) or 1
    return {"schema": SCHEMA, "plans": len(lines), "skipped": dict(sorted(skipped.items())),
            "channels": {str(key): by_channels[key] for key in sorted(by_channels)},
            "cell_shares": {key: round(cells[key] / total, 4) for key in ("rest", "again") + KINDS},
            "privacy": "Numbers only, no file name and no note; each line still describes one song: keep the file "
                       "on the machine that built it."}


def read_reserve(path: Path) -> list[dict]:
    """The plans of a file written by `reserve`."""
    try:
        values = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        raise ValidationError(f"{path}: not a readable reserve of plans.", "PLAN_INPUT") from exc
    if not values or any(not isinstance(value, dict) or value.get("schema") != SCHEMA for value in values):
        raise ValidationError(f"{path}: not a reserve of plans ({SCHEMA}).", "PLAN_INPUT")
    return values
