"""The ChipLoom console bank: sounds built the way 8-bit console and handheld sound chips build them.

`build(path)` writes an ordinary sample bank from recipes, like `starter_bank` (nothing is downloaded, recorded or
taken from a machine or a game): pulse waves at the four duties of those chips (12.5, 25, 50 and 75 %), the
16-level stair triangle, 32-step waves of 16 levels (handheld wave channels) and of 32 levels (wave-table
consoles), and the noise of a 15-bit shift register, long or short. The shapes follow published descriptions of
the chips; the sounds are 8-bit tracker samples inspired by them, not an emulation.

Every pitched sound plays C when C is written (basses an octave lower), like the starter bank. The noise loops are
a noise channel, not finished drums: play a short note and end it with `ECx` or a volume slide for a hat, a longer
one for a snare. Built on request: `samples bank --console`, the Bank menu, the `samples_bank` tool.
"""
from __future__ import annotations

from pathlib import Path

from .starter_bank import C3, C4, _harmonics, build as build_bank

SOURCE = "ChipLoom console bank"


def steps(values: list[float], levels: int) -> list[float]:
    """The values rounded to `levels` equal steps between -1 and 1: what a converter of that size can play."""
    return [round(round((value + 1) / 2 * (levels - 1)) / (levels - 1) * 2 - 1, 4) for value in values]


def stair_triangle() -> list[float]:
    """32 steps: the 16 levels down then up (the triangle channel of a five-channel console chip)."""
    return [round(level / 7.5 - 1, 4) for level in [*range(15, -1, -1), *range(16)]]


TRIANGLE = stair_triangle()
SAW_4BIT = steps([2 * (index + 0.5) / 32 - 1 for index in range(32)], 16)
SOFT_4BIT = steps(_harmonics([1, 0.3, 0.1]), 16)
ORGAN_4BIT = steps(_harmonics([1, 0, 0.45, 0, 0.25]), 16)
BUZZ_4BIT = steps(_harmonics([1, 0.6, 0.5, 0.4, 0.3, 0.25]), 16)
BELL_5BIT = steps(_harmonics([1, 0.1, 0.5, 0.05, 0.3]), 32)
STRING_5BIT = steps(_harmonics([1, 0.5, 0.33, 0.25, 0.2, 0.17]), 32)
PIPE_5BIT = steps(_harmonics([1, 0, 0.3, 0, 0.12]), 32)


def _draw(points: list[float], frequency: float, peak: float = 0.84) -> dict:
    return {"type": "draw", "points": points, "frequency": frequency, "peak": peak, "hold": True}


def _pulse(duty: float, frequency: float, peak: float = 0.8) -> dict:
    return {"type": "wave", "shape": "pulse", "duty": duty, "frequency": frequency, "peak": peak}


def _noise(kind: str, length: int, peak: float = 0.75) -> dict:
    return {"type": "wave", "shape": "noise", "register": kind, "length": length, "peak": peak}


