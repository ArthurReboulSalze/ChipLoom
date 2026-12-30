"""A song written along a plan, with a stand-in for the model: what the program copies, moves and leaves silent,
what it asks the model, which answer it keeps, and the patterns and orders of the project. No model and no graphics
card needed."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from tracker4agents import plans, project
from tracker4agents.model import validate

ROOT = Path(__file__).resolve().parents[1]
NOTES = ["C-4", "D-4", "E-4", "F-4", "G-4", "A-4", "B-4"]
PLAN = {"schema": plans.SCHEMA, "id": "P00001", "format": "mod", "channels": 4, "orders": 8, "rows": 64,
        "patterns": [0, 1, 2, 3, 4, 2, 2, 3], "roles": ["kick", "bass", "chord", "lead"],
        "grid": [[1, 1, 1, 1, 2, 1, 1, 1], [0, 1, 1, 2, 2, 1, 1, 2], [0, 0, 1, 1, 1, 1, 1, 1], [0, 0, 1, 2, 3, 1, 1, 2]],
        "phrases": [[{"kind": "new"}, {"kind": "like", "from": 1}],
                    [{"kind": "new"}, {"kind": "moved", "from": 1, "semitones": 5}],
                    [{"kind": "new"}],
                    [{"kind": "new"}, {"kind": "rhythm", "from": 1}, {"kind": "new"}]]}

# The same plan with the notes each phrase starts in every bar of 16 rows.
BUSY = copy.deepcopy(PLAN)
for _origins, _bars in zip(BUSY["phrases"], ([[2, 2, 1, 1], [3, 3, 3, 3]], [[1, 0, 0, 0], [1, 0, 0, 0]], [[2, 3, 0, 1]],
                                             [[1, 1, 1, 1], [1, 1, 1, 1], [6, 6, 0, 0]])):
    for _origin, _notes in zip(_origins, _bars):
        _origin["notes"] = _notes
WIDE = [f"{name}{octave}" for octave in (3, 4, 5) for name in ("C-", "D-", "E-", "F-", "G-", "A-", "B-")]


def load_write():
    spec = importlib.util.spec_from_file_location("training_write", ROOT / "training" / "write.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StandIn:
    """Writes two notes under the header it is given, different at every call unless `same` is set. With `busy`,
    the answers of one call start one note, two notes and so on."""
    same = False
    busy = False

    def __init__(self, *_):
        self.prompts: list[str] = []
        self.torch = types.SimpleNamespace(manual_seed=lambda seed: None)
        StandIn.last = self

    def generate(self, prompt, count, max_new_tokens, temperature, top_p):
        self.prompts.append(prompt)
        turn = 1 if self.same else len(self.prompts)
        label = prompt.rstrip("\n").rsplit("\n", 1)[1].split()[1]
        first = int(re.findall(r"now rows (\d+)-", prompt)[-1])
        if self.busy:
            return ["\n".join(f"{first + 2 * step:02d} {WIDE[(turn + step) % 21]}" + ("" if step else f" {label}")
                              for step in range(size)) for size in range(1, count + 1)], 10
        answer = (f"{first + turn % 4:02d} {NOTES[turn % 7]} {label}\n"
                  f"{first + 8 + turn % 16:02d} {NOTES[(turn + 2) % 7]}")
        return [answer] * count, 10


class WriteAlongAPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.write = load_write()
        cls.folder = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.folder, True)
        cls.reserve = cls.folder / "plans.jsonl"
        cls.reserve.write_text(json.dumps(PLAN) + "\n", encoding="utf-8")
        cls.busy = cls.folder / "busy.jsonl"
        cls.busy.write_text(json.dumps(BUSY) + "\n", encoding="utf-8")

    def setUp(self):
        StandIn.same = StandIn.busy = False

    def run_write(self, name: str, *options: str) -> dict:
        output = self.folder / name
        arguments = ["write.py", "--model", str(self.folder / "base"), "--output", str(output), *options]
        with patch.object(self.write, "PhraseModel", StandIn), patch.object(sys, "argv", arguments), \
                patch.dict(os.environ, {"CHIPLOOM_HOME": str(self.folder / "home")}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.write.main(), 0)
        return json.loads((output / "summary.json").read_text(encoding="utf-8"))

    def test_the_program_copies_and_moves_and_the_model_writes_what_is_new(self):
        StandIn.same = False
        summary = self.run_write("planned", "--plans", str(self.reserve))
        self.assertEqual((summary["patterns"], summary["orders"]), (5, 8))
        counts = {key: summary[key] for key in ("written_by_the_model", "copied", "moved", "silent", "channel_windows")}
        self.assertEqual(counts, {"written_by_the_model": 14, "copied": 14, "moved": 2, "silent": 10,
                                  "channel_windows": 40})
        self.assertEqual(summary["plan"]["id"], "P00001")
        self.assertEqual(summary["plan"]["plan_row_of_each_channel"], [1, 2, 3, 4])
        self.assertEqual(summary["plan"]["followed"], 1.0)
        self.assertEqual(summary["known_phrases_kept"], 0)
        module = project.from_dict(json.loads((self.folder / "planned" / "planned.project.json").read_text("utf-8")))
        validate(module)
        self.assertEqual(module.orders, [0, 1, 2, 3, 4, 2, 2, 3])
        self.assertEqual(len(module.patterns), 5)
        self.assertEqual(len(StandIn.last.prompts), 14)       # one call per window of a phrase the model writes
        drums = [prompt for prompt in StandIn.last.prompts if prompt.endswith("ch1: kick1 snare1 hat1\n")]
        self.assertTrue(drums[0].startswith("mod 4ch\nstart\nnow rows 0-31 "))
        # The variation of the first drum phrase is asked with the window of that phrase as the window before.
        self.assertTrue(drums[2].startswith("mod 4ch\nbefore rows 0-31 of 64 speed 6 bpm 125\nch1: kick1\n"), drums[2])
        self.assertIn("ch2:\nch3:\nch4:\nnow rows 0-31 ", drums[2])
        self.assertIn("plan P00001: 8 orders, 5 patterns", (self.folder / "planned" / "planned.plan.txt").read_text("utf-8"))

    def test_a_model_that_repeats_itself_is_asked_twice_and_counted(self):
        StandIn.same = True
        summary = self.run_write("repeats", "--plans", str(self.reserve))
        self.assertGreater(summary["known_phrases_kept"], 0)
        self.assertLess(summary["plan"]["followed"], 1.0)
        self.assertGreater(summary["asked_without_the_channel_before"], 0)
        prompts = StandIn.last.prompts
        self.assertGreater(len(prompts), 14)
        # The second time, the channel that repeats itself is silent in the window before; the rest is the same.
        again = [(one, two) for one, two in zip(prompts, prompts[1:])
                 if one.endswith("ch4: lead1\n") and two.endswith("ch4: lead1\n")
                 and "ch4: lead1\n" in one.split("now rows")[0] and "ch4:\nnow rows" in two]
        self.assertTrue(again)
        one, two = again[0]
        self.assertEqual(one.split("now rows")[1], two.split("now rows")[1])
        self.assertEqual(one.split("ch4:")[0], two.split("ch4:")[0])

    def test_the_answer_kept_starts_the_notes_the_plan_asks_and_an_empty_window_stays_silent(self):
        StandIn.busy = True
        summary = self.run_write("busy", "--plans", str(self.busy))
        counts = {key: summary[key] for key in ("written_by_the_model", "copied", "moved", "silent", "channel_windows")}
        self.assertEqual(counts, {"written_by_the_model": 12, "copied": 14, "moved": 2, "silent": 12,
                                  "channel_windows": 40})
        # Six answers of one to six notes: every phrase gets its notes, but the one asked for twelve.
        self.assertEqual((summary["notes_asked"], summary["notes_written"]), (45, 39))
        self.assertEqual((summary["far_from_the_notes_asked"], summary["known_phrases_kept"]), (0, 0))
        self.assertEqual(len(StandIn.last.prompts), 12)
        self.assertEqual(summary["plan"]["followed"], 1.0)
        self.assertEqual(summary["plan"]["notes_asked_at_each_order"][:3], [6, 7, 17])
        self.assertEqual(summary["plan"]["notes_written_at_each_order"][:3], [6, 7, 17])
        text = (self.folder / "busy" / "busy.plan.txt").read_text("utf-8")
        self.assertIn("notes asked            6   7  17", text)

    def test_without_a_plan_every_channel_is_written_pattern_after_pattern(self):
        StandIn.same = False
        summary = self.run_write("plain", "--patterns", "2")
        self.assertEqual((summary["patterns"], summary["orders"], summary["plan"]), (2, 2, None))
        self.assertEqual((summary["written_by_the_model"], summary["copied"], summary["channel_windows"]), (16, 0, 16))
        self.assertIn("\nbefore rows 0-31 of 64 ", StandIn.last.prompts[4])

    def test_a_plan_is_drawn_among_those_that_fit(self):
        reserve = [PLAN, PLAN | {"id": "P00002", "channels": 8}, PLAN | {"id": "P00003", "orders": 40},
                   PLAN | {"id": "P00004", "rows": 32}, PLAN | {"id": "P00005"}]
        drawn = {self.write.draw_plan(reserve, 4, 64, 8, 24, seed, None)["id"] for seed in range(40)}
        self.assertEqual(drawn, {"P00001", "P00005"})
        self.assertEqual(self.write.draw_plan(reserve, 4, 64, 8, 24, 0, "P00003")["id"], "P00003")
        for arguments in ((4, 64, 8, 24, 0, "P00002"), (6, 64, 8, 24, 0, None)):
            with self.assertRaises(ValueError):
                self.write.draw_plan(reserve, *arguments)

    def test_a_moved_phrase_keeps_its_rows_and_everything_but_its_notes(self):
        self.assertEqual(self.write.moved("00 C-4 bass1 v30\n04 A10\n08 B-9", 2), "00 D-4 bass1 v30\n04 A10\n08 C#9")
        self.assertEqual(self.write.moved("", 3), "")

    def test_answers_are_sorted_and_the_closest_to_the_notes_asked_is_kept(self):
        header, old, new = "ch4: lead1", "00 C-4 lead1\n04 E-4", "00 C-4 lead1\n04 G-4"
        long = new + "\n08 C-5\n12 E-5"
        known = {self.write.played(old)}
        self.assertEqual(self.write.sort_answers([old, "04 310", new, "", long, old + " v20", "40 C-4 lead1"],
                                                 header, 0, 31, known), ([new, long], [old, old + " v20"], 3))
        self.assertEqual(self.write.closest([new, long], None), new)
        self.assertEqual(self.write.closest([new, long], 4), long)
        self.assertEqual(self.write.closest([new, long], 3), new)        # the first drawn among equals
        self.assertEqual(self.write.closest([], 3), "")
        self.assertEqual([self.write.far(written, 4) for written in (1, 2, 8, 9)], [True, False, False, True])
        self.assertFalse(self.write.far(1, None))

    def test_a_window_is_shown_with_a_channel_silent(self):
        window = "ch1: kick1\n00 C-4 kick1\nch2:\nch3: chord1\n00 E-4 chord1\n08 G-4\n"
        self.assertEqual(self.write.without(window, 0), "ch1:\nch2:\nch3: chord1\n00 E-4 chord1\n08 G-4\n")
        self.assertEqual(self.write.without(window, 2), "ch1: kick1\n00 C-4 kick1\nch2:\nch3:\n")
        self.assertEqual(self.write.without(window, 1), window)


if __name__ == "__main__":
    unittest.main()
