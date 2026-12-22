"""Help texts of the command line for the options whose `add_argument` gives none.

`fill(parser)` runs once at the end of `cli.build_parser`: for every option or argument without a help text it looks
for "command name" first, then for the name alone. A test checks that nothing is left without a text, so a new option
gets one either where it is declared or here. `COMMANDS` holds the one-line summary of the subcommands built in loops.
"""
from __future__ import annotations

import argparse

COMMANDS = {
    "samples extract": "Fill a bank from MOD, XM, ZIP files or a folder; entries are deduplicated and given a role.",
    "samples list": "Search the bank by text, tag, category, role or format.",
    "samples inspect": "Show one entry: measurements, labels, compatibility and estimated pitch.",
    "samples preview": "Write a WAV of an entry played at a tracker note.",
    "samples add": "Insert an entry into a project slot (a new project is written).",
    "samples edit": "Rename an entry, change its category, tags or role, or store a tuning correction.",
    "samples audit": "Check the bank and count its entries by role, category, bits and origin.",
    "samples palettes": "List the palettes: the samples each reference module plays together.",
    "samples palette": "Show one palette: entries, roles, channel layout, measured tuning.",
    "samples use-palette": "Insert a palette into a project, slots in role order.",
    "samples bank": "Show the active bank, change it, or build one (starter, console, free).",
    "samples slots": "List a song's samples with their role, tuning and bank entry.",
    "samples import-slot": "Add one sample of a song to the bank.",
    "samples import-wav": "Add a WAV or FLAC file to the bank.",
    "samples relabel": "Give older entries their source's sample name.",
    "inspect": "Summarize a project or module; with --pattern, show a pattern.",
    "validate": "Check a project or module against its format.",
    "export": "Write the MOD or XM file of a project.",
    "import": "Turn a MOD or XM into an editable project.",
    "render": "Render a project or module to a WAV.",
}

# Shared by every command that has the option, unless "command option" says otherwise.
COMMON = {
    "--ffmpeg": "Path of the FFmpeg program (default: found on PATH).",
    "--xmp-library": "Path of the libxmp library (default: the one tools/setup_reference.py installed).",
    "--mp3": "Also write MP3 listening copies.",
    "--language": "Language of the page.",
    "--finetune": "MOD finetune, -8 to 7 (1/8 of a semitone each).",
    "--volume": "Sample volume, 0 to 64.",
    "--offset": "Entries to skip, for the next page of a long list.",
    "--limit": "Most entries returned.",
    "--category": "Signal category.",
    "--tag": "A tag; repeat for several.",
    "--slot": "Sample slot, counted from 1.",
    "--replace": "Allow overwriting an occupied slot.",
    "--name": "Name of the sample, up to 22 ASCII characters.",
    "--label": "Name of the change in the undo history.",
    "--row": "First row, counted from 0.",
    "--rows": "Number of rows.",
    "--channel": "First channel, counted from 0.",
    "--channels": "Number of channels.",
    "--pattern": "Pattern number, counted from 0.",
    "--output": "New .json project, different from the input.",
    "project": "Project JSON to read; it is not changed.",
    "source": "Project JSON, MOD or XM.",
    "sources": "MOD or XM files, ZIP archives, or folders searched recursively.",
}

