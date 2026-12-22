"""Training text for a local phrase model, built from modules the owner supplies.

`build(sources, output)` reads MOD and XM files (files, folders and ZIP archives, as `norms` does), turns each
song into phrase text (`phrases`) and writes one example per window of rows:

- every example is a `prompt` (format, the window played before, the rows to write) and a `completion` (the
  channels of the window, then `end`). A window is written `variants` times with its channels in a different
  order, so the model learns each channel both alone and knowing the others;
- a window that repeats a pair (window before, window) already written is dropped, in the same song or in
  another one. A repeat after a different window is kept: that a pattern comes back is part of the music;
- songs that share a fifth of their windows (rhythm and intervals, whatever the samples and the key) are
  copies or remixes of one another and form one cluster. Whole clusters are held out for `validation.jsonl`
  and `test.jsonl`, so the test never holds a song the training has seen in another file.

The folder receives `train.jsonl`, `validation.jsonl`, `test.jsonl`, `summary.json` (counts and sizes only: no
file name, no note) and `manifest.json` (file names, hashes, cluster and split of every song). Everything but
the summary holds or names the songs: the folder is for the owner's machine, like the weights trained from
it. The module needs the standard library only; training itself lives outside the ChipLoom core.
"""
from __future__ import annotations

from collections import Counter
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import random
import statistics
import time

from . import formats, phrases
from .model import ValidationError
from .norms import _payloads, _percentiles

SCHEMA = "chiploom.dataset.v1"
SPLITS = ("train", "validation", "test")
FILES = tuple(f"{split}.jsonl" for split in SPLITS) + ("summary.json", "manifest.json", "examples.tmp")
CLUSTER_SHARE = 0.2          # two songs sharing this part of the smaller one's windows are one song
CLUSTER_ROWS = 32            # copies are looked for in windows of this length, whatever length is written
COMMONPLACE = 20             # a window found in more songs than this says nothing about who copied whom
# Characters per token of a byte-pair tokenizer on this text (rows, note names, hexadecimal effects). A range to
# plan with until the tokenizer of the base model measures it.
CHARACTERS_PER_TOKEN = (1.7, 2.5)


