"""Phrase text: roles for sample slots, heard pitches for written notes, one readable block per channel."""
from __future__ import annotations

import math
import random
import unittest

from tracker4agents import phrases, xm
from tracker4agents.model import Module, Pattern, Sample, ValidationError, cell, validate


def cycle(frames: int, cycles: int = 1) -> tuple[int, ...]:
    return tuple(round(100 * math.sin(2 * math.pi * cycles * index / frames)) for index in range(frames))


def looped(frames: int, cycles: int = 1, name: str = "") -> Sample:
    return Sample(name, cycle(frames, cycles), 64, 0, 0, frames)


def noise(frames: int = 400, name: str = "") -> Sample:
    source = random.Random(frames)
    return Sample(name, (0, 0) + tuple(source.randint(-100, 100) for _ in range(frames - 2)), 64)


def lead_and_drum() -> Module:
    """Slot 1: a 32-frame cycle (C when C-2 is written); slot 2: a noise hit. Two patterns, played 0 1 0."""
    first, second = Pattern(), Pattern()
    for row, note in ((0, "C-2"), (4, "E-2"), (8, "G-2"), (12, "C-3"), (16, "G-2"), (20, "E-2")):
        first.put(row, 0, cell(note, 1))
    first.put(24, 0, cell("C-2", 0, "037"))          # no sample number: the lead again, volume kept
    first.put(25, 0, cell(None, 0, "037"))
    first.put(32, 0, cell("D-2", 0))                 # first note of the second window, written without a number
    for row in range(0, 64, 4):
        first.put(row, 1, cell("A-2", 2))
    first.put(62, 1, cell("C-3", 2, "C20"))
    first.put(63, 3, cell(None, 0, "D00"))           # a break alone in its cell
    first.put(2, 3, cell(None, 0, "E01"))            # the Amiga filter
    second.put(0, 0, cell("A-2", 1))
    second.put(0, 1, cell("A-2", 2))
    return Module("Phrases", [looped(32), noise()], [first, second], [0, 1, 0])


class PitchAndRoleTests(unittest.TestCase):
    def test_roles_replace_slots_and_drums_are_anchored_on_their_usual_note(self):
        song = phrases.song(lead_and_drum())
        self.assertEqual(song.tuning[1]["mode"], "tuned")
        self.assertEqual(song.tuning[2]["mode"], "anchored")
        window = phrases.windows(song)[0]
        labels = phrases.Labels(song.roles)
        lead = phrases.block_text(0, window.channels[0], labels).split("\n")
        self.assertEqual(lead[0], "ch1: lead1")
        self.assertEqual(lead[1:5], ["00 C-4 lead1", "04 E-4 lead1", "08 G-4 lead1", "12 C-5 lead1"])
        self.assertEqual(lead[-2:], ["24 C-4 037", "25 037"])        # no label: the cell named no sample
        drum = phrases.block_text(1, window.channels[1], labels).split("\n")
        self.assertRegex(drum[0], r"^ch2: (hat|snare|perc|tom|cymbal|kick)1$")
        self.assertTrue(drum[1].startswith("00 C-4 "))                # written A-2 every time: its usual note
        later = phrases.block_text(1, phrases.windows(song)[1].channels[1], labels).split("\n")
        self.assertTrue(later[-1].startswith("62 D#4 "), later[-1])   # three semitones above the usual note
        self.assertTrue(later[-1].endswith(" C20"))

    def test_the_first_note_of_a_block_names_its_instrument(self):
        song = phrases.song(lead_and_drum())
        second = phrases.windows(song)[1]
        block = phrases.block_text(0, second.channels[0], phrases.Labels(song.roles))
        self.assertEqual(block, "ch1: lead1\n32 D-4 lead1")

    def test_flow_and_filter_effects_are_left_out(self):
        song = phrases.song(lead_and_drum())
        self.assertEqual(song.measures["effects_dropped"], 4)         # D00 and E01, pattern 0 is played twice
        for window in phrases.windows(song):
            self.assertEqual(window.channels[3], [])

    def test_the_common_detune_is_removed_before_rounding_to_notes(self):
        """Two cycles 82 cents apart, 37 above and 45 below C: each alone rounds to C, together they are a
        semitone apart."""
        pattern = Pattern()
        for row in range(0, 32, 4):
            pattern.put(row, 0, cell("C-2", 1))
            pattern.put(row, 1, cell("C-2", 2))
        module = Module("Detune", [looped(62, 2), looped(130, 4)], [pattern], [0])
        song = phrases.song(module)
        window = phrases.windows(song)[0]
        high = {event.note for event in window.channels[0]}
        low = {event.note for event in window.channels[1]}
        self.assertEqual((len(high), len(low)), (1, 1))
        self.assertEqual(high.pop() - low.pop(), 1)
        self.assertEqual(song.measures["between_notes"], 0)

    def test_a_copy_with_other_samples_and_another_key_has_the_same_skeleton(self):
        def version(transpose: int, frames: int) -> Module:
            pattern = Pattern()
            notes = ["C-2", "D-2", "E-2", "G-2", "A-2", "G-2", "E-2", "D-2"] * 2
            for index, note in enumerate(notes):
                moved = phrases.note_name(phrases.note_number(note[:2] + "4") + transpose)
                pattern.put(index * 2, 0, cell(moved[:2] + "2", 1))
            return Module("Copy", [looped(frames)], [pattern], [0])

        first = phrases.skeleton(phrases.windows(phrases.song(version(0, 32)))[0])
        second = phrases.skeleton(phrases.windows(phrases.song(version(2, 64)))[0])
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertIsNone(phrases.skeleton(phrases.windows(phrases.song(lead_and_drum()))[2]))   # two notes

    def test_a_drum_between_the_notes_does_not_hide_a_transposed_copy(self):
        def window(shift: int) -> phrases.Window:
            events = [phrases.Event(row, 60 if row % 4 else 40 + shift + row, 1 if row % 4 else 2, True)
                      for row in range(0, 32, 2)]
            return phrases.Window(0, 0, 31, 32, 64, 6, 125, [events])

        self.assertIsNotNone(phrases.skeleton(window(0)))
        self.assertEqual(phrases.skeleton(window(0)), phrases.skeleton(window(5)))


