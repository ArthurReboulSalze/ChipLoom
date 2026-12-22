"""JSON responses on stdout; structured failures on stderr with nonzero status."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from . import __version__, audio, cli_help, convert, demo, formats, mod, pixel_rush, project, sample_source
from .document import Document
from .errors import diagnostic_payload, error_payload
from .patch import pattern_grid, summarize
from .model import MOD_PROFILE_N, PROFILE, XM_PROFILE, Module, ValidationError, playback_plan, require_int, validate
from .review import write_preview
from .synth_cli import add_parser as add_synth_parser, run as run_synth
from .sample_cli import add_parser as add_sample_parser, run as run_sample
from .instrument_cli import add_parser as add_instrument_parser, run as run_instruments


def emit(value: object, stream=None) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), file=stream or sys.stdout)


def load(path: Path) -> Module:
    return project.load(path) if path.suffix.lower() == ".json" else formats.read(path)


def _profile_of(module: Module) -> str:
    if module.format == "xm":
        return XM_PROFILE
    return PROFILE if module.channels == 4 else MOD_PROFILE_N


def _sample_bytes(sample) -> bytes:
    if sample.bits == 16:
        import struct
        return struct.pack(f"<{len(sample.pcm)}h", *sample.pcm)
    return bytes(value & 255 for value in sample.pcm)


def describe(module: Module, pattern_index: int | None = None, grid: bool = False,
             row: int = 0, rows: int | None = None) -> dict:
    plan = playback_plan(module)
    result = {
        "title": module.title, "profile": _profile_of(module), "channels": module.channels,
        "orders": module.orders, "patterns": len(module.patterns),
        "duration_seconds": plan["duration_seconds"], "loop_start_seconds": plan["loop_start_seconds"],
        "warnings": audio.duration_warnings(plan["duration_seconds"]) + plan["warnings"],
        "sample_count": sum(bool(sample.pcm) for sample in module.samples),
        "samples": [{
            "index": index, "name": sample.name, "bytes": len(sample.pcm) * sample.bits // 8,
            "volume": sample.volume, "finetune": sample.finetune,
            "loop_start": sample.loop_start, "loop_length": sample.loop_length,
            "sha256": hashlib.sha256(_sample_bytes(sample)).hexdigest(),
            **{key: getattr(sample, key) for key, default in (("bits", 8), ("loop_mode", "forward"), ("panning", 128),
                                                               ("relative_note", 0)) if getattr(sample, key) != default},
        } for index, sample in enumerate(module.samples, 1) if sample.pcm or sample.name],
    }
    if module.format == "xm":
        result["format"] = "xm"
    if pattern_index is None and (grid or row or rows is not None):
        raise ValidationError("--grid, --row and --rows need --pattern N.", "PATCH_FIELD")
    if pattern_index is not None:
        require_int(pattern_index, "pattern", 0, len(module.patterns) - 1)
        total = module.patterns[pattern_index].rows
        count = total - row if rows is None else rows
        if grid:
            xm = module.format == "xm"
            result["pattern"] = {"index": pattern_index, "name": module.patterns[pattern_index].name,
                                 "rows": total,
                                 "columns": "row | " + " | ".join(f"ch{i}" for i in range(module.channels))
                                            + (" (note instrument volume effect)" if xm else " (note sample effect)"),
                                 "grid": pattern_grid(module, pattern_index, row, count)}
        else:
            require_int(row, "row", 0, total - 1)
            require_int(count, "rows", 1, total - row)
            result["pattern"] = {
                "index": pattern_index, "name": module.patterns[pattern_index].name,
                "rows": [{"row": index, "cells": [module.patterns[pattern_index].get(index, channel).text()
                                                  for channel in range(module.channels)]}
                         for index in range(row, row + count)],
            }
    return result


def read_ops(args: argparse.Namespace) -> object:
    """Patch operations from --ops FILE ('-' reads standard input) or repeated --op JSON."""
    if (args.ops is None) == (not args.op):
        raise ValidationError("Provide either --ops FILE or one or more --op JSON.", "PATCH_FORMAT")
    try:
        if args.op:
            ops = []
            for text in args.op:
                value = json.loads(text)
                ops.extend(value if isinstance(value, list) else [value])
            return ops
        if str(args.ops) != "-" and not args.ops.is_file():
            raise ValidationError(f"Operations file not found: {args.ops.resolve()}", "IO_ERROR")
        return json.loads(sys.stdin.read() if str(args.ops) == "-" else args.ops.read_text(encoding="utf-8"))
    except ValidationError:
        raise
    except ValueError as exc:
        raise ValidationError(f"Patch operations are not valid JSON: {exc}", "PATCH_FORMAT") from exc


def patch_project(args: argparse.Namespace) -> dict:
    output = args.output.resolve()
    if output == args.source.resolve():
        if not args.in_place:
            raise ValidationError("Writing over the source needs --in-place.", "OUTPUT_PATH")
    elif output.exists() and not args.overwrite:
        raise ValidationError(f"{output} already exists; choose a new revision path, or pass --overwrite.", "OUTPUT_PATH")
    if output.suffix.lower() != ".json":
        raise ValidationError("A patched project is written as an editable .json project.", "OUTPUT_PATH")
    from .patch import flow_changes
    document = Document(load(args.source))
    applied = document.patch(read_ops(args), args.label)
    document.save_project(output)
    plan = playback_plan(document.module)
    warnings = audio.duration_warnings(plan["duration_seconds"]) + plan["warnings"]
    flow = flow_changes(applied["diff"])
    if flow:
        warnings.append("Existing jump, break or speed/tempo effects (Bxx/Dxx/Fxx) were removed or replaced, "
                        "so check duration_seconds: " + "; ".join(flow[:12]) + (" …" if len(flow) > 12 else ""))
    return {"ok": True, "output": str(output), "changed": applied["changed"], "results": applied["results"],
            "changes": summarize(applied["diff"], 40), "cells_changed": len(applied["diff"]["cells"]),
            "duration_seconds": plan["duration_seconds"], "warnings": warnings}


def new_project(args: argparse.Namespace) -> dict:
    """A blank project: one empty sample slot, empty patterns in order, initial speed/BPM.

    A MOD gets the speed/BPM as Fxx on the first row; an XM (`--format xm`) in its header, with
    patterns of `--rows` rows (1-256)."""
    from .model import MAX_PATTERNS, MOD_MAX_CHANNELS, Pattern, Sample, ascii_field
    from .patch import set_initial_timing
    output = args.output.resolve()
    if output.suffix.lower() != ".json":
        raise ValidationError("A new project is written as an editable .json project.", "OUTPUT_PATH")
    if output.exists():
        raise ValidationError(f"{output} already exists; choose a new path.", "OUTPUT_PATH")
    fmt = getattr(args, "format", "mod") or "mod"
    rows = getattr(args, "rows", None)
    metadata = {} if args.sample_source == "none" else {"sample_source": args.sample_source}
    if fmt == "xm":
        from .xm import blank
        module = blank(args.title, args.channels, args.patterns, 64 if rows is None else rows, args.speed, args.bpm,
                       metadata)
    else:
        if rows not in (None, 64):
            raise ValidationError("A MOD pattern always has 64 rows; --rows is for --format xm.", "PATTERNS")
        require_int(args.channels, "channels", 2, MOD_MAX_CHANNELS, "CHANNELS")
        require_int(args.patterns, "patterns", 1, MAX_PATTERNS)
        ascii_field(args.title, 20, "MOD title")
        module = Module(args.title, [Sample("", (), 0)],
                        [Pattern(f"Pattern {index:02d}") for index in range(args.patterns)],
                        list(range(args.patterns)), metadata, args.channels)
        set_initial_timing(module, args.bpm, args.speed)
    validate(module)
    output.parent.mkdir(parents=True, exist_ok=True)
    project.write_json(output, project.to_dict(module))
    result = {"ok": True, "output": str(output), "speed": args.speed, "bpm": args.bpm,
              "sample_source": metadata.get("sample_source"), **describe(module)}
    if fmt == "xm":
        result["rows_per_pattern"] = module.patterns[0].rows
    return result


def record_feedback(args: argparse.Namespace) -> dict:
    from .report import add_feedback
    output = args.output.resolve()
    if output == args.project.resolve() or output.suffix.lower() != ".json":
        raise ValidationError("Feedback is written to a new .json project, distinct from the input.", "OUTPUT_PATH")
    place = None if args.pattern is None else {"pattern": args.pattern, "row": args.row, "rows": args.rows,
                                               "channel": args.channel, "channels": args.channels}
    module = add_feedback(load(args.project), args.text, args.rating, args.source, args.version, place=place)
    project.write_json(output, project.to_dict(module))
    return {"ok": True, "output": str(output), "feedback": module.metadata["feedback"][-1],
            "feedback_count": len(module.metadata["feedback"])}


def migrate(source: Path, output: Path) -> dict:
    """Write `source` (v1/v2 project or MOD) as a schema v2 project; the MOD it encodes is unchanged."""
    if source.resolve() == output.resolve():
        raise ValidationError("La sortie doit être distincte du fichier source.", "OUTPUT_PATH")
    if output.suffix.lower() != ".json":
        raise ValidationError("Migration outputs an editable JSON project (.json extension).", "OUTPUT_PATH")
    if source.suffix.lower() == ".json":
        data = project.read_json(source)
        module = project.from_dict(data)
        source_schema = data.get("schema")
    else:
        module, source_schema = formats.read(source), module_format_name(source)
    score = project.to_dict(module)
    if formats.encode(project.from_dict(score)) != formats.encode(module):
        raise ValidationError("Migration would change the exported MOD; nothing was written.", "MIGRATION_MISMATCH")
    project.write_json(output, score)
    return {"ok": True, "source_schema": source_schema, "schema": score["schema"],
            "output": str(output.resolve()), "source_bytes": source.stat().st_size,
            "output_bytes": output.stat().st_size, "mod_sha256": hashlib.sha256(formats.encode(module)).hexdigest()}


def module_format_name(path: Path) -> str:
    return "xm" if path.suffix.lower() == ".xm" else "mod"


def export_module(args: argparse.Namespace) -> dict:
    """`export`: write the module file. The format comes from --format, else the output extension,
    else the project's own; a project of the other format is converted first (see `convert`)."""
    if formats.format_of_path(args.output) is None and args.format is None:
        raise ValidationError(f"A module export is written to a .mod or .xm file, not {args.output.name!r} "
                              "(pass --format mod|xm to choose another extension deliberately); use render "
                              "for a WAV.", "OUTPUT_PATH")
    module = project.load(args.source)
    target = args.format or formats.format_of_path(args.output) or module.format
    if formats.format_of_path(args.output) not in (None, target):
        raise ValidationError(f"--format {target} does not match the extension of {args.output.name}.", "OUTPUT_PATH")
    report = None
    if target != module.format:
        module, report = convert.convert(module, target)
    payload = formats.encode(module)
    project.atomic_bytes(args.output, payload)
    result = {"ok": True, "output": str(args.output.resolve()), "bytes": len(payload),
              "sha256": audio.sha256(args.output)}
    if module.format == "xm":
        result["format"] = "xm"
    if report is not None:
        result["conversion"] = report
    return result


