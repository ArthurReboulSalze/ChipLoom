"""Saving a training run so that it can stop at any moment and go on another night.

A run folder holds `last/`: the weights being trained, `state.pt` (optimizer, learning rate, random generators, place in
the data) and `run.json` (the options of the run, its progress). `save` writes a complete copy next to it and only then
swaps the two, so a power cut leaves either the old state or the new one. `find` returns the usable one. The options
that decide what is trained are fixed when the run starts: `settle` gives them back on `--resume` and refuses others.
PyTorch is imported by the callers only: this module handles files.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

NAME = "last"
STOP = "STOP"            # an empty file of this name in the run folder ends the run cleanly after the current step
FIXED = ("steps", "batch_tokens", "max_tokens", "loss", "rank", "alpha", "dropout", "learning_rate", "scratch", "hidden",
         "layers", "warmup", "evaluation_examples", "seed")


def swap(new: Path, place: Path) -> None:
    """Put the complete folder `new` at `place`; the previous one is removed only once the new one is there."""
    old = place.with_name(place.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if place.exists():
        place.rename(old)
    new.rename(place)
    shutil.rmtree(old, ignore_errors=True)


def write_folder(place: Path, fill) -> None:
    """`fill(folder)` writes the files into a temporary folder, which then takes the place of `place`."""
    temporary = place.with_name(place.name + ".new")
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir(parents=True)
    fill(temporary)
    swap(temporary, place)


def find(run: Path) -> Path | None:
    """The last complete state of a run folder: `last`, or what surrounds it when a swap was cut in the middle."""
    for name in (NAME, NAME + ".new", NAME + ".old"):
        folder = run / name
        if (folder / "run.json").is_file():      # written last: its presence means the folder is complete
            return folder
    return None


def fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def describe(folder: Path, options: dict, dataset: str, progress: dict) -> None:
    text = json.dumps({"options": options, "dataset": dataset, "progress": progress}, indent=2)
    (folder / "run.json").write_text(text + "\n", encoding="utf-8")


def read(folder: Path) -> dict:
    return json.loads((folder / "run.json").read_text(encoding="utf-8"))


def settle(given: dict, defaults: dict, saved: dict) -> tuple[dict, list[str]]:
    """(the options of the saved run, the names of those given on the command line with another value)."""
    refused = [name for name in FIXED if given[name] != saved[name] and given[name] != defaults[name]]
    return {name: saved[name] for name in FIXED}, refused