class TextTests(unittest.TestCase):
    def xm_song(self) -> Module:
        module = xm.blank("Phrases XM", channels=2, patterns=1, rows=48, speed=4, bpm=140)
        module.samples[0] = looped(32)
        pattern = module.patterns[0]
        pattern.put(0, 0, cell("C-4", 1, "000", "xm", 0x40))
        pattern.put(4, 0, cell("===", 0, "000", "xm"))
        pattern.put(8, 0, cell("E-4", 1, "H02", "xm"))
        pattern.put(9, 0, cell(None, 0, "000", "xm", 0x20))
        pattern.put(40, 1, cell("G-4", 1, "000", "xm"))
        return module

    def test_an_xm_block_keeps_key_offs_volumes_and_effect_letters(self):
        song = phrases.song(self.xm_song())
        parts = phrases.windows(song)
        self.assertEqual([(part.first, part.last, part.rows, part.pattern_rows) for part in parts],
                         [(0, 31, 32, 48), (32, 47, 16, 48)])
        block = phrases.block_text(0, parts[0].channels[0], phrases.Labels(song.roles))
        self.assertEqual(block.split("\n")[1:], ["00 C-4 lead1 v40", "04 ===", "08 E-4 lead1 H02", "09 v20"])

    def test_blocks_parse_back(self):
        for module in (lead_and_drum(), self.xm_song()):
            song = phrases.song(module)
            for window in phrases.windows(song):
                labels = phrases.Labels(song.roles)
                for channel, events in enumerate(window.channels):
                    parsed = phrases.parse_block(phrases.block_text(channel, events, labels))
                    self.assertEqual(parsed["channel"], channel)
                    self.assertEqual([(item["row"], item["note"], item["volume"], item["effect"])
                                      for item in parsed["events"]],
                                     [(event.row, event.note, event.volume, event.effect) for event in events])
        for bad in ("bass1\n00 C-4", "ch1:\n0 C-4", "ch1:\n00 H-4", "ch1:\n00 C-4 drum1", "ch1:\n00"):
            with self.assertRaises(ValidationError) as caught:
                phrases.parse_block(bad)
            self.assertEqual(caught.exception.code, "PHRASE_TEXT")

    def test_an_example_gives_the_window_before_and_writes_the_channels_in_the_asked_order(self):
        song = phrases.song(lead_and_drum())
        parts = phrases.windows(song)
        prompt, completion = phrases.example_text(song, None, parts[0])
        self.assertEqual(prompt, "mod 4ch\nstart\nnow rows 0-31 of 64 speed 6 bpm 125\n")
        self.assertTrue(completion.startswith("ch1: lead1\n00 C-4 lead1\n"))
        self.assertTrue(completion.endswith("ch4:\nend\n"))
        prompt, completion = phrases.example_text(song, parts[0], parts[1], [1, 3, 0, 2])
        self.assertTrue(prompt.startswith("mod 4ch\nbefore rows 0-31 of 64 speed 6 bpm 125\nch1: lead1\n"))
        self.assertTrue(prompt.endswith("now rows 32-63 of 64 speed 6 bpm 125\n"))
        drum = prompt.split("ch2: ")[1].split("\n")[0]                # the label the window before gave the drum
        self.assertEqual([line for line in completion.split("\n") if line.startswith("ch")],
                         [f"ch2: {drum}", "ch4:", "ch1: lead1", "ch3:"])
        self.assertNotIn("Phrases", prompt + completion)              # no title, no sample name

    def test_a_looped_row_is_written_once(self):
        module = lead_and_drum()
        module.patterns[1].put(0, 2, cell(None, 0, "E60"))
        module.patterns[1].put(3, 2, cell(None, 0, "E62"))
        song = phrases.song(module)
        self.assertEqual(song.sections[1].rows, list(range(64)))
        self.assertEqual(len(song.sections[1].channels[0]), 1)