def convert_command(args: argparse.Namespace) -> dict:
    """`convert`: MOD to XM (lossless for the notes, effects and PCM of a MOD), or XM to MOD when it fits."""
    if args.source.resolve() == args.output.resolve():
        raise ValidationError("La sortie doit être distincte du fichier source.", "OUTPUT_PATH")
    suffix = args.output.suffix.lower()
    target = args.to or formats.format_of_path(args.output)
    if target is None and suffix != ".json":
        raise ValidationError("Give --to mod|xm, or an output ending in .mod, .xm or .json.", "OUTPUT_PATH")
    if target is not None and suffix not in (".json", f".{target}"):
        raise ValidationError(f"A {target.upper()} is written to a .{target} file (or a .json project).", "OUTPUT_PATH")
    module = load(args.source)
    # A .json output without --to converts to the other format: `convert` changes the format, while a
    # same-format project comes from `import` (or `--to` naming the source's own format, which copies).
    target = target or ("mod" if module.format == "xm" else "xm")
    converted, report = convert.convert(module, target)
    if suffix == ".json":
        project.write_json(args.output, project.to_dict(converted))
    else:
        project.atomic_bytes(args.output, formats.encode(converted))
    return {"ok": True, "output": str(args.output.resolve()), "from": module.format, "to": target,
            "conversion": report, **{key: value for key, value in describe(converted).items()
                                     if key in ("title", "profile", "channels", "duration_seconds")}}


