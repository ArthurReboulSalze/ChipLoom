"""The free bank: a bank built from two CC0 sample packs (`packs`), ready to play in a MOD or an XM.

`build(path, folder)` reads the archives in memory and writes an ordinary sample bank:

- WAVES: single cycles of Adventure Kid Waveforms (600 frames at 44.1 kHz) turned into tuned 8-bit loops. The cycle is
  rebuilt from its harmonics, only those the loop can hold, so nothing folds back, at C4 or C3 (basses): written C
  sounds C, like the starter bank. The folders sampled from video games are left out; the others were picked by
  measurement (`WAVES` is the result), not by ear.
- DRUMS: FreePats Synthesizer Percussion, each hit twice: 8-bit at the MOD C-2 rate (so nothing above about 4 kHz)
  and the original 48 kHz in 16 bits for XM (C-4 plays it at its own rate).

Every entry names its archive and file in `source`, `CREDITS.txt` in the bank holds the authors, licences, addresses
and digests, and nothing of the packs is part of ChipLoom.
"""
from __future__ import annotations

import io
import math
from pathlib import Path
import wave

from . import flac, packs, project, synth
from .model import SAMPLE_RATE, Sample, ValidationError
from .sample_intake import recorded_sample
from .sample_library import SampleLibrary
from .starter_bank import C3, C4, _write_palettes

ORIGIN = "free-pack"
TAG = "free"
SOURCE = "ChipLoom free bank"
CYCLE_FRAMES = 600
# RMS x volume per role: two thirds of the starter bank's. The drums of the pack have sharp attacks, so at full volume
# they sound about half as loud as the starter bank's; the waves come down with them to keep the same balance.
LEVELS = {"bass": 0.18, "lead": 0.19, "chord": 0.13, "pad": 0.15}


def read_cycle(data: bytes) -> list[float]:
    """The 600 frames of an AKWF file, mixed to mono."""
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            channels, width, frames = handle.getnchannels(), handle.getsampwidth(), handle.getnframes()
            raw = handle.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise ValidationError(f"Not a waveform of the pack: {exc}.", "PACK_CONTENT") from exc
    if width != 2 or frames != CYCLE_FRAMES:
        raise ValidationError("A waveform of the pack has 600 frames of 16 bits.", "PACK_CONTENT")
    values = [int.from_bytes(raw[index:index + 2], "little", signed=True) / 32768 for index in range(0, len(raw), 2)]
    return [sum(values[index:index + channels]) / channels for index in range(0, len(values), channels)]


def harmonics(cycle: list[float], count: int) -> list[tuple[float, float]]:
    """(cosine, sine) amplitudes of harmonics 1 to `count` of one cycle."""
    size = len(cycle)
    cosine = [math.cos(math.tau * index / size) for index in range(size)]
    sine = [math.sin(math.tau * index / size) for index in range(size)]
    return [(2 / size * sum(value * cosine[order * index % size] for index, value in enumerate(cycle)),
             2 / size * sum(value * sine[order * index % size] for index, value in enumerate(cycle)))
            for order in range(1, count + 1)]


