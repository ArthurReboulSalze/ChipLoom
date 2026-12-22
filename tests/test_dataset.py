"""The training dataset: examples per window, repeats dropped, copies of a song kept in one split."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
import math
from pathlib import Path
import random
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tracker4agents import cli, dataset, formats, phrases
from tracker4agents.model import NOTES, Module, Pattern, Sample, ValidationError, cell

ROOT = Path(__file__).resolve().parents[1]


def looped(frames: int) -> Sample:
    return Sample("private name", tuple(round(100 * math.sin(2 * math.pi * index / frames))
                                        for index in range(frames)), 64, 0, 0, frames)


def tune(seed: int, transpose: int = 0, frames: int = 32, title: str = "Secret Title") -> Module:
    """Two patterns of a random melody over a bass, played 0 1 0 1: the second half repeats the first."""
    source = random.Random(seed)
    patterns = []
    for _ in range(2):
        pattern = Pattern()
        for row in range(0, 64, 2):
            pattern.put(row, 0, cell(NOTES[12 + transpose + source.randrange(12)], 1))
        for row in range(0, 64, 8):
            pattern.put(row, 1, cell(NOTES[transpose + source.randrange(8)], 2))
        patterns.append(pattern)
    return Module(title, [looped(frames), looped(2 * frames)], patterns, [0, 1, 0, 1])


def records(folder: Path, split: str) -> list[dict]:
    return [json.loads(line) for line in (folder / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()]


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.folder, True)
        sources = cls.folder / "modules"
        sources.mkdir()
        for seed in range(1, 7):
            (sources / f"song{seed}.mod").write_bytes(formats.encode(tune(seed)))
        (sources / "song1 remix.mod").write_bytes(formats.encode(tune(1, transpose=2, frames=64, title="Other")))
        (sources / "song2 again.mod").write_bytes(formats.encode(tune(2)))         # the same bytes as song2
        (sources / "broken.mod").write_bytes(b"not a module")
        with zipfile.ZipFile(sources / "set.zip", "w") as archive:
            archive.writestr("inside/song7.mod", formats.encode(tune(7)))
        cls.sources = sources
        cls.output = cls.folder / "dataset"
        cls.summary = dataset.build([sources], cls.output, test_percent=15, validation_percent=15)
        cls.manifest = json.loads((cls.output / "manifest.json").read_text(encoding="utf-8"))

    def test_modules_are_read_once_and_unreadable_ones_counted(self):
        modules = self.summary["modules"]
        self.assertEqual(modules["read"], 8)
        self.assertEqual(modules["skipped"]["duplicate_file"], 1)
        self.assertEqual(sum(modules["skipped"].values()), 2)
        self.assertEqual(modules["formats"], {"mod": 8})

    def test_a_repeated_pair_of_windows_is_written_once(self):
        windows = self.summary["windows"]
        # 8 songs x 4 orders x 2 windows. The windows of a song are A0 A1 B0 B1 A0 A1 B0 B1: the fifth follows
        # B1 for the first time and is kept, the last three repeat a pair (window before, window) already written.
        self.assertEqual(windows["total"], 64)
        self.assertEqual(windows["repeated"], 8 * 3)
        self.assertEqual(windows["kept"], 40)
        self.assertEqual(self.summary["examples"]["total"], 80)       # two channel orders per window

    def test_a_copy_in_another_key_with_other_samples_shares_the_split_of_its_song(self):
        songs = {entry["file"]: entry for entry in self.manifest["songs"]}
        self.assertEqual(songs["song1 remix.mod"]["cluster"], songs["song1.mod"]["cluster"])
        self.assertEqual(songs["song1 remix.mod"]["split"], songs["song1.mod"]["split"])
        self.assertEqual(self.summary["songs"]["clusters"], 7)
        splits = self.summary["songs"]["splits"]
        self.assertGreaterEqual(splits["test"], 1)
        self.assertGreaterEqual(splits["validation"], 1)
        self.assertEqual(sum(splits.values()), 8)
        self.assertEqual(self.summary["held_out"]["also_in_training"], 0)
        for split in dataset.SPLITS:
            expected = {entry["id"] for entry in self.manifest["songs"] if entry["split"] == split}
            self.assertEqual({record["song"] for record in records(self.output, split)}, expected)

    def test_copies_are_found_whatever_the_length_of_the_windows(self):
        for rows in (8, 16, 64):
            summary = dataset.build([self.sources], self.folder / f"rows-{rows}", rows=rows, variants=1)
            self.assertEqual(summary["songs"]["clusters"], 7, rows)

    def test_a_window_held_out_and_trained_on_is_counted(self):
        """What `also_in_training` is for: without clusters, a song and its copy can land on both sides."""
        folder = self.folder / "leak"
        folder.mkdir()
        song = tune(1)
        (folder / "a.mod").write_bytes(formats.encode(song))
        song.orders = [1, 0, 1, 0]
        (folder / "b.mod").write_bytes(formats.encode(song))
        (folder / "c.mod").write_bytes(formats.encode(tune(3)))
        with patch.object(dataset, "_clusters", lambda skeletons: list(range(len(skeletons)))):
            leaks = [dataset.build([folder], self.folder / f"leak-{seed}", test_percent=34, validation_percent=0,
                                   seed=seed)["held_out"]["also_in_training"] for seed in range(6)]
        self.assertGreater(max(leaks), 0)
        self.assertEqual(dataset.build([folder], self.folder / "no-leak", test_percent=34)["songs"]["clusters"], 2)

    def test_many_files_of_one_song_are_one_cluster(self):
        many = [{b"a", b"b", b"c"} for _ in range(dataset.COMMONPLACE + 5)]
        self.assertEqual(set(dataset._clusters([*many, {b"x", b"y", b"z"}])), {0, len(many)})

    def test_examples_are_phrase_text_without_names(self):
        record = records(self.output, "train")[0]
        self.assertEqual(set(record), {"id", "song", "format", "channels", "rows", "prompt", "completion"})
        self.assertTrue(record["prompt"].startswith("mod 4ch\n"))
        self.assertTrue(record["completion"].endswith("end\n"))
        blocks = record["completion"][:-len("end\n")].strip("\n").split("\nch")
        for index, block in enumerate(blocks):
            phrases.parse_block(block if index == 0 else "ch" + block)
        everything = "".join((self.output / f"{split}.jsonl").read_text(encoding="utf-8") for split in dataset.SPLITS)
        for private in ("Secret Title", "private name", "song1", ".mod"):
            self.assertNotIn(private, everything)

    def test_the_summary_names_no_file_and_holds_no_note(self):
        text = (self.output / "summary.json").read_text(encoding="utf-8")
        for private in ("song1", ".mod", "C-4", "lead1", "sha256"):
            self.assertNotIn(private, text)
        self.assertIn("song1.mod", (self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(self.summary["notes"]["tuned_share"], 1.0)
        tokens = self.summary["examples"]["estimated_tokens"]
        self.assertLess(tokens["low"], tokens["high"])

    def test_the_same_sources_give_the_same_files(self):
        again = self.folder / "again"
        dataset.build([self.sources], again, test_percent=15, validation_percent=15)
        for split in dataset.SPLITS:
            self.assertEqual((again / f"{split}.jsonl").read_bytes(), (self.output / f"{split}.jsonl").read_bytes())
        other = self.folder / "other-seed"
        dataset.build([self.sources], other, test_percent=15, validation_percent=15, seed=1)
        self.assertNotEqual((other / "train.jsonl").read_bytes(), (self.output / "train.jsonl").read_bytes())


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.source = self.folder / "one.mod"
        self.source.write_bytes(formats.encode(tune(1)))

    def test_an_unrelated_folder_is_never_overwritten(self):
        target = self.folder / "documents"
        target.mkdir()
        (target / "keep.txt").write_text("mine", encoding="utf-8")
        with self.assertRaises(ValidationError) as caught:
            dataset.build([self.source], target, overwrite=True)
        self.assertEqual(caught.exception.code, "DATASET_OUTPUT")
        self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "mine")

    def test_a_dataset_is_rebuilt_only_when_asked(self):
        target = self.folder / "dataset"
        first = dataset.build([self.source], target)
        self.assertEqual(first["songs"]["splits"], {"train": 1, "validation": 0, "test": 0})   # one song: no hold-out
        with self.assertRaises(ValidationError) as caught:
            dataset.build([self.source], target)
        self.assertEqual(caught.exception.code, "DATASET_OUTPUT")
        dataset.build([self.source], target, overwrite=True, rows=64)
        self.assertEqual(json.loads((target / "summary.json").read_text(encoding="utf-8"))["options"]["rows"], 64)

    def test_an_interrupted_build_can_be_started_again(self):
        target = self.folder / "dataset"
        target.mkdir()
        (target / "examples.tmp").write_text("half a line", encoding="utf-8")
        with self.assertRaises(ValidationError) as caught:
            dataset.build([self.source], target)
        self.assertIn("--overwrite", str(caught.exception))
        dataset.build([self.source], target, overwrite=True)
        self.assertFalse((target / "examples.tmp").exists())

    def test_bad_inputs_and_options_are_refused_before_anything_is_written(self):
        target = self.folder / "nothing"
        for arguments, code in ((([self.folder / "missing"], target), "DATASET_INPUT"),
                                (([self.source], target, 2), "DATASET_OPTION")):
            with self.assertRaises(ValidationError) as caught:
                dataset.build(*arguments)
            self.assertEqual(caught.exception.code, code)
        self.assertFalse(target.exists())
        empty = self.folder / "empty"
        empty.mkdir()
        with self.assertRaises(ValidationError) as caught:
            dataset.build([empty], target)
        self.assertEqual(caught.exception.code, "DATASET_INPUT")

    def test_the_cli_builds_from_the_published_demos(self):
        target = self.folder / "demos"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["dataset", "build", str(ROOT / "docs/listen/media"), "--output", str(target),
                             "--rows", "64", "--variants", "1"])
        self.assertEqual(code, 0, err.getvalue())
        result = json.loads(out.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["modules"]["formats"], {"xm": 1, "mod": 2})
        self.assertEqual(result["songs"]["splits"], {"train": 1, "validation": 1, "test": 1})
        self.assertEqual(result["examples"]["total"], result["windows"]["kept"])
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(cli.main(["dataset", "build", str(ROOT / "docs/listen/media"), "--output", str(target)]), 2)
        self.assertIn("DATASET_OUTPUT", err.getvalue())


if __name__ == "__main__":
    unittest.main()