class BackToCellsTests(unittest.TestCase):
    def test_a_melodic_channel_comes_back_as_it_was_written(self):
        source = lead_and_drum()
        song = phrases.song(source)
        window = phrases.windows(song)[0]
        text = phrases.block_text(0, window.channels[0], phrases.Labels(song.roles))
        target = lead_and_drum()
        target.patterns[0] = Pattern()
        bases = {1: phrases.sample_base(target.samples[0], "lead", "mod")}
        counts = phrases.write_block(target, 0, 0, phrases.parse_block(text), {"lead1": 1}, bases)
        self.assertEqual(counts, {"cells": 8})
        for row in range(32):
            self.assertEqual(target.patterns[0].get(row, 0), source.patterns[0].get(row, 0), row)

    def test_a_percussion_plays_at_its_own_rate_when_c4_is_written(self):
        module = lead_and_drum()
        module.patterns[0] = Pattern()
        self.assertEqual(phrases.sample_base(module.samples[1], "snare", "mod"), 11)   # C-4 heard is MOD C-2
        phrases.write_block(module, 0, 1, phrases.parse_block("ch2: snare1\n00 C-4 snare1\n04 D#4 snare1 C20"),
                            {"snare1": 2}, {2: 11})
        self.assertEqual(module.patterns[0].get(0, 1), cell("C-2", 2))
        self.assertEqual(module.patterns[0].get(4, 1), cell("D#2", 2, "C20"))

    def test_what_a_mod_cannot_hold_is_adapted_and_counted(self):
        module = lead_and_drum()
        module.patterns[0] = Pattern()
        text = ("ch1: lead1\n00 C-9 lead1\n02 C-1 lead1 v30\n04 ===\n06 E-4 lead1 H05\n08 G-4 pad1\n"
                "10 E-4\n12 === 037")
        counts = phrases.write_block(module, 0, 0, phrases.parse_block(text), {"lead1": 1}, {1: 11})
        pattern = module.patterns[0]
        self.assertEqual(pattern.get(0, 0), cell("C-3", 1))             # C-9 is out of the three octaves: moved down
        self.assertEqual(pattern.get(2, 0), cell("C-1", 1))             # moved up, the volume byte left out
        self.assertEqual(pattern.get(4, 0), cell(None, 0, "C00"))       # a MOD has no key off: a cut
        self.assertEqual(pattern.get(6, 0), cell("E-2", 1))             # H05 is an XM effect
        self.assertEqual(pattern.get(8, 0), cell(None, 0))              # an instrument nobody gave: nothing written
        self.assertEqual(pattern.get(10, 0), cell("E-2", 0))            # no label: the instrument of the lines above
        self.assertEqual(pattern.get(12, 0), cell(None, 0, "037"))      # the key off is lost, its effect kept
        self.assertEqual(counts["cells"], 6)
        self.assertEqual((counts["volume_left_out"], counts["key_off_as_cut"], counts["effect_left_out"],
                          counts["unknown_instrument"]), (1, 1, 1, 1))
        self.assertGreaterEqual(counts["moved_by_octaves"], 2)
        validate(module)

    def test_an_xm_keeps_key_offs_and_volumes(self):
        module = xm.blank("Back", channels=2)
        module.samples[0] = looped(32)
        counts = phrases.write_block(module, 0, 1, phrases.parse_block("ch2: lead1\n00 C-4 lead1 v40\n04 ===\n06 H05"),
                                     {"lead1": 1}, {1: phrases.sample_base(module.samples[0], "lead", "xm")})
        self.assertEqual(counts, {"cells": 3})
        self.assertEqual(module.patterns[0].get(0, 1), cell("C-4", 1, "000", "xm", 0x40))
        self.assertEqual(module.patterns[0].get(4, 1), cell("===", 0, "000", "xm"))
        self.assertEqual(module.patterns[0].get(6, 1), cell(None, 0, "H05", "xm"))
        validate(module)


if __name__ == "__main__":
    unittest.main()
