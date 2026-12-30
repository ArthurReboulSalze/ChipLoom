"""The plan of a song: phrase numbers per channel and order, where a phrase comes from, and how a plan is followed."""
from __future__ import annotations

import math
import random
import unittest

from tracker4agents import phrases, plans
from tracker4agents.model import Module, Pattern, Sample, cell


def looped(frames: int) -> Sample:
    return Sample("", tuple(round(100 * math.sin(2 * math.pi * index / frames)) for index in range(frames)), 64, 0, 0,
                  frames)


def noise(frames: int = 400) -> Sample:
    source = random.Random(frames)
    return Sample("", (0, 0) + tuple(source.randint(-100, 100) for _ in range(frames - 2)), 64)


def pattern(*channels: tuple) -> Pattern:
    """A pattern from, for each channel, pairs of (row, note); slot 2 is the drum of channel 2."""
    result = Pattern()
    for channel, notes in enumerate(channels):
        for row, note in notes:
            result.put(row, channel, cell(note, 2 if channel == 1 else 1))
    return result


def built() -> Module:
    """Five orders over four patterns: a lead that is moved, played again, varied and renewed, a drum that keeps
    its rhythm with other notes, a channel that plays once and a channel that never plays."""
    drum = tuple((row, "A-2") for row in range(0, 64, 8))
    other = tuple((row, "C-3" if row % 16 else "D-3") for row in range(0, 64, 8))
    first = pattern(((0, "C-2"), (4, "E-2"), (8, "G-2"), (12, "C-3")), drum)
    moved = pattern(((0, "D-2"), (4, "F#2"), (8, "A-2"), (12, "D-3")), drum, ((0, "C-2"),))
    like = pattern(((0, "C-2"), (4, "E-2"), (8, "G-2"), (12, "D-3")), other)
    new = pattern(((2, "C-2"), (6, "E-2"), (34, "G-2")))
    return Module("Plan", [looped(32), noise()], [first, moved, like, new], [0, 1, 0, 2, 3])


class PlanTests(unittest.TestCase):
    def test_a_plan_numbers_the_phrases_of_each_channel_and_says_where_they_come_from(self):
        plan = plans.plan(phrases.song(built()))
        self.assertEqual(plan["grid"], [[1, 2, 1, 3, 4], [1, 1, 1, 2, 0], [0, 1, 0, 0, 0], [0, 0, 0, 0, 0]])
        early = {"notes": [4, 0, 0, 0]}
        self.assertEqual(plan["phrases"][0], [{"kind": "new"} | early, {"kind": "moved", "from": 1, "semitones": 2} | early,
                                              {"kind": "like", "from": 1} | early, {"kind": "new", "notes": [2, 0, 1, 0]}])
        steady = {"notes": [2, 2, 2, 2]}
        self.assertEqual(plan["phrases"][1], [{"kind": "new"} | steady, {"kind": "rhythm", "from": 1} | steady])
        self.assertEqual(plan["patterns"], [0, 1, 0, 2, 3])
        self.assertEqual((plan["channels"], plan["orders"], plan["rows"]), (4, 5, 64))
        self.assertEqual(plan["roles"][0], "lead")
        self.assertIn(plan["roles"][1], plans.FAMILIES[0])
        self.assertIsNone(plan["roles"][3])
        self.assertEqual(plans.counts(plan), {"rest": 10, "again": 3, "new": 4, "moved": 1, "like": 1, "rhythm": 1})

    def test_a_phrase_keeps_the_notes_of_each_bar_and_the_plan_the_notes_of_each_order(self):
        plan = plans.plan(phrases.song(built()))
        new = plan["phrases"][0][3]
        self.assertEqual([plans.notes_in(new, first, last) for first, last in ((0, 31), (32, 63), (0, 63), (16, 31))],
                         [2, 1, 3, 0])
        self.assertIsNone(plans.notes_in({"kind": "new"}, 0, 31))        # a plan read before phrases kept their notes
        self.assertEqual(plans.energy(plan), [12, 13, 12, 12, 3])

    def test_a_plan_holds_numbers_only(self):
        module = built()
        module.title = "A title to keep out"
        plan = plans.plan(phrases.song(module))
        self.assertNotIn("title", str(plan))
        self.assertFalse(any(note in str(plan) for note in ("C-2", "F#2")))

    def test_the_grid_reads_as_text(self):
        lines = plans.text(plans.plan(phrases.song(built()))).split("\n")
        self.assertEqual(lines[0].split(), ["ch1", "lead", "1", "2m", "1", "3l", "4"])
        self.assertEqual(lines[1].split()[2:], ["1", "1", "1", "2r", "-"])
        self.assertEqual(lines[3].split(), ["ch4", "-", "-", "-", "-", "-", "-"])

    def test_a_written_song_follows_a_plan_whatever_its_phrase_numbers(self):
        self.assertEqual(plans.followed([[5, 7, 5, 0]], [[1, 2, 1, 0]]), 1.0)
        self.assertEqual(plans.followed([[1, 2, 1, 3]], [[1, 2, 1, 1]]), 0.75)      # the new phrase is the first again
        self.assertEqual(plans.followed([[1, 0], [1, 1]], [[1, 1], [1, 1]]), 0.75)  # a channel plays where it should rest

    def test_the_rows_of_a_plan_go_to_the_channels_of_their_family_then_by_steadiness(self):
        layout = [["kick", "snare", "hat"], ["bass"], ["chord"], ["lead"]]
        plan = {"channels": 4, "roles": ["lead", "kick", "bass", "lead"],
                "grid": [[1, 1, 1, 2], [1, 1, 1, 1], [1, 2, 1, 2], [1, 2, 3, 4]]}
        self.assertEqual(plans.assign(plan, layout), [1, 2, 0, 3])      # the steadier lead holds the chords
        plan["roles"] = [None, None, None, None]
        self.assertEqual(plans.assign(plan, layout), [1, 0, 2, 3])      # steadiest row to the drums, and so on
        with self.assertRaises(ValueError):
            plans.assign(plan, layout[:3])

    def test_equal_columns_are_one_pattern_played_again(self):
        patterns, orders = plans.columns([[1, 1, 2, 1], [0, 0, 1, 0]])
        self.assertEqual(patterns, [(1, 0), (2, 1)])
        self.assertEqual(orders, [0, 0, 1, 0])


if __name__ == "__main__":
    unittest.main()