def _hash(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()[:16]


def _clusters(skeletons: list[set[bytes]]) -> list[int]:
    """The cluster of each song (the lowest song index in it), from the windows songs have in common."""
    found: dict[bytes, list[int]] = {}
    for index, hashes in enumerate(skeletons):
        for value in hashes:
            found.setdefault(value, []).append(index)
    shared: Counter = Counter()
    for songs in found.values():
        if 2 <= len(songs) <= COMMONPLACE:
            shared.update(combinations(songs, 2))
    parent = list(range(len(skeletons)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    # Files that hold all the same windows are one song, even when so many of them exist that each window is commonplace.
    same: dict[frozenset, int] = {}
    for index, hashes in enumerate(skeletons):
        if len(hashes) >= 3:
            parent[index] = same.setdefault(frozenset(hashes), index)

    for (first, second), count in shared.items():
        if count >= CLUSTER_SHARE * min(len(skeletons[first]), len(skeletons[second])):
            low, high = sorted((root(first), root(second)))
            parent[high] = low
    return [root(index) for index in range(len(skeletons))]


def _split_of_clusters(keys: dict[int, str], test_percent: float, validation_percent: float, seed: int) -> dict[int, str]:
    """Each cluster's split. Clusters are ranked by a hash of their content and the seed; the first ones are
    the test, the next ones the validation (at least one each when the share is not zero and there are
    three clusters or more), so the choice depends on the songs and not on their order or their names."""
    ranked = sorted(keys, key=lambda cluster: hashlib.sha256(f"{seed}:{keys[cluster]}".encode()).hexdigest())
    result = {cluster: "train" for cluster in ranked}
    if len(ranked) < 3:
        return result
    taken = 0
    for split, percent in (("test", test_percent), ("validation", validation_percent)):
        count = max(1, round(len(ranked) * percent / 100)) if percent else 0
        count = min(count, len(ranked) - taken - 1)   # the training keeps at least one cluster
        for cluster in ranked[taken:taken + count]:
            result[cluster] = split
        taken += count
    return result


def _prepare(output: Path, overwrite: bool) -> None:
    if output.exists() and not output.is_dir():
        raise ValidationError(f"{output}: the dataset output must be a folder.", "DATASET_OUTPUT")
    if output.is_dir() and any(output.iterdir()):
        manifest = output / "manifest.json"
        # A build stopped half way leaves only files of ours, without the manifest, which is written last.
        ours = not manifest.exists() and {item.name for item in output.iterdir()} <= set(FILES)
        if manifest.is_file():
            try:
                ours = json.loads(manifest.read_text(encoding="utf-8")).get("schema") == SCHEMA
            except (OSError, ValueError):
                ours = False
        if not ours:
            raise ValidationError(f"{output}: the folder is not empty and holds no ChipLoom dataset; choose a new "
                                  "folder.", "DATASET_OUTPUT")
        if not overwrite:
            raise ValidationError(f"{output}: a dataset or an interrupted build is already there; pass --overwrite "
                                  "to rebuild it.",
                                  "DATASET_OUTPUT")
        for name in FILES:
            (output / name).unlink(missing_ok=True)
    output.mkdir(parents=True, exist_ok=True)


def build(sources: list[Path], output: Path, rows: int = 32, variants: int = 2, min_rows: int = 8,
          min_notes: int = 4, test_percent: float = 5.0, validation_percent: float = 5.0, seed: int = 0,
          overwrite: bool = False) -> dict:
    """Write the dataset folder and return its summary (aggregate counts and sizes, safe to show)."""
    for name, value, low, high in (("rows", rows, 4, 256), ("variants", variants, 1, 16),
                                   ("min_rows", min_rows, 1, 256), ("min_notes", min_notes, 0, 4096)):
        if type(value) is not int or not low <= value <= high:
            raise ValidationError(f"{name}: expected an integer in [{low}, {high}].", "DATASET_OPTION")
    if not 0 <= test_percent <= 50 or not 0 <= validation_percent <= 50:
        raise ValidationError("test and validation shares: expected 0 to 50 percent each.", "DATASET_OPTION")
    for source in sources:
        if not source.exists():
            raise ValidationError(f"{source}: no such file or folder.", "DATASET_INPUT")
    _prepare(output, overwrite)

    started = time.perf_counter()
    songs: list[dict] = []
    skeletons: list[set[bytes]] = []
    seen_files: set[str] = set()
    seen_pairs: set[bytes] = set()
    skipped: dict[str, int] = {}
    window_counts: Counter = Counter()
    notes: Counter = Counter()
    now_hashes: list[tuple[int, bytes]] = []   # (song, hash of the window alone) of every kept window
    seconds: list[float] = []
    temporary = output / "examples.tmp"
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        for source in sources:
            for name, payload in _payloads(source):
                if payload is None:
                    skipped["too_large"] = skipped.get("too_large", 0) + 1
                    continue
                digest = hashlib.sha256(payload).hexdigest()
                if digest in seen_files:
                    skipped["duplicate_file"] = skipped.get("duplicate_file", 0) + 1
                    continue
                seen_files.add(digest)
                clock = time.perf_counter()
                try:
                    source_song = phrases.song(formats.decode(payload))
                except (ValidationError, ValueError) as exc:
                    code = getattr(exc, "code", None) or "unreadable"
                    skipped[code] = skipped.get(code, 0) + 1
                    continue
                index = len(songs)
                entry = {"id": f"S{index + 1:05d}", "file": name, "sha256": digest, "format": source_song.format,
                         "channels": source_song.channels, "windows": 0, "examples": 0, "characters": 0}
                notes.update({key: source_song.measures[key] for key in
                              ("note_starts", "tuned", "anchored", "assumed", "between_notes", "folded",
                               "effects_dropped")})
                parts = phrases.windows(source_song, rows)
                looked_at = parts if rows == CLUSTER_ROWS else phrases.windows(source_song, CLUSTER_ROWS)
                shapes = {_hash(shape) for window in looked_at
                          if (shape := phrases.skeleton(window)) is not None}
                for position, window in enumerate(parts):
                    window_counts["total"] += 1
                    if window.rows < min_rows:
                        window_counts["too_short"] += 1
                        continue
                    if window.note_starts < min_notes:
                        window_counts["too_few_notes"] += 1
                        continue
                    before = parts[position - 1] if position else None
                    prompt, completion = phrases.example_text(source_song, before, window)
                    pair = _hash(prompt + completion)
                    if pair in seen_pairs:
                        window_counts["repeated"] += 1
                        continue
                    seen_pairs.add(pair)
                    window_counts["kept"] += 1
                    entry["windows"] += 1
                    now_hashes.append((index, _hash(phrases.example_text(source_song, None, window)[1])))
                    # Distinct channel orders, drawn from the seed and the content of the window; a song of
                    # two or three channels has fewer orders than a large `variants` asks for.
                    generator = random.Random(f"{seed}:{pair.hex()}")
                    orders: list[list[int]] = []
                    while len(orders) < min(variants, math.factorial(min(source_song.channels, 6))):
                        order = list(range(source_song.channels))
                        generator.shuffle(order)
                        if order not in orders:
                            orders.append(order)
                    for variant, order in enumerate(orders):
                        prompt, completion = phrases.example_text(source_song, before, window, order)
                        record = {"id": f"{entry['id']}-{position:04d}-{variant}", "song": entry["id"],
                                  "format": source_song.format, "channels": source_song.channels,
                                  "rows": window.rows, "prompt": prompt, "completion": completion}
                        stream.write(f"{index}\t{json.dumps(record, ensure_ascii=False)}\n")
                        entry["examples"] += 1
                        entry["characters"] += len(prompt) + len(completion)
                songs.append(entry)
                skeletons.append(shapes)
                seconds.append(time.perf_counter() - clock)
    if not songs:
        temporary.unlink(missing_ok=True)
        raise ValidationError("No MOD or XM module could be read in the given sources.", "DATASET_INPUT")

    clusters = _clusters(skeletons)
    keys: dict[int, str] = {}
    for index, cluster in enumerate(clusters):
        keys[cluster] = min(keys.get(cluster, songs[index]["sha256"]), songs[index]["sha256"])
    split_of = _split_of_clusters(keys, test_percent, validation_percent, seed)
    for index, entry in enumerate(songs):
        entry["cluster"] = songs[clusters[index]]["id"]
        entry["split"] = split_of[clusters[index]]

    sizes: dict[str, list[int]] = {split: [] for split in SPLITS}
    streams = {split: (output / f"{split}.jsonl").open("w", encoding="utf-8", newline="\n") for split in SPLITS}
    try:
        with temporary.open(encoding="utf-8") as stream:
            for line in stream:
                index, _, text = line.partition("\t")
                split = songs[int(index)]["split"]
                record = json.loads(text)
                sizes[split].append(len(record["prompt"]) + len(record["completion"]))
                streams[split].write(text)
    finally:
        for stream in streams.values():
            stream.close()
    temporary.unlink()

    train_windows = {value for index, value in now_hashes if songs[index]["split"] == "train"}
    held = [value for index, value in now_hashes if songs[index]["split"] != "train"]
    every = [size for split in SPLITS for size in sizes[split]]
    characters = sum(every)
    total_notes = notes["note_starts"] or 1
    low, high = CHARACTERS_PER_TOKEN
    options = {"rows": rows, "variants": variants, "min_rows": min_rows, "min_notes": min_notes,
               "test_percent": test_percent, "validation_percent": validation_percent, "seed": seed}
    summary = {
        "schema": SCHEMA, "options": options,
        "modules": {"read": len(songs), "skipped": dict(sorted(skipped.items())),
                    "formats": dict(Counter(entry["format"] for entry in songs)),
                    "seconds_per_module": {"median": round(statistics.median(seconds), 3),
                                           "total": round(time.perf_counter() - started, 1)}},
        "songs": {"clusters": len(set(clusters)),
                  "splits": {split: sum(entry["split"] == split for entry in songs) for split in SPLITS}},
        "windows": {"total": window_counts["total"], "kept": window_counts["kept"],
                    "too_short": window_counts["too_short"], "too_few_notes": window_counts["too_few_notes"],
                    "repeated": window_counts["repeated"],
                    "per_song": _percentiles([entry["windows"] for entry in songs])},
        "examples": {"total": len(every), **{split: len(sizes[split]) for split in SPLITS},
                     "per_song": _percentiles([entry["examples"] for entry in songs]),
                     "characters": _percentiles(every), "characters_largest": max(every, default=0),
                     "characters_total": characters,
                     "estimated_tokens": {"low": round(characters / high), "high": round(characters / low),
                                          "per_example_median": [round(statistics.median(every) / high),
                                                                 round(statistics.median(every) / low)] if every else None,
                                          "basis": f"{low} to {high} characters per token, a planning range until "
                                                   "the tokenizer of the base model measures it"}},
        "notes": {"note_starts": notes["note_starts"],
                  "tuned_share": round(notes["tuned"] / total_notes, 4),
                  "anchored_share": round(notes["anchored"] / total_notes, 4),
                  "assumed_share": round(notes["assumed"] / total_notes, 4),
                  "between_notes_share": round(notes["between_notes"] / total_notes, 4),
                  "folded": notes["folded"], "effects_dropped": notes["effects_dropped"]},
        "held_out": {"windows": len(held), "also_in_training": sum(value in train_windows for value in held)},
        "privacy": "Counts and sizes only. The other files of the folder hold the notes of the songs "
                   "(*.jsonl) or their file names (manifest.json): keep them on the machine that built them.",
    }
    for name, value in (("summary.json", summary),
                        ("manifest.json", {"schema": SCHEMA, "options": options, "songs": songs,
                                           "note": "Local file: names and hashes of the source modules."})):
        (output / name).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {**summary, "output": str(output.resolve())}