def loop_sample(name: str, cycle: list[float], role: str, peak: float = 0.84) -> Sample:
    """One cycle as a tuned 8-bit loop starting at zero, its volume set so its role sits at the usual level."""
    cycles, frames = synth.wave_geometry(C3 if role == "bass" else C4, None)
    parts = harmonics(cycle, (frames // cycles - 1) // 2)
    values = []
    for index in range(frames):
        angle = math.tau * (index * cycles % frames) / frames
        values.append(sum(a * math.cos(angle * order) + b * math.sin(angle * order)
                          for order, (a, b) in enumerate(parts, 1)))
    pcm = synth.quantize(synth.start_at_zero(values), peak, True)
    rms = math.sqrt(sum(value * value for value in pcm) / len(pcm)) / 128
    return Sample(name, pcm, max(8, min(64, round(64 * LEVELS[role] / rms))), 0, 0, len(pcm))


def resample(values: list[float], rate: float, target: float, zeros: int = 16, phases: int = 64) -> list[float]:
    """Windowed-sinc resampling down to `target` frames per second: what the new rate cannot hold is filtered out."""
    ratio = rate / target
    reach = math.ceil(zeros * ratio)
    kernels = []
    for phase in range(phases):
        kernel = []
        for offset in range(-reach, reach + 1):
            position = (offset - phase / phases) / ratio * 0.95
            window = 0.5 + 0.5 * math.cos(math.pi * max(-1.0, min(1.0, (offset - phase / phases) / reach)))
            kernel.append(window * (math.sin(math.pi * position) / (math.pi * position) if position else 1.0))
        total = sum(kernel)
        kernels.append([value / total for value in kernel])
    padded = [0.0] * reach + values + [0.0] * (reach + 1)
    result = []
    for index in range(int(len(values) / ratio)):
        where = index * ratio
        start = int(where)
        phase = round((where - start) * phases)
        if phase == phases:
            start, phase = start + 1, 0
        result.append(sum(map(float.__mul__, kernels[phase], padded[start:start + 2 * reach + 1])))
    return result


def drum_samples(name: str, data: bytes, volume: int, peak: float = 0.93) -> tuple[Sample, Sample]:
    """(the 8-bit MOD sample whose C-2 plays the hit at its own speed, the 16-bit XM sample at the original rate)."""
    channels, rate, depth = flac.decode(data)
    values = [sum(frame) / len(frame) / (1 << depth - 1) for frame in zip(*channels)]
    low = resample(values, rate, SAMPLE_RATE)
    low = low[:len(low) // 2 * 2]
    top = max(map(abs, low)) or 1.0
    for index in range(min(16, len(low))):
        low[-index - 1] *= index / 16
    # Two zero bytes first: the harmless ProTracker no-loop word. The attack itself is not faded.
    mod = Sample(name, (0, 0, *(round(value / top * peak * 127) for value in low)), volume)
    top = max(map(abs, values)) or 1.0
    full = [round(value / top * peak * 32767) for value in values]
    return mod, recorded_sample(name, full, rate, volume=volume)


# (name, role, file of AKWF.zip, tags). Picked by measurement in each folder: the cycle closest to the folder's average
# spectrum first, then the ones furthest from those already kept, if the loop holds nearly all their energy, the
# fundamental is there and the measured pitch is C. The numbers after a name go from dark to bright after the first.
WAVES = [
    ("Bass Guitar 1", "bass", "AKWF_ebass/AKWF_ebass_0069.wav", ["guitar"]),
    ("Bass Guitar 2", "bass", "AKWF_ebass/AKWF_ebass_0026.wav", ["guitar"]),
    ("Bass Guitar 3", "bass", "AKWF_ebass/AKWF_ebass_0048.wav", ["guitar"]),
    ("Bass Guitar 4", "bass", "AKWF_ebass/AKWF_ebass_0033.wav", ["guitar"]),
    ("Bass Guitar 5", "bass", "AKWF_ebass/AKWF_ebass_0043.wav", ["guitar"]),
    ("Bass Upright 1", "bass", "AKWF_dbass/AKWF_dbass_0027.wav", ["upright"]),
    ("Bass Upright 2", "bass", "AKWF_dbass/AKWF_dbass_0031.wav", ["upright"]),
    ("Bass Upright 3", "bass", "AKWF_dbass/AKWF_dbass_0057.wav", ["upright"]),
    ("Bass Upright 4", "bass", "AKWF_dbass/AKWF_dbass_0037.wav", ["upright"]),
    ("Bass Saw 1", "bass", "AKWF_bw_saw/AKWF_saw_0017.wav", ["saw"]),
    ("Bass Saw 2", "bass", "AKWF_bw_saw/AKWF_saw_0006.wav", ["saw"]),
    ("Bass Square 1", "bass", "AKWF_bw_squ/AKWF_squ_0097.wav", ["square"]),
    ("Bass Square 2", "bass", "AKWF_bw_squ/AKWF_squ_0046.wav", ["square"]),
    ("Bass FM 1", "bass", "AKWF_fmsynth/AKWF_fmsynth_0023.wav", ["fm"]),
    ("Bass FM 2", "bass", "AKWF_fmsynth/AKWF_fmsynth_0057.wav", ["fm"]),
    ("Bass FM 3", "bass", "AKWF_fmsynth/AKWF_fmsynth_0033.wav", ["fm"]),
    ("Bass Dirt 1", "bass", "AKWF_distorted/AKWF_distorted_0011.wav", ["distorted"]),
    ("Bass Dirt 2", "bass", "AKWF_distorted/AKWF_distorted_0045.wav", ["distorted"]),
    ("Bass Chip 1", "bass", "AKWF_oscchip/AKWF_oscchip_0128.wav", ["chip"]),
    ("Bass Chip 2", "bass", "AKWF_oscchip/AKWF_oscchip_0095.wav", ["chip"]),
    ("Bass Chip 3", "bass", "AKWF_oscchip/AKWF_oscchip_0024.wav", ["chip"]),
    ("Lead Chip 1", "lead", "AKWF_oscchip/AKWF_oscchip_0050.wav", ["chip"]),
    ("Lead Chip 2", "lead", "AKWF_oscchip/AKWF_oscchip_0020.wav", ["chip"]),
    ("Lead Chip 3", "lead", "AKWF_oscchip/AKWF_oscchip_0018.wav", ["chip"]),
    ("Lead Chip 4", "lead", "AKWF_oscchip/AKWF_oscchip_0099.wav", ["chip"]),
    ("Lead Chip 5", "lead", "AKWF_oscchip/AKWF_oscchip_0156.wav", ["chip"]),
    ("Lead Chip 6", "lead", "AKWF_oscchip/AKWF_oscchip_0003.wav", ["chip"]),
    ("Lead Chip 7", "lead", "AKWF_oscchip/AKWF_oscchip_0017.wav", ["chip"]),
    ("Lead Chip 8", "lead", "AKWF_oscchip/AKWF_oscchip_0062.wav", ["chip"]),
    ("Lead Chip 9", "lead", "AKWF_oscchip/AKWF_oscchip_0144.wav", ["chip"]),
    ("Lead Chip 10", "lead", "AKWF_oscchip/AKWF_oscchip_0112.wav", ["chip"]),
    ("Lead Bits 1", "lead", "AKWF_bitreduced/AKWF_bitreduced_0019.wav", ["bit-reduced"]),
    ("Lead Bits 2", "lead", "AKWF_bitreduced/AKWF_bitreduced_0010.wav", ["bit-reduced"]),
    ("Lead Bits 3", "lead", "AKWF_bitreduced/AKWF_bitreduced_0011.wav", ["bit-reduced"]),
    ("Lead Bits 4", "lead", "AKWF_bitreduced/AKWF_bitreduced_0025.wav", ["bit-reduced"]),
    ("Lead Drawn 1", "lead", "AKWF_hdrawn/AKWF_hdrawn_0040.wav", ["hand-drawn"]),
    ("Lead Drawn 2", "lead", "AKWF_hdrawn/AKWF_hdrawn_0033.wav", ["hand-drawn"]),
    ("Lead Drawn 3", "lead", "AKWF_hdrawn/AKWF_hdrawn_0038.wav", ["hand-drawn"]),
    ("Lead Drawn 4", "lead", "AKWF_hdrawn/AKWF_hdrawn_0017.wav", ["hand-drawn"]),
    ("Lead Saw 1", "lead", "AKWF_bw_saw/AKWF_saw_0008.wav", ["saw"]),
    ("Lead Saw 2", "lead", "AKWF_bw_saw/AKWF_saw_0013.wav", ["saw"]),
    ("Lead Square 1", "lead", "AKWF_bw_squ/AKWF_squ_0082.wav", ["square"]),
    ("Lead Square 2", "lead", "AKWF_bw_squ/AKWF_squ_0057.wav", ["square"]),
    ("Lead Triangle", "lead", "AKWF_bw_tri/AKWF_tri_0009.wav", ["triangle"]),
    ("Lead FM 1", "lead", "AKWF_fmsynth/AKWF_fmsynth_0067.wav", ["fm"]),
    ("Lead FM 2", "lead", "AKWF_fmsynth/AKWF_fmsynth_0050.wav", ["fm"]),
    ("Lead FM 3", "lead", "AKWF_fmsynth/AKWF_fmsynth_0025.wav", ["fm"]),
    ("Lead Dirt 1", "lead", "AKWF_distorted/AKWF_distorted_0020.wav", ["distorted"]),
    ("Lead Dirt 2", "lead", "AKWF_distorted/AKWF_distorted_0010.wav", ["distorted"]),
    ("Lead Dirt 3", "lead", "AKWF_distorted/AKWF_distorted_0006.wav", ["distorted"]),
    ("Lead Guitar 1", "lead", "AKWF_eguitar/AKWF_eguitar_0010.wav", ["guitar"]),
    ("Lead Guitar 2", "lead", "AKWF_eguitar/AKWF_eguitar_0016.wav", ["guitar"]),
    ("Lead Clarinet 1", "lead", "AKWF_clarinett/AKWF_clarinett_0013.wav", ["clarinet"]),
    ("Lead Clarinet 2", "lead", "AKWF_clarinett/AKWF_clarinett_0020.wav", ["clarinet"]),
    ("Lead Oboe 1", "lead", "AKWF_oboe/AKWF_oboe_0001.wav", ["oboe"]),
    ("Lead Oboe 2", "lead", "AKWF_oboe/AKWF_oboe_0011.wav", ["oboe"]),
    ("Lead Flute", "lead", "AKWF_flute/AKWF_flute_0006.wav", ["flute", "soft"]),
    ("Lead Violin 1", "lead", "AKWF_violin/AKWF_violin_0009.wav", ["violin"]),
    ("Lead Violin 2", "lead", "AKWF_violin/AKWF_violin_0007.wav", ["violin"]),
    ("Lead Sax 1", "lead", "AKWF_altosax/AKWF_altosax_0021.wav", ["sax"]),
    ("Lead Sax 2", "lead", "AKWF_altosax/AKWF_altosax_0006.wav", ["sax"]),
    ("Lead Theremin 1", "lead", "AKWF_theremin/AKWF_theremin_0002.wav", ["theremin", "soft"]),
    ("Lead Theremin 2", "lead", "AKWF_theremin/AKWF_tannerin_0001.wav", ["theremin", "soft"]),
    ("Chord Organ 1", "chord", "AKWF_eorgan/AKWF_eorgan_0110.wav", ["organ"]),
    ("Chord Organ 2", "chord", "AKWF_eorgan/AKWF_eorgan_0149.wav", ["organ"]),
    ("Chord Organ 3", "chord", "AKWF_eorgan/AKWF_eorgan_0071.wav", ["organ"]),
    ("Chord Organ 4", "chord", "AKWF_eorgan/AKWF_eorgan_0137.wav", ["organ"]),
    ("Chord Organ 5", "chord", "AKWF_eorgan/AKWF_eorgan_0123.wav", ["organ"]),
    ("Chord Organ 6", "chord", "AKWF_eorgan/AKWF_eorgan_0060.wav", ["organ"]),
    ("Chord EPiano 1", "chord", "AKWF_epiano/AKWF_epiano_0052.wav", ["electric-piano"]),
    ("Chord EPiano 2", "chord", "AKWF_epiano/AKWF_epiano_0007.wav", ["electric-piano"]),
    ("Chord EPiano 3", "chord", "AKWF_epiano/AKWF_epiano_0017.wav", ["electric-piano"]),
    ("Chord EPiano 4", "chord", "AKWF_epiano/AKWF_epiano_0005.wav", ["electric-piano"]),
    ("Chord Clavinet 1", "chord", "AKWF_clavinet/AKWF_clavinet_0013.wav", ["clavinet"]),
    ("Chord Clavinet 2", "chord", "AKWF_clavinet/AKWF_clavinet_0019.wav", ["clavinet"]),
    ("Chord Guitar 1", "chord", "AKWF_aguitar/AKWF_aguitar_0018.wav", ["guitar"]),
    ("Chord Guitar 2", "chord", "AKWF_aguitar/AKWF_aguitar_0031.wav", ["guitar"]),
    ("Pad Voice 1", "pad", "AKWF_hvoice/AKWF_hvoice_0053.wav", ["voice"]),
    ("Pad Voice 2", "pad", "AKWF_hvoice/AKWF_hvoice_0083.wav", ["voice"]),
    ("Pad Voice 3", "pad", "AKWF_hvoice/AKWF_hvoice_0081.wav", ["voice"]),
    ("Pad Voice 4", "pad", "AKWF_hvoice/AKWF_hvoice_0066.wav", ["voice"]),
    ("Pad Cello 1", "pad", "AKWF_cello/AKWF_cello_0018.wav", ["cello"]),
    ("Pad Cello 2", "pad", "AKWF_cello/AKWF_cello_0005.wav", ["cello"]),
    ("Pad Harmonics 1", "pad", "AKWF_sinharm/AKWF_sinharm_0014.wav", ["soft"]),
    ("Pad Harmonics 2", "pad", "AKWF_sinharm/AKWF_sinharm_0003.wav", ["soft"]),
    ("Pad Symmetric 1", "pad", "AKWF_symetric/AKWF_symetric_0016.wav", ["hollow"]),
    ("Pad Symmetric 2", "pad", "AKWF_symetric/AKWF_symetric_0003.wav", ["hollow"]),
    ("Pad String Box", "pad", "AKWF_stringbox/AKWF_cheeze_0004.wav", ["strings"]),
]

# (name, role, file of the percussion archive, volume, tags); volumes balanced on the loudest 50 ms of each hit, with the
# proportions between roles of the starter bank.
DRUMS = [
    ("Syn Kick 1", "kick", "samples/Kick04.flac", 64, []),
    ("Syn Kick 2", "kick", "samples/Kick06.flac", 64, []),
    ("Syn Snare 1", "snare", "samples/Snare09.flac", 64, []),
    ("Syn Snare 2", "snare", "samples/Snare14.flac", 64, []),
    ("Syn Clap", "clap", "samples/Clap01.flac", 64, []),
    ("Syn Hat Closed 1", "hat", "samples/ClosedHiHat01-01.flac", 18, ["closed"]),
    ("Syn Hat Closed 2", "hat", "samples/ClosedHiHat02-01.flac", 18, ["closed"]),
    ("Syn Hat Open", "hat", "samples/OpenHiHat02-01.flac", 16, ["open"]),
    ("Syn Cymbal 1", "cymbal", "samples/Cymbal01-01.flac", 20, ["long"]),
    ("Syn Cymbal 2", "cymbal", "samples/Cymbal01-02.flac", 20, ["long"]),
    ("Syn Cymbal 3", "cymbal", "samples/Cymbal01-03.flac", 20, ["long"]),
    ("Syn Cymbal 4", "cymbal", "samples/Cymbal02.flac", 16, ["long"]),
    ("Syn Tom Low 1", "tom", "samples/LowTom02-01.flac", 60, ["low"]),
    ("Syn Tom Low 2", "tom", "samples/LowTom02-02.flac", 60, ["low"]),
    ("Syn Tom Mid 1", "tom", "samples/MidTom02-01.flac", 60, ["mid"]),
    ("Syn Tom Mid 2", "tom", "samples/MidTom02-02.flac", 60, ["mid"]),
    ("Syn Tom High 1", "tom", "samples/HighTom02-01.flac", 60, ["high"]),
    ("Syn Tom High 2", "tom", "samples/HighTom02-02.flac", 60, ["high"]),
    ("Syn Shaker", "perc", "samples/Shaker04.flac", 20, ["shaker"]),
    ("Syn Shaker Long", "perc", "samples/ShakerLong01.flac", 18, ["shaker", "long"]),
    ("Syn Claves", "perc", "samples/Claves01.flac", 30, ["claves"]),
]
FULL = " 48k"   # after the name of a hit kept at its original rate, for XM

# (title, channels, entries, format): the XM one uses the full-rate drums.
PALETTES = [
    ("Free Chip 4ch", 4, ["Syn Kick 1", "Syn Snare 1", "Syn Hat Closed 1", "Bass Chip 1", "Chord Organ 1", "Lead Chip 1"]),
    ("Free Synth 4ch", 4, ["Syn Kick 2", "Syn Snare 2", "Syn Hat Closed 2", "Bass Saw 1", "Chord EPiano 1", "Lead Saw 1"]),
    ("Free FM 6ch", 6, ["Syn Kick 1", "Syn Clap", "Syn Hat Closed 1", "Syn Hat Open", "Bass FM 1", "Chord EPiano 2",
                        "Lead FM 1", "Pad Harmonics 1"]),
    ("Free Band 8ch", 8, ["Syn Kick 2", "Syn Snare 2", "Syn Hat Closed 2", "Syn Cymbal 4", "Bass Guitar 1",
                          "Chord Organ 2", "Lead Guitar 1", "Lead Clarinet 1", "Pad Voice 1"]),
    ("Free XM 8ch", 8, ["Syn Kick 1" + FULL, "Syn Snare 1" + FULL, "Syn Hat Closed 1" + FULL, "Syn Hat Open" + FULL,
                        "Bass Dirt 1", "Chord Organ 1", "Lead Chip 2", "Lead Violin 1", "Pad Cello 1"], "xm"),
]


def credits(used: list[dict]) -> str:
    lines = ["Sounds of this bank: where they come from", ""]
    for pack in used:
        lines += [f"{pack['title']}, by {pack['author']}", f"  licence: {pack['licence']} ({packs.LICENCE_URL})",
                  f"  page: {pack['page']}", f"  archive: {pack['url']}", f"  sha256: {pack['sha256']}", ""]
    lines += ["The waves were cut to tuned 8-bit loops and the drums resampled by ChipLoom. CC0 asks for no credit;",
              "naming the authors is still kind.", ""]
    return "\n".join(lines)


def build(path: Path, folder: Path | None = None, download: bool = False) -> dict:
    """Write the free bank into `path` (a new or empty folder) from the archives in `folder` (default:
    `packs.default_folder()`), which `download` fetches when they are missing."""
    target = SampleLibrary(path)
    if target.path.exists() and any(target.path.iterdir()):
        raise ValidationError("The free bank needs a new or empty folder.", "SAMPLE_LIBRARY")
    found = packs.require(folder, download)
    cycles = packs.members(found["akwf"], [name for _, _, name, _ in WAVES])
    hits = packs.members(found["freepats-synth-percussion"], [name for _, _, name, *_ in DRUMS])
    archives = {pack["id"]: pack["file"] for pack in packs.PACKS}
    target.create()
    ids: dict[str, str] = {}

    def add(sample: Sample, fmt: str, role: str, tags: list[str], pack: str, member: str) -> None:
        source = {"file": archives[pack], "slot": None, "name": Path(member).stem}
        ids[sample.name] = target.add_entry(sample, fmt, sample.name, role, tags=[TAG, *tags], origin=ORIGIN,
                                            source=source)["id"]

    for name, role, member, volume, tags in DRUMS:
        small, full = drum_samples(name, hits[member], volume)
        full.name = name + FULL
        add(small, "mod", role, ["one-shot", *tags], "freepats-synth-percussion", member)
        add(full, "xm", role, ["one-shot", "full-rate", *tags], "freepats-synth-percussion", member)
    for name, role, member, tags in WAVES:
        add(loop_sample(name, read_cycle(cycles[member]), role), "mod", role, ["single-cycle", *tags], "akwf", member)
    _write_palettes(target, ids, [*((name + end, role) for name, role, *_ in DRUMS for end in ("", FULL)),
                                  *((name, role) for name, role, *_ in WAVES)], PALETTES, SOURCE, TAG)
    project.atomic_bytes(target.path / "CREDITS.txt", credits(packs.PACKS).encode("utf-8"))
    return {"ok": True, "library": str(target.path), "entries": len(ids), "palettes": len(PALETTES),
            "credits": str(target.path / "CREDITS.txt"),
            "note": "Sounds from two CC0 packs, tuned so written C sounds C (basses an octave lower); the waves were "
                    "chosen by measurement, not by ear. Full-rate drums are tagged full-rate and meant for XM."}
