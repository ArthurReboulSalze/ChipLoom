"""Tracker phrases as text that means the same thing in every song: what a local phrase model reads and writes.

In a module, a cell names a sample slot and a written note, and both are private to the song: slot 03 is a bass
here and a snare there, and a written C sounds whatever note the sample was recorded at. `song(module)` follows
the playback timeline (as `report` and `usage` do) and turns every played cell into an event that can be
compared across songs:

- the instrument is the slot's role from `usage.study` (`kick`, `bass`, `lead` ...). A text numbers the
  instruments of each role in the order they first appear in it (`lead1`, `lead2`): a label is local to one text;
- the note is the heard pitch, `C-4` being middle C (261.63 Hz) in a MOD and an XM alike, for a slot whose pitch
  `sample_library.estimate_pitch` measures. The common detune of the song (every sample 30 cents sharp) is
  removed first, so two samples 80 cents apart land a semitone apart and not on the same note;
- a percussion slot, or a slot without a measurable pitch that plays one or two notes, is anchored: its most
  played note is written `C-4` and the others keep their distance to it;
- a melodic slot without a measurable pitch keeps its written notes (its reference note is taken as `C-4`);
- the effect and the XM volume column are kept as written.

Text form (`block_text`), one event per line under a channel header that lists the instruments of the block:

    ch2: bass1
    00 A-1 bass1
    02 A-1 C30
    06 A-2 bass1 v30 A04
    07 ===

`ROW [NOTE] [INSTRUMENT] [vVV] [EEE]`: decimal row in its pattern, note or `===` (XM key off), instrument label,
XM volume byte, effect. Empty fields are left out and empty rows are not written. As in a tracker, a note
without a label plays the last instrument of the channel and keeps its volume; the first note of a block names
its instrument even when the cell did not, so a block can be read alone. `parse_block` reads the lines back.

`windows` cuts the played rows of each order into windows aligned on the rows of the pattern, and
`example_text` writes one as a prompt (the window before, in the channel order of the song) and a completion
(the channels of the window in any order, so each channel is written knowing the ones listed before it).

Nothing here keeps a file name, a title or a sample name. The events hold the notes of the song, so texts built
from a reference module are for local use (see `dataset`), never for publication.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import math
import re

from . import usage
from .model import EMPTY, NOTES, PITCHES, XM_KEY_OFF, XM_KEY_OFF_NAME, Module, ValidationError, playback_plan
from .sample_library import estimate_pitch

C4_HZ = 261.6256
MIDDLE_C = 60               # the number of C-4 in heard pitch (MIDI numbering)
REFERENCE_NOTE = 49         # XM C-4, or MOD C-2 (period 428) in XM numbering: where the pitch estimate stands
KEY_OFF = -1
LOWEST, HIGHEST = 12, 131   # C-0 to B-9: one digit for the octave
BETWEEN_NOTES = 0.25        # semitones off the pitch grid of the song past which a sample sits between two notes
LABEL_WORDS = {role: role for role in usage.ROLE_ORDER} | {"unknown": "inst"}
ROW_TEXT = re.compile(r"\d{2,3}")
NOTE_TEXT = re.compile(r"[A-G][-#]\d")
LABEL_TEXT = re.compile(r"(%s)[1-9]\d*" % "|".join(sorted(set(LABEL_WORDS.values()))))
VOLUME_TEXT = re.compile(r"v[0-9A-F]{2}")
EFFECT_TEXT = re.compile(r"[0-9A-Z][0-9A-F]{2}")
HEADER_TEXT = re.compile(r"ch([1-9]\d?):((?: \S+)*)")


@dataclass(frozen=True)
class Event:
    """One written cell of a channel. `note` is the heard pitch (60 is C-4), KEY_OFF or None; `slot` is the
    sample slot the note plays (or the slot written alone), 0 when none is known; `named` tells whether the
    cell wrote the slot number itself; `volume` is the XM volume byte and `effect` three characters or ""."""
    row: int
    note: int | None = None
    slot: int = 0
    named: bool = False
    volume: int = 0
    effect: str = ""

    @property
    def starts(self) -> bool:
        return self.note is not None and self.note != KEY_OFF


@dataclass
class Section:
    """One visit of an order: the rows of its pattern that were played, and the events of each channel."""
    order: int
    pattern: int
    pattern_rows: int
    rows: list[int] = field(default_factory=list)
    timing: dict[int, tuple[int, int]] = field(default_factory=dict)   # row -> (speed, bpm) on its first visit
    channels: list[list[Event]] = field(default_factory=list)


@dataclass
class Window:
    """Consecutive played rows of one section, at most `rows` of them, aligned on multiples of `rows`."""
    section: int
    first: int
    last: int
    rows: int
    pattern_rows: int
    speed: int
    bpm: int
    channels: list[list[Event]]

    @property
    def note_starts(self) -> int:
        return sum(event.starts for events in self.channels for event in events)


@dataclass
class Song:
    format: str
    channels: int
    roles: dict[int, str]
    tuning: dict[int, dict]
    sections: list[Section]
    measures: dict


def note_name(number: int) -> str:
    return f"{PITCHES[number % 12]}{number // 12 - 1}"


def note_number(name: str) -> int:
    return PITCHES.index(name[:2]) + 12 * (int(name[2]) + 1)


def _tuning(module: Module, roles: dict[int, str], played: dict[int, Counter]) -> tuple[dict[int, dict], float]:
    """Per played slot, how a written note number becomes a heard pitch (`base` is added to it), and the common
    detune of the song in semitones."""
    pitches: dict[int, float] = {}
    result: dict[int, dict] = {}
    for slot, notes in played.items():
        sample = module.samples[slot - 1] if 0 < slot <= len(module.samples) else None
        modal = min(notes, key=lambda number: (-notes[number], number))
        anchored = {"mode": "anchored", "base": MIDDLE_C - modal}
        if sample is None or not sample.pcm:
            result[slot] = {"mode": "assumed", "base": MIDDLE_C - REFERENCE_NOTE}
        elif roles.get(slot) in usage.PERCUSSION:
            result[slot] = anchored
        else:
            hz = estimate_pitch(sample, module.format)["estimated_hz_at_c2"]
            if hz:
                pitches[slot] = 12 * math.log2(hz / C4_HZ)
            elif len(notes) <= 2:
                result[slot] = anchored
            else:
                result[slot] = {"mode": "assumed", "base": MIDDLE_C - REFERENCE_NOTE}
    # The common detune is the circular mean of the distance of each pitch to the semitone grid, weighted by use.
    turn = 2 * math.pi
    sine = sum(sum(played[slot].values()) * math.sin(turn * pitch) for slot, pitch in pitches.items())
    cosine = sum(sum(played[slot].values()) * math.cos(turn * pitch) for slot, pitch in pitches.items())
    detune = math.atan2(sine, cosine) / turn if pitches else 0.0
    for slot, pitch in pitches.items():
        shift = round(pitch - detune)
        result[slot] = {"mode": "tuned", "base": MIDDLE_C - REFERENCE_NOTE + shift,
                        "residual": round(pitch - detune - shift, 4)}
    return result, detune


def _in_range(number: int) -> tuple[int, bool]:
    folded = False
    while number < LOWEST:
        number, folded = number + 12, True
    while number > HIGHEST:
        number, folded = number - 12, True
    return number, folded


def _phrase_effect(value) -> str:
    """The effect of a cell as phrase text, or "" for none and for the ones a phrase does not carry: Bxx and Dxx
    say where the song goes next (the rows of a window already show it), E6x loops rows of the pattern, and E0x
    is the Amiga filter, which replay engines disagree on and songs often use as a blinking light."""
    if not (value.command or value.param) or value.command in (11, 13):
        return ""
    if value.command == 14 and value.param >> 4 in (0, 6):
        return ""
    return value.effect


def song(module: Module) -> Song:
    """The module as sections of events along its first playback cycle, with roles and heard pitches."""
    study = usage.study(module)
    roles = {entry["slot"]: entry["role"] for entry in study["slots"]}
    xm = module.format == "xm"
    count = module.channels
    current = [0] * count
    played: dict[int, Counter] = {}
    sections: list[Section] = []
    last_order = None
    dropped = 0
    for item in playback_plan(module)["timeline"]:
        pattern = module.patterns[item["pattern"]]
        if item["order"] != last_order:
            sections.append(Section(item["order"], item["pattern"], pattern.rows, channels=[[] for _ in range(count)]))
            last_order = item["order"]
        section = sections[-1]
        row = item["row"]
        if row in section.timing:
            continue   # a pattern loop plays the row again; the text keeps the rows as written, once
        section.rows.append(row)
        section.timing[row] = (item["speed"], item["bpm"])
        for channel in range(count):
            value = pattern.get(row, channel)
            if value == EMPTY:
                continue
            if value.sample:
                current[channel] = value.sample
            key_off = xm and value.period == XM_KEY_OFF
            starts = bool(value.period) and not key_off
            slot = value.sample or (current[channel] if starts else 0)
            number = KEY_OFF if key_off else None
            if starts:
                number = value.period if xm else NOTES.index(value.note) + 37   # MOD C-1 is XM C-3 (37)
                played.setdefault(slot, Counter())[number] += 1
            effect = _phrase_effect(value)
            dropped += bool(value.command or value.param) and not effect
            if number is None and not value.sample and not value.volume and not effect:
                continue   # the cell only held an effect that is not part of a phrase
            section.channels[channel].append(Event(row, number, slot, bool(value.sample), value.volume, effect))
    tuning, detune = _tuning(module, roles, played)
    counts: Counter = Counter()
    for section in sections:
        section.rows.sort()
        for channel, events in enumerate(section.channels):
            heard = []
            for event in sorted(events, key=lambda item: item.row):
                if event.starts:
                    info = tuning.get(event.slot, {"mode": "assumed", "base": MIDDLE_C - REFERENCE_NOTE})
                    number, folded = _in_range(event.note + info["base"])
                    counts[info["mode"]] += 1
                    counts["between_notes"] += abs(info.get("residual", 0.0)) > BETWEEN_NOTES
                    counts["folded"] += folded
                    event = Event(event.row, number, event.slot, event.named, event.volume, event.effect)
                heard.append(event)
            section.channels[channel] = heard
    measures = {"note_starts": sum(counts[mode] for mode in ("tuned", "anchored", "assumed")),
                "tuned": counts["tuned"], "anchored": counts["anchored"], "assumed": counts["assumed"],
                "between_notes": counts["between_notes"], "folded": counts["folded"],
                "detune_cents": round(detune * 100, 1), "effects_dropped": dropped, "sections": len(sections),
                "rows": sum(len(section.rows) for section in sections)}
    return Song(module.format, count, roles, tuning, sections, measures)


def windows(source: Song, rows: int = 32) -> list[Window]:
    """The played rows of the song as windows in playing order. A window never crosses an order, and starts on
    a multiple of `rows` in its pattern (or where the order was entered), so row numbers keep their meaning."""
    result = []
    for index, section in enumerate(source.sections):
        groups: dict[int, list[int]] = {}
        for row in section.rows:
            groups.setdefault(row // rows, []).append(row)
        for group in sorted(groups):
            first, last = groups[group][0], groups[group][-1]
            speed, bpm = section.timing[first]
            result.append(Window(index, first, last, len(groups[group]), section.pattern_rows, speed, bpm,
                                 [[event for event in events if first <= event.row <= last]
                                  for events in section.channels]))
    return result


class Labels:
    """The instrument labels of one text: the role and a number, in order of first appearance."""

    def __init__(self, roles: dict[int, str]):
        self.roles = roles
        self.names: dict[int, str] = {}
        self.counts: Counter = Counter()

    def of(self, slot: int) -> str:
        if slot not in self.names:
            word = LABEL_WORDS[self.roles.get(slot, "unknown")]
            self.counts[word] += 1
            self.names[slot] = f"{word}{self.counts[word]}"
        return self.names[slot]


def block_text(channel: int, events: list[Event], labels: Labels) -> str:
    """One channel of a window: `chN:` and the labels it uses, then one line per written row."""
    lines, used = [], []
    established = 0   # the slot the lines above have named last
    for event in events:
        parts = [f"{event.row:02d}"]
        if event.note is not None:
            parts.append(XM_KEY_OFF_NAME if event.note == KEY_OFF else note_name(event.note))
        if event.slot and (event.named or (event.starts and event.slot != established)):
            label = labels.of(event.slot)
            established = event.slot
            parts.append(label)
            if label not in used:
                used.append(label)
        if event.volume:
            parts.append(f"v{event.volume:02X}")
        if event.effect:
            parts.append(event.effect)
        lines.append(" ".join(parts))
    return "\n".join([f"ch{channel + 1}:" + "".join(f" {label}" for label in used)] + lines)


def parse_block(text: str) -> dict:
    """Read a block back: `{"channel": 0-based, "labels": [...], "events": [{"row", "note", "label", "volume",
    "effect"}]}` with `note` as a heard pitch number, KEY_OFF or None. Raises PHRASE_TEXT on a malformed line."""
    lines = text.strip("\n").split("\n")
    header = HEADER_TEXT.fullmatch(lines[0])
    if not header:
        raise ValidationError(f"Phrase block: expected a header such as 'ch2: bass1', got {lines[0]!r}.", "PHRASE_TEXT")
    events = []
    for line in lines[1:]:
        tokens = line.split(" ")
        if not ROW_TEXT.fullmatch(tokens[0]) or len(tokens) < 2:
            raise ValidationError(f"Phrase line {line!r}: expected 'ROW [NOTE] [INSTRUMENT] [vVV] [EEE]'.", "PHRASE_TEXT")
        event = {"row": int(tokens[0]), "note": None, "label": None, "volume": 0, "effect": ""}
        rest = tokens[1:]
        if rest and (rest[0] == XM_KEY_OFF_NAME or NOTE_TEXT.fullmatch(rest[0])):
            event["note"] = KEY_OFF if rest[0] == XM_KEY_OFF_NAME else note_number(rest[0])
            rest = rest[1:]
        if rest and LABEL_TEXT.fullmatch(rest[0]):
            event["label"], rest = rest[0], rest[1:]
        if rest and VOLUME_TEXT.fullmatch(rest[0]):
            event["volume"], rest = int(rest[0][1:], 16), rest[1:]
        if rest and EFFECT_TEXT.fullmatch(rest[0]):
            event["effect"], rest = rest[0], rest[1:]
        if rest:
            raise ValidationError(f"Phrase line {line!r}: cannot read {rest[0]!r}.", "PHRASE_TEXT")
        events.append(event)
    return {"channel": int(header.group(1)) - 1, "labels": header.group(2).split(), "events": events}


def _window_line(word: str, window: Window) -> str:
    return (f"{word} rows {window.first}-{window.last} of {window.pattern_rows} "
            f"speed {window.speed} bpm {window.bpm}")


def example_text(source: Song, before: Window | None, now: Window, order: list[int] | None = None) -> tuple[str, str]:
    """(prompt, completion) for one window. The prompt gives the format, the window played before it (`start`
    at the beginning of the song) and the rows to write; the completion lists the channels of the window in
    `order` (default: the order of the song) and ends with `end`."""
    labels = Labels(source.roles)
    head = [f"{source.format} {source.channels}ch"]
    if before is None:
        head.append("start")
    else:
        head.append(_window_line("before", before))
        head.extend(block_text(channel, events, labels) for channel, events in enumerate(before.channels))
    head.append(_window_line("now", now))
    order = list(range(source.channels)) if order is None else order
    body = [block_text(channel, now.channels[channel], labels) for channel in order]
    return "\n".join(head) + "\n", "\n".join(body + ["end"]) + "\n"


def skeleton(window: Window, minimum: int = 12) -> str | None:
    """The rhythm and intervals of the window per channel, without instruments, effects or key: what two copies
    of one song share whatever their samples and transposition. An interval is counted from the last note of the same
    sample: from a drum to a bass it would change with the key. None under `minimum` note starts."""
    parts = []
    for events in window.channels:
        line: list[str] = []
        previous: dict[int, int] = {}
        for event in events:
            if event.note == KEY_OFF:
                line.append(f"{event.row - window.first}=")
            elif event.note is not None:
                line.append(f"{event.row - window.first}:{event.note - previous.get(event.slot, event.note)}")
                previous[event.slot] = event.note
        if line:
            parts.append(" ".join(line))
    return "|".join(sorted(parts)) if window.note_starts >= minimum else None


# --- from phrase text back to cells -----------------------------------------------------------------

def sample_base(sample, role: str | None, fmt: str = "mod") -> int:
    """For a sample of a project, what is added to a written note (XM numbering, MOD C-1 being 37) to get its
    heard pitch: the measured pitch of a melodic sample, the reference note for a percussion or an unpitched one
    (`C-4` in phrase text then plays the sample at its own rate). The inverse of what `song` does to a reference."""
    if role not in usage.PERCUSSION and sample.pcm:
        hz = estimate_pitch(sample, fmt)["estimated_hz_at_c2"]
        if hz:
            return MIDDLE_C - REFERENCE_NOTE + round(12 * math.log2(hz / C4_HZ))
    return MIDDLE_C - REFERENCE_NOTE


def write_block(module: Module, pattern: int, channel: int, parsed: dict, slots: dict[str, int],
                bases: dict[int, int]) -> dict:
    """Put a parsed block (`parse_block`) into a channel of a pattern. `slots` gives the sample slot of each
    instrument label and `bases` the `sample_base` of each slot. A note outside the range of the format is moved
    by octaves, a MOD key off becomes a `C00` cut, an XM volume byte is left out of a MOD, and an effect the
    format refuses is left out (the cell itself too if it still does not validate). Returns the counts of those
    changes with the cells written; the caller validates the module."""
    from .model import XM_NOTES, cell, validate_cell
    xm = module.format == "xm"
    target = module.patterns[pattern]
    low, high = (1, 96) if xm else (37, 72)
    counts: Counter = Counter()
    current = 0   # the slot the lines above have named last: a note without a label plays it
    for event in parsed["events"]:
        slot = slots.get(event["label"], 0) if event["label"] else 0
        if event["label"] and not slot:
            counts["unknown_instrument"] += 1
            continue
        current = slot or current
        note, effect, volume = None, event["effect"] or "000", event["volume"]
        if event["note"] == KEY_OFF:
            if xm:
                note = XM_KEY_OFF_NAME
            elif effect == "000":
                effect = "C00"
                counts["key_off_as_cut"] += 1
        elif event["note"] is not None:
            number = event["note"] - bases.get(current, MIDDLE_C - REFERENCE_NOTE)
            while number < low:
                number, counts["moved_by_octaves"] = number + 12, counts["moved_by_octaves"] + 1
            while number > high:
                number, counts["moved_by_octaves"] = number - 12, counts["moved_by_octaves"] + 1
            note = XM_NOTES[number - 1] if xm else NOTES[number - 37]
        if volume and not xm:
            volume, counts["volume_left_out"] = 0, counts["volume_left_out"] + 1
        value = None
        for attempt in (effect, "000"):
            try:
                value = cell(note, slot, attempt, module.format, volume)
                if xm:
                    from .xm import validate_xm_cell
                    validate_xm_cell(value, event["row"], channel, pattern, len(module.samples), len(module.orders),
                                     module.channels, target.rows)
                else:
                    validate_cell(value, event["row"], channel, pattern, len(module.samples), len(module.orders),
                                  module.channels, target.rows)
                break
            except ValidationError:
                value = None
                counts["effect_left_out"] += attempt != "000"
        if value is None:
            counts["cell_left_out"] += 1
        elif value != EMPTY:
            target.put(event["row"], channel, value)
            counts["cells"] += 1
    return dict(counts)
