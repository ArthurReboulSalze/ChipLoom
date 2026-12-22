"""The parts of the training scripts that need no model: batches under a token budget, loss labels, answer checks.

The scripts live outside the core (`training/`) and import PyTorch only inside `main`, so these run everywhere.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import random
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"training_{name}", ROOT / "training" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WordTokenizer:
    """One token per word, as a stand-in for the tokenizer of the base model."""
    eos_token_id = 0

    def __call__(self, texts, add_special_tokens=False):
        return {"input_ids": [[len(word) for word in text.split()] for text in texts]}


class TrainToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.train = load("train")
        cls.checkpoint = load("checkpoint")

    def test_batches_stay_under_the_budget_and_hold_every_example_once(self):
        source = random.Random(1)
        examples = [([1] * source.randint(50, 900), []) for _ in range(300)]
        for generator in (None, random.Random(2)):
            groups = self.train.batches(examples, 2000, generator)
            self.assertEqual(sorted(index for group in groups for index in group), list(range(300)))
            for group in groups:
                self.assertLessEqual(len(group) * max(len(examples[index][0]) for index in group), 2000)
        alone = self.train.batches([([1] * 5000, [])], 2000, None)
        self.assertEqual(alone, [[0]])                        # an example over the budget is a batch of its own
        self.assertNotEqual(self.train.batches(examples, 2000, random.Random(2)),
                            self.train.batches(examples, 2000, random.Random(3)))

    def test_only_the_completion_is_counted_and_long_examples_are_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "train.jsonl"
            path.write_text("\n".join(json.dumps(item) for item in (
                {"prompt": "aa bbb", "completion": "c dddd end"},
                {"prompt": "one two three four", "completion": "five six seven"})) + "\n", encoding="utf-8")
            examples, left_out = self.train.read_examples(path, WordTokenizer(), 6, "completion")
            self.assertEqual(left_out, 1)                     # 4 + 3 words and the end token: over 6
            ids, labels = examples[0]
            self.assertEqual(list(ids), [2, 3, 1, 4, 3, 0])
            self.assertEqual(list(labels), [self.train.IGNORE, self.train.IGNORE, 1, 4, 3, 0])
            everything, _ = self.train.read_examples(path, WordTokenizer(), 6, "all")
            self.assertEqual(everything[0][1], ids)


    def test_a_pass_over_the_data_is_the_same_when_the_run_is_resumed(self):
        source = random.Random(1)
        examples = [([1] * source.randint(50, 900), []) for _ in range(300)]
        first = self.train.epoch_batches(examples, 2000, 7, 0)
        self.assertEqual(first, self.train.epoch_batches(examples, 2000, 7, 0))
        self.assertNotEqual(first, self.train.epoch_batches(examples, 2000, 7, 1))
        sizes = [len(batch) * max(len(examples[index][0]) for index in batch) for batch in first]
        self.assertEqual(sizes[0], max(sizes))                # too little memory shows at the first step
        self.assertEqual(sorted(index for batch in first for index in batch), list(range(300)))

    def test_evaluation_examples_are_spread_over_the_songs(self):
        songs = [f"S{index // 40}" for index in range(400)]   # ten songs, one after the other
        self.assertEqual(len(set(self.train.spread(songs, 20))), 10)
        self.assertEqual(self.train.spread(songs, 0), songs)
        self.assertEqual(self.train.spread(songs, 1000), songs)

    def test_a_state_is_replaced_whole_and_found_after_a_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            self.assertIsNone(self.checkpoint.find(run))
            for step in (1, 2):
                self.checkpoint.write_folder(run / "last", lambda place: self.checkpoint.describe(
                    place, {"steps": 9}, "data", {"step": step}))
            self.assertEqual([item.name for item in run.iterdir()], ["last"])
            self.assertEqual(self.checkpoint.read(self.checkpoint.find(run))["progress"], {"step": 2})
            (run / "last.new").mkdir()                        # the power went out while the next one was written
            self.assertEqual(self.checkpoint.find(run).name, "last")
            (run / "last").rename(run / "last.old")           # ... or between the two renames
            self.assertEqual(self.checkpoint.find(run).name, "last.old")
            self.checkpoint.describe(run / "last.new", {}, "data", {"step": 3})
            self.assertEqual(self.checkpoint.read(self.checkpoint.find(run))["progress"], {"step": 3})

    def test_the_options_of_a_run_are_kept_and_others_refused(self):
        defaults = dict.fromkeys(self.checkpoint.FIXED, 0)
        saved = {**defaults, "steps": 900, "rank": 16}
        kept, refused = self.checkpoint.settle(defaults, defaults, saved)
        self.assertEqual((kept, refused), (saved, []))
        self.assertEqual(self.checkpoint.settle({**defaults, "rank": 8}, defaults, saved)[1], ["rank"])


class SampleToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sample = load("sample")

    def test_the_last_channel_is_split_from_the_ones_before(self):
        completion = "ch2: bass1\n32 E-2 bass1\nch1: kick1 snare1\n32 C-4 kick1\n36 C-4 snare1\nend\n"
        before, header, lines = self.sample.last_channel(completion)
        self.assertEqual(before, "ch2: bass1\n32 E-2 bass1\n")
        self.assertEqual(header, "ch1: kick1 snare1")
        self.assertEqual(lines, "32 C-4 kick1\n36 C-4 snare1\n")
        self.assertEqual(self.sample.written_block("32 C-4 kick1\n36 C-4 snare1\nend\nch3:\n40 C-4"),
                         "32 C-4 kick1\n36 C-4 snare1")
        self.assertEqual(self.sample.written_block("32 C-4 kick1\nch3: lead1\n33 C-4 lead1"), "32 C-4 kick1")
        self.assertEqual(self.sample.written_block("32 C-4 kick1\nch"), "32 C-4 kick1")   # writing stopped there

    def test_an_answer_is_checked_for_format_rows_and_instruments(self):
        header = "ch1: kick1 snare1"
        good = self.sample.check(header, "32 C-4 kick1\n36 C-4 snare1\n38 C20", 32, 63)
        self.assertEqual(good, {"parses": True, "rows": True, "instruments": True, "events": 3, "notes": 2})
        self.assertFalse(self.sample.check(header, "32 C-4 kick1\n64 C-4 kick1", 32, 63)["rows"])       # past the window
        self.assertFalse(self.sample.check(header, "36 C-4 kick1\n32 C-4 kick1", 32, 63)["rows"])       # going back
        self.assertFalse(self.sample.check(header, "32 C-4 hat1", 32, 63)["instruments"])               # not given
        self.assertFalse(self.sample.check(header, "32 C-4 kick1\nthe drums go here", 32, 63)["parses"])
        self.assertEqual(self.sample.check(header, "", 32, 63)["events"], 0)


class WriteToolsTests(unittest.TestCase):
    def test_an_empty_answer_never_hides_a_written_one(self):
        first_valid = load("write").first_valid
        header, good = "ch1: kick1 snare1", "00 C-4 kick1\n04 C-4 snare1"
        self.assertEqual(first_valid(["", good, "08 C-4 kick1"], header, 0, 31), (good, 1))
        self.assertEqual(first_valid(["the drums", "40 C-4 kick1", good], header, 0, 31), (good, 2))
        self.assertEqual(first_valid(["", "", ""], header, 0, 31), ("", 3))


    def test_a_recited_phrase_is_recognized_under_another_label_and_other_effects(self):
        melody = load("write").melody
        notes = ["C-5", "D-5", "E-5", "G-5", "E-5", "D-5", "C-5", "D-5"]
        song = "\n".join(f"{32 + 2 * index} {note} lead2 v30 A04" for index, note in enumerate(notes))
        written = "\n".join(f"{2 * index:02d} {note}" + (" lead1" if index == 0 else "") for index, note in enumerate(notes))
        self.assertEqual(melody(song, 32), melody(written, 0))
        self.assertNotEqual(melody(song, 32), melody(written.replace("G-5", "A-5"), 0))
        self.assertNotEqual(melody(song, 32), melody(written.replace("lead1", "bass1"), 0))
        beat = "\n".join(f"{4 * index:02d} C-4 kick1" for index in range(8))
        self.assertIsNone(melody(beat, 0))                    # everyone's kick: says nothing about copying
        self.assertIsNone(melody("", 0))


class ModelToolsTests(unittest.TestCase):
    def test_a_compact_vocabulary_keeps_the_ignored_labels_and_counts_unknown_tokens(self):
        models = load("models")
        examples = [([500, 7, 9], [-100, 7, 9]), ([7, 1234], [-100, 1234])]
        unknown = models.compact(examples, {7: 1, 9: 2, 500: 3}, -100)
        self.assertEqual(unknown, 1)
        self.assertEqual([(list(ids), list(labels)) for ids, labels in examples],
                         [([3, 1, 2], [-100, 1, 2]), ([1, models.UNKNOWN], [-100, models.UNKNOWN])])


if __name__ == "__main__":
    unittest.main()
