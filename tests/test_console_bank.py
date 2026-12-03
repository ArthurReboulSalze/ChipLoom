"""The console bank: generated sounds in the manner of 8-bit console chips, in tune, with palettes, on request."""
from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest

from tracker4agents import cli, console_bank, sample_intake
from tracker4agents.model import Module, Pattern, Sample
from tracker4agents.sample_library import SampleLibrary
from tracker4agents.usage import PERCUSSION


class ConsoleBankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.result = console_bank.build(cls.folder / "console")
        cls.bank = SampleLibrary(cls.folder / "console")
        cls.entries = cls.bank._manifest()["samples"]

    def test_every_sound_is_there_with_its_tags(self):
        self.assertEqual(self.result["entries"], len(console_bank.SOUNDS))
        self.assertEqual(len(self.entries), len(console_bank.SOUNDS))       # no two sounds are the same bytes and settings
        for entry in self.entries:
            self.assertIn("console", entry["tags"])
            self.assertLessEqual(len(entry["name"]), 22)
            self.assertEqual(entry["origin"], "chiploom-recipe")
            self.assertTrue(entry["compatibility"]["compatible"], entry["name"])

    def test_every_pitched_sound_plays_c_when_c_is_written(self):
        for entry in self.entries:
            if entry["role"] in PERCUSSION or entry["role"] == "texture":
                continue
            info = sample_intake.tuning(self.bank.read_sample(entry["id"]), "mod")
            self.assertTrue(info["pitched"], entry["name"])
            self.assertEqual(info["written_c_sounds"], "C", entry["name"])
            self.assertLessEqual(abs(info["cents"]), 5, entry["name"])

    def test_palettes_insert_in_tune(self):
        self.assertEqual(self.bank.palettes()["total"], len(console_bank.PALETTES))
        for index in range(1, len(console_bank.PALETTES) + 1):
            blank = Module("Blank", [Sample("", ())], [Pattern()], [0], metadata={"sample_source": "library"})
            module, info = self.bank.use_palette(f"PAL-{index:04d}", blank)
            self.assertEqual(info["inserted"], len(console_bank.PALETTES[index - 1][2]))
            self.assertTrue(info["tuning"]["consistent"], index)

    def test_the_stair_triangle_has_sixteen_levels_and_the_bank_is_deterministic(self):
        self.assertEqual(len(console_bank.TRIANGLE), 32)
        self.assertEqual(len(set(console_bank.TRIANGLE)), 16)
        self.assertEqual(max(console_bank.TRIANGLE), 1.0)
        self.assertLessEqual(len(set(console_bank.SAW_4BIT)), 16)
        again = self.folder / "again"
        console_bank.build(again)
        self.assertEqual([entry["pcm_sha256"] for entry in self.entries],
                         [entry["pcm_sha256"] for entry in SampleLibrary(again)._manifest()["samples"]])

    def test_the_cli_builds_it_and_makes_it_active(self):
        saved = os.environ.get("CHIPLOOM_HOME"), os.environ.pop("CHIPLOOM_BANK", None)
        os.environ["CHIPLOOM_HOME"] = str(self.folder / "home")
        try:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["samples", "bank", "--console"])
            result = json.loads(out.getvalue() or err.getvalue())
            self.assertEqual(code, 0, result)
            self.assertEqual(result["built"]["entries"], len(console_bank.SOUNDS))
            self.assertEqual(Path(sample_intake.active_library()), sample_intake.generated_path("console"))
        finally:
            for key, value in zip(("CHIPLOOM_HOME", "CHIPLOOM_BANK"), saved):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