def create_demo(args: argparse.Namespace) -> dict:
    if args.no_audio and (args.mp3 or args.with_xmp):
        raise ValidationError("--mp3 et --with-xmp nécessitent les rendus audio ; retire --no-audio.")
    song = args.song
    stem = song.replace("-", "_")
    module = pixel_rush.create(args.seed) if song == "pixel-rush" else demo.create(args.seed)
    directory = (args.output or Path("exports") / stem).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / f"{stem}.project.json"
    module_path = directory / f"{stem}.mod"
    score = project.to_dict(module)
    project.write_json(source, score)
    payload = mod.encode(project.load(source))  # Build from the saved agent-editable score.
    project.atomic_bytes(module_path, payload)
    reread = mod.read(module_path)
    duration = playback_plan(reread)["duration_seconds"]
    summary = describe(reread)
    checks = {
        "profile_valid": True,
        "mod_roundtrip_byte_exact": mod.encode(reread) == payload,
        "project_rebuild_byte_exact": mod.encode(project.from_dict(score)) == payload,
        "all_samples_created_for_this_project": all(sample.recipe is not None for sample in module.samples),
    }
    for index, sample in enumerate(module.samples, 1):
        audio.sample_preview(sample, directory / "samples" / f"{index:02d}.wav")
    rendered = {}
    mp3 = None
    if not args.no_audio:
        rendered["openmpt"] = audio.render(module_path, directory / f"{stem}.wav", "openmpt", duration, ffmpeg=args.ffmpeg)
        if args.with_xmp:
            rendered["xmp"] = audio.render(module_path, directory / f"{stem}.libxmp.wav", "xmp", duration,
                                            xmp_library=args.xmp_library)
        for engine, result in rendered.items():
            metrics = result["audio"]
            checks[f"{engine}_full_cycle"] = abs(metrics["duration_seconds"] - duration) <= 1 / metrics["sample_rate"]
            checks[f"{engine}_audible_signal"] = metrics["peak"] > 0.01
            checks[f"{engine}_no_pcm_clipping"] = metrics["clipped_samples"] == 0
            checks[f"{engine}_no_long_silence"] = metrics["longest_quiet_window_seconds"] < 0.5
        if "xmp" in rendered:
            expected = playback_plan(module)["timeline"]
            actual = rendered["xmp"]["trace"]
            checks["xmp_timing_and_order_trace"] = len(expected) == len(actual) and all(
                all(left[key] == right[key] for key in ("order", "pattern", "row", "speed", "bpm"))
                and abs(left["seconds"] - right["seconds"]) <= 1 / 48000
                for left, right in zip(expected, actual)
            )
        if args.mp3:
            mp3 = audio.export_mp3(directory / f"{stem}.wav", directory / f"{stem}.mp3", args.ffmpeg)
        write_preview(module, directory / "preview.html", f"{stem}.wav", "validation.json",
                      f"{stem}.mp3" if mp3 else None)
    report = {
        "prototype_version": __version__, "status": "pass" if all(checks.values()) else "fail",
        "module": summary, "mod_sha256": audio.sha256(module_path), "mod_bytes": len(payload),
        "checks": checks, "renders": rendered, "optional_mp3": mp3,
        "not_validated": ["human musical listening", "physical audio output", "third-party module corpus"],
        "reference_note": "libopenmpt and libxmp are distinct replay implementations; their PCM is not expected to be identical.",
    }
    project.write_json(directory / "validation.json", report)
    if not all(checks.values()):
        raise ValidationError(f"Un contrôle a échoué : consulte {directory / 'validation.json'}.")
    return {"ok": True, "title": module.title, "mod": str(module_path), "project": str(source),
            "wav": str(directory / f"{stem}.wav") if rendered else None,
            "mp3": mp3["output"] if mp3 else None,
            "preview": str(directory / "preview.html") if rendered else None,
            "validation": str(directory / "validation.json"), "mod_bytes": len(payload),
            "duration_seconds": duration, "checks_passed": len(checks),
            "audio_engines": list(rendered)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chiploom", description="ChipLoom: an agent-driven tracker toolkit (MOD with 2 to 32 channels, XM).")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    estimate = commands.add_parser("estimate", help="Estimate duration before writing a score (constant timing).")
    estimate.add_argument("--orders", type=int, required=True)
    estimate.add_argument("--rows", type=int, default=64, help="Rows played per order, default 64 (a MOD pattern "
                                                               "is 64 rows; an XM pattern up to 256).")
    estimate.add_argument("--speed", type=int, default=6)
    estimate.add_argument("--bpm", type=int, default=125)
    desktop = commands.add_parser("gui", help="Open the tracker window (needs the desktop option).")
    desktop.add_argument("source", type=Path, nargs="?", help="MOD, XM or project JSON to open.")
    desktop.add_argument("--state-dir", type=Path, help="Local folder for the session and the audio cache.")
    desktop.add_argument("--no-restore", action="store_true", help="Do not reopen the last file.")
    generate = commands.add_parser("demo", help="Build one of the original compositions and its samples.")
    generate.add_argument("--song", choices=("first-light", "pixel-rush"), default="first-light")
    generate.add_argument("--output", type=Path, help="Output folder (default: exports/ and the name of the song).")
    generate.add_argument("--seed", type=int, default=104729)
    generate.add_argument("--no-audio", action="store_true", help="Build the MOD and the samples without an external audio engine.")
    generate.add_argument("--with-xmp", action="store_true", help="Also check playback in libxmp.")
    generate.add_argument("--mp3", action="store_true", help="Also write an MP3 listening copy.")
    generate.add_argument("--ffmpeg")
    generate.add_argument("--xmp-library", type=Path)
    preview = commands.add_parser("preview", help="Build a portable HTML listening bundle from a project or MOD.")
    preview.add_argument("source", type=Path)
    preview.add_argument("--output", type=Path, required=True, help="New output directory.")
    preview.add_argument("--mp3", action="store_true")
    preview.add_argument("--ffmpeg")
    preview.add_argument("--language", choices=("en", "fr"), default="en")
    analyze = commands.add_parser("analyze", help="Study a reference MOD or ZIP in read-only mode; does not import it for editing.")
    analyze.add_argument("source", type=Path)
    analyze.add_argument("--output", type=Path, required=True)
    analyze.add_argument("--probe", action="store_true", help="Also estimate duration with ffprobe/libopenmpt.")
    from .sample_library import CATEGORIES, DEFAULT_LIBRARY
    from .usage import ROLE_ORDER
    samples = commands.add_parser("samples", help="Local sample library: extract, search, audition, insert, palettes, "
                                                  "manage the active bank and add samples one by one.")
    sample_commands = samples.add_subparsers(dest="sample_command", required=True)
    for name in ("extract", "list", "inspect", "preview", "add", "edit", "audit", "palettes", "palette", "use-palette",
                 "bank", "slots", "import-slot", "import-wav", "relabel"):
        command = sample_commands.add_parser(name, help=cli_help.COMMANDS[f"samples {name}"])
        command.add_argument("--library", type=Path, default=None,
                             help=f"Sample bank folder (default: the active bank, else {DEFAULT_LIBRARY}).")
        if name == "bank":
            group = command.add_mutually_exclusive_group()
            group.add_argument("--set", type=Path, dest="set_path", help="Make this bank folder the active bank.")
            group.add_argument("--new", type=Path, dest="new_path", help="Create an empty bank here and make it active.")
            group.add_argument("--starter", type=Path, nargs="?", const=True, dest="starter_path",
                               help="Build the ChipLoom starter bank (generated sounds) here, or at its default "
                                    "place, and make it active.")
            group.add_argument("--console", type=Path, nargs="?", const=True, dest="console_path",
                               help="Build the ChipLoom console bank (sounds in the manner of 8-bit console chips, "
                                    "generated) here, or at its default place, and make it active.")
            group.add_argument("--free", type=Path, nargs="?", const=True, dest="free_path",
                               help="Build the free bank (two CC0 sample packs, see --download) here, or at its default "
                                    "place, and make it active.")
            command.add_argument("--packs", type=Path, help="With --free: the folder of the two archives (default: "
                                                            "packs/ under the ChipLoom home).")
            command.add_argument("--download", action="store_true",
                                 help="With --free: download the archives that are missing from their official "
                                      "addresses (7.7 MB in all, size and SHA-256 checked). Only when the owner agrees.")
        if name in ("slots", "import-slot"):
            command.add_argument("module", type=Path, help="MOD, XM or JSON project to read; read only.")
        if name == "import-slot":
            command.add_argument("--slot", type=int, required=True)
        if name == "import-wav":
            command.add_argument("wav", type=Path, help="WAV (8/16/24/32-bit PCM) or FLAC file, mono or mixed down.")
            command.add_argument("--loop-start", type=int, default=0, help="Loop start in frames.")
            command.add_argument("--loop-length", type=int, default=0, help="Loop length in frames (0: one-shot).")
        if name in ("import-slot", "import-wav"):
            command.add_argument("--name", help="Name in the bank (default: the sample's or file's own name).")
            command.add_argument("--role", choices=ROLE_ORDER[:-1], help="Role (default: scored from the song or sound).")
            command.add_argument("--category", choices=CATEGORIES)
            command.add_argument("--tag", action="append", default=[])
        if name == "extract":
            command.add_argument("source", type=Path, help="Reference MOD, XM, ZIP of either, or folder (recursive); read only.")
        if name in ("inspect", "preview", "add", "edit"):
            command.add_argument("id", help="Stable library ID, e.g. SMP-0001.")
        if name in ("palette", "use-palette"):
            command.add_argument("id", help="Palette ID, e.g. PAL-0001.")
        if name == "list":
            command.add_argument("--query", default="")
            command.add_argument("--tag", action="append", default=[])
            command.add_argument("--category", choices=CATEGORIES)
            command.add_argument("--role", choices=ROLE_ORDER, help="Scored role (kick, snare, hat, bass, lead ...).")
            command.add_argument("--format", choices=("mod", "xm"), dest="fmt", help="Origin format of the sample.")
            command.add_argument("--compatible", action="store_true")
            command.add_argument("--offset", type=int, default=0)
            command.add_argument("--limit", type=int, default=20)
        if name == "palettes":
            command.add_argument("--role", choices=ROLE_ORDER, help="Only palettes that play this role.")
            command.add_argument("--format", choices=("mod", "xm"), dest="fmt")
            command.add_argument("--channels", type=int)
        if name == "use-palette":
            command.add_argument("project", type=Path, help="Library-mode project the palette goes into.")
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--slots", type=int, nargs="+", help="Target slot of each entry, in role order.")
            command.add_argument("--adapt", action="store_true", help="Adapt entries outside the MOD profile on a copy.")
            command.add_argument("--all", action="store_true", help="Also insert the entries the song never plays.")
            command.add_argument("--retune", action="store_true",
                                 help="XM: align entries tuned differently from the palette's most played one "
                                      "(relative note and finetune; the PCM is not touched).")
        if name == "preview":
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--note", default="C-2")
            command.add_argument("--seconds", type=float, default=1.0)
        if name == "add":
            command.add_argument("--project", type=Path, required=True)
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--slot", type=int)
            command.add_argument("--replace", action="store_true")
            command.add_argument("--adapt", action="store_true", help="Explicitly adapt an incompatible one-shot on a copy.")
        if name == "edit":
            command.add_argument("--name")
            command.add_argument("--category", choices=CATEGORIES)
            command.add_argument("--tag", action="append", default=None, help="Replaces tags; repeat for multiple tags.")
            command.add_argument("--role", choices=ROLE_ORDER[:-1], help="Set the role (recorded as the owner's choice).")
            command.add_argument("--semitones", type=int,
                                 help="Tuning correction kept in the bank, applied on insertion (12 = one octave up).")
            command.add_argument("--cents", type=int, help="Fine tuning correction, -100..100 cents.")
    add_synth_parser(commands)
    add_sample_parser(commands)
    add_instrument_parser(commands)
    new = commands.add_parser("new", help="Write a blank project: empty patterns, one empty sample slot, speed/BPM.")
    new.add_argument("--output", type=Path, required=True, help="New .json project; must not exist yet.")
    new.add_argument("--format", choices=("mod", "xm"), default="mod",
                     help="mod (default) or xm (FastTracker 2 profile fasttracker2-xm-v1).")
    new.add_argument("--title", default="", help="Song title, up to 20 ASCII characters.")
    new.add_argument("--channels", type=int, default=4, help="Channel count, 2 to 32 (default 4; a MOD with another "
                                                             "count uses the protracker-nch-pal-v1 profile).")
    new.add_argument("--patterns", type=int, default=1, help="Empty patterns, played in order (default 1; "
                                                             "up to 100 in a MOD, 256 in an XM).")
    new.add_argument("--rows", type=int, help="XM rows per pattern, 1 to 256 (default 64; a MOD pattern is 64 rows).")
    new.add_argument("--speed", type=int, default=6, help="Initial speed 1-31: Fxx on the first row of a MOD, the "
                                                          "header's default_speed in an XM.")
    new.add_argument("--bpm", type=int, default=125, help="Initial BPM (33-255 in a MOD, 32-255 in an XM): Fxx "
                                                          "on the first row of a MOD, the header's default_bpm in an XM.")
    new.add_argument("--sample-source", choices=("library", "synthesized", "mixed", "none"), default="library",
                     help="Recorded metadata.sample_source (default library; none records nothing).")
    migrate_parser = commands.add_parser("migrate", help="Rewrite a project (v1 or v2) or MOD as a schema v2 project.")
    migrate_parser.add_argument("source", type=Path)
    migrate_parser.add_argument("--output", type=Path, required=True, help="New .json project; must differ from the source.")
    patch = commands.add_parser("patch", help="Apply batch edit operations to a project as one validated transaction.")
    patch.add_argument("source", type=Path, help="Project JSON (or MOD) to edit; read only unless --in-place.")
    patch.add_argument("--output", type=Path, required=True, help="Edited .json project.")
    patch.add_argument("--ops", type=Path, help="JSON file with a list of operations ('-' for standard input).")
    patch.add_argument("--op", action="append", help="One operation (or a list) as JSON; repeat for several.")
    patch.add_argument("--label", default="Patch", help="Label for the change history.")
    patch.add_argument("--in-place", action="store_true", help="Allow --output to be the source project.")
    patch.add_argument("--overwrite", action="store_true", help="Allow --output to replace an existing file other than the source.")
    norms_parser = commands.add_parser("norms", help="Measure articulation norms (arpeggio runs, note lengths, rests, "
                                                     "density) on reference MOD/XM files, folders or ZIPs; aggregates only.")
    norms_parser.add_argument("sources", type=Path, nargs="+")
    norms_parser.add_argument("--details", action="store_true",
                              help="Also list per-module measures with file names (local use only; do not publish).")
    norms_parser.add_argument("--output", type=Path, help="Also write the JSON to this file.")
    dataset_parser = commands.add_parser("dataset", help="Training text for a local phrase model, from modules the "
                                                         "owner supplies; the result stays on this machine.")
    dataset_commands = dataset_parser.add_subparsers(dest="dataset_command", required=True)
    dataset_build = dataset_commands.add_parser("build", help="Read MOD/XM files, folders or ZIPs and write "
                                                              "train/validation/test examples to a folder.")
    dataset_build.add_argument("sources", type=Path, nargs="+")
    dataset_build.add_argument("--output", type=Path, required=True, help="New folder for the dataset.")
    dataset_build.add_argument("--rows", type=int, default=32, help="Rows per window (default 32).")
    dataset_build.add_argument("--variants", type=int, default=2,
                               help="Channel orders written per window (default 2).")
    dataset_build.add_argument("--min-rows", type=int, default=8, help="Shortest window written (default 8 rows).")
    dataset_build.add_argument("--min-notes", type=int, default=4, help="Fewest note starts in a window (default 4).")
    dataset_build.add_argument("--test-percent", type=float, default=5.0,
                               help="Share of songs held out for the test (default 5).")
    dataset_build.add_argument("--validation-percent", type=float, default=5.0,
                               help="Share of songs held out for validation (default 5).")
    dataset_build.add_argument("--seed", type=int, default=0, help="Seed of the split and of the channel orders.")
    dataset_build.add_argument("--overwrite", action="store_true", help="Rebuild a dataset already in --output.")
    lint = commands.add_parser("lint", help="List cells whose effect does nothing, or not what the score suggests "
                                            "(FastTracker II / ProTracker rules along the playback timeline).")
    lint.add_argument("source", type=Path)
    lint.add_argument("--strict", action="store_true", help="Exit with status 1 when there is any finding.")
    report = commands.add_parser("report", help="Measure a composition: density, ranges, gaps, repetition, estimated key.")
    report.add_argument("source", type=Path)
    report.add_argument("--library", type=Path, help="Sample bank whose median levels are the loudness reference "
                                                     "(default: exports/sample_library when it exists, for "
                                                     "library and synthesized projects alike, else fixed "
                                                     "reference levels).")
    compare = commands.add_parser("compare", help="Build a blind A/B listening page for two versions in a new directory.")
    compare.add_argument("first", type=Path)
    compare.add_argument("second", type=Path)
    compare.add_argument("--output", type=Path, required=True)
    compare.add_argument("--mp3", action="store_true")
    compare.add_argument("--ffmpeg")
    compare.add_argument("--language", choices=("en", "fr"), default="en")
    compare.add_argument("--seed", type=int)
    compare.add_argument("--seconds", type=float, help="Render the same excerpt length from the start of both versions.")
    compare.add_argument("--labels", nargs=2, metavar=("FIRST", "SECOND"))
    compare.add_argument("--equalize", action="store_true",
                         help="Turn the louder render down to the integrated loudness of the quieter one.")
    compare.add_argument("--show-answer", action="store_true",
                         help="Also print the X/Y answer key (by default only the path of answer_key.json).")
    feedback = commands.add_parser("feedback", help="Record listening feedback in a project's metadata.")
    feedback.add_argument("project", type=Path)
    feedback.add_argument("--text", required=True)
    feedback.add_argument("--rating", type=int, help="1 to 5.")
    feedback.add_argument("--source", default="owner", help="Who gave the feedback (default owner).")
    feedback.add_argument("--version", help="Version label the feedback refers to.")
    feedback.add_argument("--pattern", type=int, help="Tie the note to a block: its pattern (then --row, --rows, "
                                                       "--channel, --channels).")
    feedback.add_argument("--row", type=int, default=0)
    feedback.add_argument("--rows", type=int, default=1)
    feedback.add_argument("--channel", type=int, default=0)
    feedback.add_argument("--channels", type=int, default=1)
    feedback.add_argument("--output", type=Path, required=True)
    convert_parser = commands.add_parser(
        "convert", help="Convert between MOD and XM (a MOD to XM keeps notes, effects and PCM; XM to MOD only when it fits).")
    convert_parser.add_argument("source", type=Path, help="MOD, XM or project JSON.")
    convert_parser.add_argument("--output", type=Path, required=True, help="New .mod, .xm or .json file.")
    convert_parser.add_argument("--to", choices=("mod", "xm"), help="Target format; default: the output extension "
                                                                    "(.mod or .xm), or for a .json output the other "
                                                                    "format than the source's.")
    mcp = commands.add_parser("mcp", help="Run the Model Context Protocol adapter on stdio (for MCP clients).")
    mcp.add_argument("--root", type=Path, help="Working directory for relative paths in tool calls.")
    from .live_cli import add_parser as add_live_parser
    add_live_parser(commands)
    for name in ("inspect", "validate", "export", "import", "render"):
        command = commands.add_parser(name, help=cli_help.COMMANDS[name])
        command.add_argument("source", type=Path)
        if name == "inspect":
            command.add_argument("--pattern", type=int)
            command.add_argument("--grid", action="store_true", help="Show the pattern as tracker grid text lines.")
            command.add_argument("--row", type=int, default=0, help="First row shown with --pattern.")
            command.add_argument("--rows", type=int, help="Number of rows shown with --pattern.")
        if name == "validate":
            command.add_argument("--report", action="store_true", help="Collect independent JSON project errors in one read-only report.")
            command.add_argument("--sample-source", choices=("synthesized", "library"),
                                 help="Require every sample to be a created recipe (synthesized) or a library sample "
                                      "(no recipe). Without it, a declared metadata.sample_source is checked.")
        if name in ("export", "import", "render"):
            command.add_argument("--output", type=Path, required=True)
        if name == "export":
            command.add_argument("--format", choices=("mod", "xm"),
                                 help="Module format; default: the output extension, else the project's own. "
                                      "A project of the other format is converted (see `convert`).")
        if name == "render":
            command.add_argument("--engine", choices=("openmpt", "xmp"), default="openmpt")
            command.add_argument("--seconds", type=float)
            command.add_argument("--from-order", type=int, help="Start at the first visit to this zero-based order; preserve prior replay state.")
            command.add_argument("--sample-rate", type=int, default=48000)
            command.add_argument("--ffmpeg")
            command.add_argument("--xmp-library", type=Path)
            command.add_argument("--mp3-output", type=Path, help="Also write an MP3 listening copy of the rendered WAV.")
            command.add_argument("--mp3-normalize", action="store_true",
                                 help="Scale the MP3 copy so its peak sits at -1 dBFS (the WAV is untouched).")
    cli_help.fill(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "gui":
            try:
                from .desktop import main as desktop_main
            except ModuleNotFoundError as exc:
                if exc.name and exc.name.startswith("PySide6"):
                    raise RuntimeError("L'interface demande PySide6. Exécute python -m pip install -e '.[desktop]' dans un environnement virtuel.") from exc
                raise
            return desktop_main(args.source, args.state_dir, not args.no_restore)
        if args.command == "estimate":
            require_int(args.orders, "orders", 1, 256)  # 128 in a MOD, 256 in an XM
            require_int(args.rows, "rows", 1, 256)  # a MOD pattern has 64 rows, an XM pattern 1 to 256
            require_int(args.speed, "speed", 1, 31)
            require_int(args.bpm, "bpm", 33, 255)
            per_order = args.rows * args.speed * 2.5 / args.bpm
            duration = args.orders * per_order
            result = {"ok": True, "orders": args.orders, "rows_per_order": args.rows,
                      "speed": args.speed, "bpm": args.bpm, "seconds_per_order": round(per_order, 9),
                      "duration_seconds": round(duration, 9), "warnings": audio.duration_warnings(duration),
                      "assumptions": "Constant speed/BPM, no jumps or early breaks. Validate the finished score for its playback plan."}
        elif args.command == "demo":
            result = create_demo(args)
        elif args.command == "preview":
            from .preview import create_bundle
            result = create_bundle(args.source, args.output, args.mp3, args.ffmpeg, args.language)
        elif args.command == "samples":
            from . import sample_intake
            from .sample_library import SampleLibrary
            action = args.sample_command
            bank = SampleLibrary(args.library or (sample_intake.active_library() if action == "bank"
                                                  else sample_intake.ensure_active_bank()))
            if action == "bank":
                if (args.packs or args.download) and not args.free_path:
                    raise ValidationError("--packs and --download go with --free.", "SAMPLE_LIBRARY")
                asked = args.starter_path or args.console_path or args.free_path
                if asked:
                    kind = "starter" if args.starter_path else "console" if args.console_path else "free"
                    target = sample_intake.generated_path(kind) if asked is True else asked
                    built = sample_intake.build_bank(kind, target, args.packs, args.download)
                    result = {**sample_intake.set_active_library(target), "built": built}
                elif args.new_path:
                    created = SampleLibrary(args.new_path).create()
                    result = {**sample_intake.set_active_library(args.new_path), "created": created["library"]}
                elif args.set_path:
                    result = sample_intake.set_active_library(args.set_path)
                else:
                    result = sample_intake.describe_active()
            elif action == "slots":
                result = sample_intake.song_slots(sample_intake.load_song(args.module), bank)
            elif action == "import-slot":
                result = sample_intake.add_from_module(bank, args.module, args.slot, name=args.name, role=args.role,
                                                       category=args.category, tags=args.tag)
            elif action == "import-wav":
                result = sample_intake.add_from_wav(bank, args.wav, args.name, args.role, args.category, args.tag,
                                                    args.loop_start, args.loop_length)
            elif action == "relabel":
                result = sample_intake.relabel(bank)
            elif action == "extract":
                result = bank.extract(args.source)
            elif action == "list":
                result = bank.search(args.query, args.tag, args.category, args.compatible, args.offset, args.limit,
                                     args.role, args.fmt)
            elif action == "palettes":
                result = bank.palettes(args.role, args.fmt, args.channels)
            elif action == "palette":
                result = {"ok": True, "palette": bank.palette(args.id)}
            elif action == "use-palette":
                output = args.output.resolve()
                if output == args.project.resolve() or output.is_relative_to(bank.path):
                    raise ValidationError("Output must differ from the input project and be outside the sample bank.")
                if output.suffix.lower() != ".json":
                    raise ValidationError("Palette insertion outputs an editable JSON project.")
                module, info = bank.use_palette(args.id, project.load(args.project), args.slots, args.adapt, args.all,
                                                args.retune)
                project.write_json(output, project.to_dict(module))
                result = {"ok": True, "output": str(output), **info}
            elif action == "inspect":
                result = {"ok": True, "sample": bank.inspect(args.id)}
            elif action == "audit":
                result = bank.audit()
            elif action == "preview":
                result = bank.audition(args.id, args.output, args.note, args.seconds)
            elif action == "edit":
                retune = None
                if args.semitones is not None or args.cents is not None:
                    retune = {"semitones": args.semitones or 0, "cents": args.cents or 0}
                if (args.name, args.category, args.tag, args.role, retune) == (None,) * 5:
                    raise ValidationError("Provide --name, --category, --tag, --role, --semitones or --cents to edit "
                                          "a library entry.")
                result = {"ok": True, "sample": bank.edit(args.id, args.name, args.category, args.tag, args.role,
                                                          retune)}
            elif action == "add":
                output = args.output.resolve()
                if output == args.project.resolve() or output.is_relative_to(bank.path):
                    raise ValidationError("Output must differ from the input project and be outside the sample bank.")
                if output.suffix.lower() != ".json":
                    raise ValidationError("Sample insertion outputs an editable JSON project.")
                module, info = bank.insert(project.load(args.project), args.id, args.slot, args.replace, args.adapt)
                project.write_json(output, project.to_dict(module))
                result = {"ok": True, "output": str(output), **info}
        elif args.command == "synth":
            result = run_synth(args)
        elif args.command == "sample":
            result = run_sample(args)
        elif args.command == "instruments":
            result = run_instruments(args)
        elif args.command == "analyze":
            from .references import analyze_source
            if args.source.resolve() == args.output.resolve():
                raise ValueError("Analysis output must differ from the source.")
            result = analyze_source(args.source, args.probe)
            project.write_json(args.output, result)
            emit({"ok": result["ok"], "output": str(args.output.resolve()), "modules": len(result["modules"]),
                  "editable_modules": sum(entry.get("editable_in_current_profile", False) for entry in result["modules"]),
                  "source_unchanged": result["source_unchanged"]})
            return 0 if result["ok"] else 2
        elif args.command in ("inspect", "validate"):
            if args.command == "validate" and args.report and args.source.suffix.lower() == ".json":
                data = project.read_json(args.source)
                entries = [diagnostic_payload(entry) for entry in project.diagnose(data)]
                if not entries:
                    try:
                        _, problems = sample_source.violations(project.from_dict(data), args.sample_source)
                    except sample_source.SampleSourceError as exc:
                        problems = exc.violations
                    entries = [{"path": f"samples[{item['slot'] - 1}]" if item.get("slot") else "metadata.sample_source",
                                "code": "SAMPLE_SOURCE",
                                "message": item["reason"] + (f" ({item['name']!r})" if item.get("name") else "")}
                               for item in problems]
                if entries:
                    emit({"ok": False, "error": "ValidationError", "code": "PROJECT_INVALID",
                          "message": "Project validation failed.",
                          "errors": entries, "error_count": len(entries)}, stream=sys.stderr)
                    return 2
            module = load(args.source)
            validate(module)
            source_check = sample_source.enforce(module, getattr(args, "sample_source", None))                 if args.command == "validate" else None
            result = {"ok": True, **describe(module, getattr(args, "pattern", None), getattr(args, "grid", False),
                                             getattr(args, "row", 0), getattr(args, "rows", None))}
            if source_check is not None:
                result["sample_source"] = source_check
            if getattr(args, "report", False):
                from .lint import lint
                found = lint(module)
                result.update(errors=[], error_count=0,
                              lint={"count": found["count"], "counts": found["counts"],
                                    "note": "Advice, not errors: run `lint` for every cell and the reason."})
        elif args.command in ("export", "import"):
            if args.source.resolve() == args.output.resolve():
                raise ValidationError("La sortie doit être distincte du fichier source.", "OUTPUT_PATH")
            if args.command == "export":
                result = export_module(args)
            else:
                module = formats.read(args.source)
                project.write_json(args.output, project.to_dict(module, recipes=False))
                result = {"ok": True, "output": str(args.output.resolve()), "schema": project.SCHEMA_V2,
                          **describe(module), "import_notes": formats.import_notes(module)}
        elif args.command == "convert":
            result = convert_command(args)
        elif args.command == "patch":
            result = patch_project(args)
        elif args.command == "new":
            result = new_project(args)
        elif args.command == "norms":
            from .norms import norms
            result = {"ok": True, **norms(args.sources, details=args.details)}
            if args.output:
                project.write_json(args.output, result)
                result = {**result, "output": str(args.output.resolve())}
        elif args.command == "dataset":
            from .dataset import build
            result = {"ok": True, **build(args.sources, args.output, rows=args.rows, variants=args.variants,
                                          min_rows=args.min_rows, min_notes=args.min_notes,
                                          test_percent=args.test_percent,
                                          validation_percent=args.validation_percent, seed=args.seed,
                                          overwrite=args.overwrite)}
        elif args.command == "lint":
            from .lint import lint
            result = {"ok": True, **lint(load(args.source))}
            if args.strict and not result["clean"]:
                emit(result)
                return 1
        elif args.command == "report":
            from .report import analyze, loudness_reference
            module = load(args.source)
            result = {"ok": True, **analyze(module, loudness_reference(module, args.library))}
        elif args.command == "compare":
            from .compare import create_comparison
            result = create_comparison(args.first, args.second, args.output, mp3=args.mp3, ffmpeg=args.ffmpeg,
                                       language=args.language, seed=args.seed, seconds=args.seconds,
                                       labels=tuple(args.labels) if args.labels else None,
                                       show_answer=args.show_answer, equalize=args.equalize)
        elif args.command == "feedback":
            result = record_feedback(args)
        elif args.command == "mcp":
            from .mcp_server import main as mcp_main
            return mcp_main(args.root.resolve() if args.root else None)
        elif args.command == "live":
            from .live_cli import run as run_live
            result = run_live(args)
        elif args.command == "migrate":
            result = migrate(args.source, args.output)
        elif args.command == "render":
            result = {"ok": True, **audio.render(
                args.source, args.output, args.engine, args.seconds, args.sample_rate,
                args.ffmpeg, args.xmp_library, from_order=args.from_order,
            )}
            if args.mp3_output:
                result["optional_mp3"] = audio.export_mp3(args.output, args.mp3_output, args.ffmpeg,
                                                          normalize=args.mp3_normalize)
        emit(result)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        emit(error_payload(exc), stream=sys.stderr)
        return 2