# (name, role, volume, recipe, tags); one-shot drums come from the starter recipes, with shorter, harder hits.
SOUNDS = [
    ("Con Kick", "kick", 56, {"type": "kick", "duration": 0.1, "peak": 0.93, "seed": 8001, "drive": 0.7}, ["drum"]),
    ("Con Snare", "snare", 48, {"type": "snare", "duration": 0.1, "peak": 0.86, "seed": 8002, "drive": 0.6}, ["drum"]),
    ("Con Hat", "hat", 22, {"type": "hat", "duration": 0.02, "peak": 0.72, "seed": 8003, "drive": 0.3}, ["drum"]),
    ("Con Bass 12", "bass", 34, _pulse(0.125, C3), ["pulse"]),
    ("Con Bass 25", "bass", 36, _pulse(0.25, C3), ["pulse"]),
    ("Con Bass 50", "bass", 36, _pulse(0.5, C3), ["pulse"]),
    ("Con Bass Stair", "bass", 46, _draw(TRIANGLE, C3, 0.9), ["triangle", "stairs"]),
    ("Hand Bass Buzz", "bass", 38, _draw(BUZZ_4BIT, C3), ["wave", "4-bit"]),
    ("Hand Bass Saw", "bass", 36, _draw(SAW_4BIT, C3), ["wave", "4-bit"]),
    ("Table Bass String", "bass", 38, _draw(STRING_5BIT, C3), ["wave", "5-bit"]),
    ("Con Lead 12", "lead", 39, _pulse(0.125, C4), ["pulse"]),
    ("Con Lead 25", "lead", 39, _pulse(0.25, C4), ["pulse"]),
    ("Con Lead 50", "lead", 39, _pulse(0.5, C4), ["pulse"]),
    ("Con Lead 75", "lead", 39, _pulse(0.75, C4), ["pulse"]),
    ("Con Lead Stair", "lead", 46, _draw(TRIANGLE, C4, 0.9), ["triangle", "stairs"]),
    ("Hand Lead Saw", "lead", 37, _draw(SAW_4BIT, C4), ["wave", "4-bit"]),
    ("Hand Lead Soft", "lead", 42, _draw(SOFT_4BIT, C4), ["wave", "4-bit", "soft"]),
    ("Hand Lead Organ", "lead", 40, _draw(ORGAN_4BIT, C4), ["wave", "4-bit", "organ"]),
    ("Hand Lead Buzz", "lead", 38, _draw(BUZZ_4BIT, C4), ["wave", "4-bit", "buzz"]),
    ("Table Lead String", "lead", 39, _draw(STRING_5BIT, C4), ["wave", "5-bit", "strings"]),
    ("Table Lead Pipe", "lead", 42, _draw(PIPE_5BIT, C4), ["wave", "5-bit", "soft"]),
    ("Con Arp 12", "chord", 28, _pulse(0.125, C4, 0.8), ["pulse", "arpeggio"]),
    ("Con Arp 25", "chord", 28, _pulse(0.25, C4, 0.8), ["pulse", "arpeggio"]),
    ("Con Arp 50", "chord", 28, _pulse(0.5, C4, 0.8), ["pulse", "arpeggio"]),
    ("Hand Pad Soft", "pad", 28, _draw(SOFT_4BIT, C4, 0.82), ["pad", "4-bit"]),
    ("Table Pad Pipe", "pad", 28, _draw(PIPE_5BIT, C4, 0.82), ["pad", "5-bit"]),
    ("Table Lead Bell", "lead", 38, _draw(BELL_5BIT, C4, 0.84), ["wave", "5-bit", "bell"]),
    ("Noise Register Long", "texture", 20, _noise("long", 4096), ["noise", "noise-channel"]),
    ("Noise Register Short", "texture", 18, _noise("short", 186), ["noise", "noise-channel", "metallic"]),
]

PALETTES = [
    ("Console 4ch", 4, ["Con Kick", "Con Snare", "Con Hat", "Con Bass 50", "Con Arp 25", "Con Lead 12"]),
    ("Console 5ch", 5, ["Con Kick", "Con Snare", "Noise Register Long", "Con Bass Stair", "Con Arp 12", "Con Lead 25"]),
    ("Handheld 4ch", 4, ["Con Kick", "Con Snare", "Con Hat", "Hand Bass Buzz", "Hand Lead Soft", "Hand Lead Saw"]),
    ("Wave Table 6ch", 6, ["Con Kick", "Con Snare", "Con Hat", "Table Bass String", "Table Lead Pipe", "Table Lead Bell",
                           "Table Pad Pipe"]),
]


def build(path: Path) -> dict:
    """Write the console bank into `path` (a new or empty folder)."""
    result = build_bank(path, SOUNDS, PALETTES, SOURCE, "console")
    result["note"] = ("Sounds generated by ChipLoom recipes in the manner of 8-bit console chips (no recording, no "
                      "emulation), tuned so written C sounds C (basses an octave lower).")
    return result