SPECIFIC = {
    "estimate --orders": "Number of orders played.",
    "estimate --speed": "Ticks per row (Fxx below 20).",
    "estimate --bpm": "Tempo in BPM.",
    "demo --song": "Which composition to build.",
    "demo --seed": "Seed of the generated noises; the same seed gives the same bytes.",
    "analyze source": "MOD, or ZIP of MODs, to study; read only.",
    "analyze --output": "Also write the study to this .json file.",
    "samples list --query": "Text to look for in names, IDs and tags.",
    "samples list --tag": "Only entries with this tag; repeat to require several.",
    "samples list --category": "Only entries of this signal category.",
    "samples list --compatible": "Only entries that fit a MOD as they are.",
    "samples preview --output": "New .wav file.",
    "samples preview --note": "Tracker note to play, for example C-2.",
    "samples preview --seconds": "Length of the WAV.",
    "samples add --project": "Project JSON to read; it is not changed.",
    "samples add --slot": "Slot to fill, counted from 1 (default: the first free one).",
    "samples edit --name": "New name, up to 22 ASCII characters.",
    "samples edit --category": "New signal category.",
    "samples palettes --format": "Only palettes of this module format.",
    "samples palettes --channels": "Only palettes of modules with this channel count.",
    "samples import-slot --slot": "Slot of the song to add, counted from 1.",
    "samples import-slot --category": "Signal category (default: measured).",
    "samples import-wav --category": "Signal category (default: measured).",
    "synth preview --name": "Name given to the sample.",
    "synth preview --note": "Tracker note to play, for example C-2.",
    "synth preview --seconds": "Length of the WAV.",
    "synth preview --role": "Role whose reference level the measurements are compared with.",
    "synth palette --title": "Title of the new project.",
    "synth palette --style": "Set of recipes.",
    "sample draw --slot": "Slot to write, counted from 1.",
    "sample draw --cycles": "Copies of the drawn cycle in the loop: more of them tune it more finely.",
    "sample draw --peak": "Fraction of full scale of the loudest byte, 0 to 1.",
    "sample draw --volume": "Volume 0 to 64 (default: matched to the reference level as a recipe, else 40).",
    "sample waveform --slot": "Slot of the project to draw, counted from 1.",
    "sample waveform --buckets": "Number of minimum and maximum pairs returned.",
    "instruments list --query": "Text to look for in names, IDs and tags.",
    "instruments list --tag": "Only instruments with this tag; repeat to require several.",
    "instruments list --role": "Only instruments of this role.",
    "instruments save --role": "Role of the instrument.",
    "instruments save --replace": "Allow overwriting an instrument with the same ID.",
    "instruments delete id": "ID of the instrument.",
    "compare first": "First version: project JSON, MOD or XM.",
    "compare second": "Second version: project JSON, MOD or XM.",
    "compare --output": "New or empty folder for the page.",
    "compare --seed": "Seed of the X and Y assignment, to build the same page again (default: random).",
    "compare --labels": "Names of the two versions, shown after the reveal.",
    "feedback --text": "What the owner said.",
    "live changes --since": "Only entries after this revision.",
    "live changes --author": "Only entries of this author.",
    "live withdraw id": "ID of the proposal.",
    "live take path": "Saved project or module.",
    "live take --label": "Name shown to the owner.",
    "live comments --status": "Which comments to list.",
    "live comment text": "Text of the comment.",
    "live reply text": "Text of the reply.",
    "live reply --author": "Who is replying (default: agent).",
    "live resolve id": "ID of the comment.",
    "live resolve --reopen": "Open the comment again instead of closing it.",
    "live resolve --author": "Who is closing it (default: agent).",
    "live open path": "Project or module the window should open.",
    "live save --output": "Write a copy here instead of the session's own file.",
    "live serve source": "Project JSON, MOD or XM to share.",
    "live serve --port": "Port to listen on (0: any free one).",
    "import source": "MOD or XM to read.",
    "import --output": "New .json project.",
    "export --output": "New module file, .mod or .xm.",
    "render --output": "New .wav file.",
    "render --engine": "Player: libopenmpt through FFmpeg, or libxmp.",
    "render --seconds": "Length to render, up to 120 seconds (default: one playback cycle).",
    "render --sample-rate": "Sample rate in Hz, 8000 to 96000.",
}


def fill(parser: argparse.ArgumentParser, path: str = "") -> None:
    """Give a help text to every option and argument of `parser` and its subcommands that has none."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                fill(child, f"{path} {name}".strip())
        elif not action.help:
            name = action.option_strings[-1] if action.option_strings else action.dest
            action.help = SPECIFIC.get(f"{path} {name}") or COMMON.get(name)
