"""The free bank: FLAC reading, pinned downloads that never happen unasked, and the bank built from two packs.

No pack is in the repository: the tests make their own archives from generated tones, and no test uses the network.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch
import wave
import zipfile

from tracker4agents import cli, flac, free_bank, packs, sample_intake
from tracker4agents.model import Module, Pattern, Sample, ValidationError
from tracker4agents.sample_library import SampleLibrary
from tracker4agents.usage import PERCUSSION

# Written by FFmpeg's encoder from the tones `expected` makes: linear prediction in 24 bits, stereo decorrelation, and
# a constant then a verbatim block.
MONO24 = """
ZkxhQ4AAACIBAAEAAABzAAG+C7gBcAAAASyriIcM3zuHA7+SmsdLmvZq//iKDAD6RgAAAARtdgjQ1A0gKuYuUaLMSG/xUgvP/qFAGk5UNqyVjayVXSpT
S8oV+89T7d5cYtK/NTPqE/TEBzMQ1FHBe4aVHJB4Me9HzR6sdkG8BkwWHElzwxlYoW9Wx0l4mHyH+JUwtIX2pQaYVm/p8SIuRM6KHRSOKGxMSIsz4M4D
MSSlMgfbprXUafJN3cnMkVuWwXtCQ5TouSYyM5GjTQBksviV2JsEIHTmZ1c0cUk9l+mvjqONUiv5aZuJ3bLzt6e8TdBtq2PKwdKb6fpDV/B7TNop+kp4
aQPoifwwqOID8wSaCkoWFC3QW+CzAVECX4QUHQxkYUuP6mpSoj6bLKb6TPBPtFLavTcEv7yZsrtL+zJ80BNCTLEwZLKSfMh9dqs8Ve6NPqHHOjeBmfC9
jZTxpDElsUYKpFZyrBR4l+Q+efbXX+ULQFUO4p9Iox1erQN3SRUlGZbeY7mlJsWbNmqZluXhlPJHO8HZwqg/8dMaWYnLkOjEuzEp3cS9F3huIfBCPQUI
CtYWdC0oWCClISwCAw52MmCoAgybiLLERW7VlkSk+eJ/RaIFSWvDZ/t5XPbsV1+5lbggG3T/+GoMAStIRjF7dy7rBywMSSjl2+Yp0q1+Tkvdai5QUvyR
smLaFKeItjVJcevxqf0ylU6rer/e0mrjKvJO/9JF8XotVSBGlGNMJabx0+HqIbUoap/FVaatwVhjrPnW46unte+LBdWKEsiXZgez2tpQIGwp"""
STEREO16 = """
ZkxhQ4AAACIAgACAAABtAAC9CsRC8AAAASyrRZhTBTTmKRu2jCOJKKqu//hpmAB/zkwAAAADwAOAAoABoAEMAJnNZwn926cWod+OCEd4JIAAWEKBQkCw
khQKSYWQCCHJEMOnNkpSXQIsycIhOkMwwlIFDMCgWEKBQkCwkhQKSYUYAAAI/BH0GtOYrfKjeUVPdqAYpAxQ5Qxg5ARw5AxAhR3CKOgqnS7WJY1TcbhM
EyXpen+ak9Z6RKzWlrNSbp9l6+2y/F1/XkIh0OwrDOEcIUKQMUOUMYOQEcOQMQIUdwijoKp0gPd2//hpmAF/20wAV4ApwBPgCaAEaAIYAPnNVeRGc6eW
OZ3zqbo6JgAT4bmdJedgVkzSkJiQzJJSGZhIaEkyQxCElMknkCzPhuZ0l5pg7ijkoNowzrjCeLVIp28xgcT9AVBkDnY/C8D5+AE9XFxYWvC169eFvXx8
qOnl1RSdM2RGgkMhsJhsIgmEw2EQShKJjQmam5O13Z0djs9XFxYWvC169eFvXqSK//hpmAIrT0b/qn/T/+j/9F5iZ3wKYpJ/YoBCyUpn+woz1Ipl2RRP
CI4ZUQxQYpCMjcR3wlfAfb7lzFLjXTSdf7aQGJZZI5TIZLeyC3vLC1qqyio/XnjxzaMSJYrbNCB4UExiWnJmIDoSn4DBOw=="""
BLOCKS16 = """
ZkxhQ4AAACIAQABAAAAMAACKAfQA8AAAAIBBeZjx6P2DE0UCFclc80f8//hkCAA/XgAAAMY8//hkCAE/SwICyTeRjtluZv+DmozQTrn2PltwKf4+QvK0
Nf+ohrbu91D5DxjdOUdk0bek1McMY8HA3sO1gOiCuOs97lPU69U9FB8gluXU6NjdA+TNRDUY+osLOO1UbtT4ypkHEqFZKegaS4G7LQChzR6yNfActHYk
Ia/emnZicfDaLJ0vAyqLtR7O"""


def tone(index: int, frequency: float, level: float) -> int:
    return round(level * math.sin(math.tau * frequency * index / 48000))


def plain_flac(values: list[int], rate: int = 48000) -> bytes:
    """A 16-bit mono FLAC of one verbatim block: the smallest encoder there is."""
    audio = b"".join(value.to_bytes(2, "little", signed=True) for value in values)
    size = len(values).to_bytes(2, "big")
    facts = (rate << 44 | 15 << 36 | len(values)).to_bytes(8, "big")
    header = size + size + bytes(6) + facts + hashlib.md5(audio, usedforsecurity=False).digest()
    frame = b"\xff\xf8\x70\x00\x00" + (len(values) - 1).to_bytes(2, "big") + b"\x00\x02" + \
        b"".join(value.to_bytes(2, "big", signed=True) for value in values) + b"\x00\x00"
    return b"fLaC\x80\x00\x00\x22" + header + frame


def cycle_wav(seed: str, channels: int = 1) -> bytes:
    """A 600-frame 16-bit cycle with a strong fundamental and harmonics of its own."""
    source = random.Random(seed)
    parts = [(order, source.uniform(0, 0.4) / order, source.uniform(0, math.tau)) for order in range(2, 12)]
    values = [0.6 * math.sin(math.tau * index / 600)
              + sum(level * math.sin(math.tau * order * index / 600 + phase) for order, level, phase in parts)
              for index in range(600)]
    top = max(map(abs, values))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b"".join(round(value / top * 30000).to_bytes(2, "little", signed=True) * channels
                                    for value in values))
    return buffer.getvalue()


def hit(seed: str) -> bytes:
    source = random.Random(seed)
    return plain_flac([round(source.uniform(-20000, 20000) * math.exp(-index / 400)) for index in range(2400)])


def make_packs(folder: Path) -> list[dict]:
    """Two archives with the names the bank reads, and the `PACKS` that pins them."""
    folder.mkdir(parents=True, exist_ok=True)
    contents = ([(name, cycle_wav(name, 1 + index % 2)) for index, (_, _, name, _) in enumerate(free_bank.WAVES)],
                [(name, hit(name)) for _, _, name, *_ in free_bank.DRUMS])
    result = []
    for pack, members in zip(packs.PACKS, contents):
        path = folder / pack["file"]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in members:
                archive.writestr(name, data)
        data = path.read_bytes()
        result.append({**pack, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return result


class FlacTests(unittest.TestCase):
    def test_files_of_a_real_encoder_decode_exactly(self):
        channels, rate, bits = flac.decode(base64.b64decode(MONO24))
        self.assertEqual((rate, bits), (48000, 24))
        self.assertEqual(channels, [[tone(index, 440, 3_000_000) + tone(index, 1000, 900_000) for index in range(300)]])
        channels, rate, bits = flac.decode(base64.b64decode(STEREO16))
        self.assertEqual((rate, bits), (44100, 16))
        self.assertEqual(channels, [[tone(index, 500, 9000) + index % 3 for index in range(300)],
                                    [tone(index, 500, 8800) - index % 2 for index in range(300)]])
        source = random.Random(5)
        channels, rate, bits = flac.decode(base64.b64decode(BLOCKS16))
        self.assertEqual((rate, bits), (8000, 16))
        self.assertEqual(channels, [[0] * 64 + [source.randint(-32768, 32767) for _ in range(64)]])

    def test_a_damaged_file_is_refused(self):
        good = plain_flac([tone(index, 440, 9000) for index in range(200)])
        self.assertEqual(flac.decode(good)[1:], (48000, 16))
        changed = bytearray(good)
        changed[-40] ^= 1                                           # one bit of the audio: the MD5 no longer matches
        for data in (bytes(changed), good[:-60], b"RIFF" + good[4:], good[:20], b""):
            with self.assertRaises(ValidationError) as caught:
                flac.decode(data)
            self.assertEqual(caught.exception.code, "SAMPLE_FLAC")
        with self.assertRaises(ValidationError):
            flac.decode(good, max_frames=100)
        for size in range(0, len(good), 7):                         # any cut gives a clean refusal, never a crash
            with self.assertRaises(ValidationError):
                flac.decode(good[:size])

    def test_samples_that_outgrow_their_bit_depth_are_refused_at_once(self):
        """Predictions that double at each step would fill the memory long before the MD5 is compared."""
        bits = "0" + "100000" + "0" + format(1, "016b")                      # order 1, first sample 1
        bits += format(14, "04b") + format(0, "05b") + format(16383, "015b")   # 15-bit coefficient 16383, no shift
        bits += "00" + "0000" + "0000" + "1" * 4095                           # residuals: all zero
        body = int(bits + "0" * (-len(bits) % 8), 2).to_bytes((len(bits) + 7) // 8, "big")
        facts = (48000 << 44 | 15 << 36 | 4096).to_bytes(8, "big")
        data = b"fLaC\x80\x00\x00\x22" + b"\x10\x00" * 2 + bytes(6) + facts + bytes(16) \
            + b"\xff\xf8\x70\x00\x00\x0f\xff\x00" + body + bytes(2)
        with self.assertRaises(ValidationError) as caught:
            flac.decode(data)
        self.assertIn("outside its bit depth", str(caught.exception))

    def test_random_bytes_after_a_good_header_are_refused(self):
        good = plain_flac([tone(index, 440, 9000) for index in range(200)])
        source = random.Random(9)
        for _ in range(200):
            changed = bytearray(good)
            for _ in range(4):
                changed[source.randrange(42, len(changed) - 2)] = source.randrange(256)
            if changed == good:
                continue
            try:
                self.assertEqual(flac.decode(bytes(changed))[0], flac.decode(good)[0])   # an unread CRC byte changed
            except ValidationError as exc:
                self.assertEqual(exc.code, "SAMPLE_FLAC")

    def test_a_flac_enters_the_bank_like_a_wav(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Beep.flac"
            path.write_bytes(plain_flac([tone(index, 440, 9000) for index in range(4800)]))
            sample = sample_intake.read_wav(path)
            self.assertEqual((sample.name, sample.bits, len(sample.pcm)), ("Beep", 16, 4800))
            library = SampleLibrary(Path(folder) / "bank")
            library.create()
            result = sample_intake.add_from_wav(library, path, role="fx")
            self.assertEqual(result["entry"]["source"]["file"], "Beep.flac")
            self.assertEqual(result["tuning"]["written_c_sounds"], "A")      # C-4 plays the file at its own rate


class ArchiveTests(unittest.TestCase):
    def test_a_member_unpacks_no_more_than_the_archive_declares(self):
        from tracker4agents import norms, references
        from tracker4agents.archives import read_member
        from tracker4agents.sample_library import _zip_members
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bomb.zip"
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("song.mod", bytes(20_000_000))
            real, declared = (20_000_000).to_bytes(4, "little"), (1000).to_bytes(4, "little")
            data = path.read_bytes()
            self.assertEqual(data.count(real), 2)                     # the local and the central header
            path.write_bytes(data.replace(real, declared))
            tracemalloc.start()
            try:
                with zipfile.ZipFile(path) as archive, self.assertRaises(zipfile.BadZipFile):
                    read_member(archive, archive.infolist()[0])
                self.assertLess(tracemalloc.get_traced_memory()[1], 2_000_000)
            finally:
                tracemalloc.stop()
            for read in (lambda: _zip_members(path.read_bytes()), lambda: list(norms._payloads(path)),
                         lambda: references.analyze_source(path)):
                with self.assertRaises(ValueError):
                    read()

    def test_only_stored_and_deflated_members_are_read(self):
        from tracker4agents.archives import read_member
        for method, readable in ((zipfile.ZIP_STORED, True), (zipfile.ZIP_DEFLATED, True), (zipfile.ZIP_BZIP2, False)):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", method) as archive:
                archive.writestr("a.mod", b"notes" * 100)
            with zipfile.ZipFile(buffer) as archive:
                if readable:
                    self.assertEqual(read_member(archive, archive.infolist()[0]), b"notes" * 100)
                else:
                    with self.assertRaises(zipfile.BadZipFile):
                        read_member(archive, archive.infolist()[0])


class PackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name) / "packs"
        self.pack = {**packs.PACKS[0], "bytes": 5, "sha256": hashlib.sha256(b"hello").hexdigest()}
        patcher = patch.object(packs, "PACKS", [self.pack])
        patcher.start()
        self.addCleanup(patcher.stop)

    def response(self, data: bytes, url: str = "https://example.org/AKWF.zip"):
        answer = io.BytesIO(data)
        answer.geturl = lambda: url
        return patch("urllib.request.urlopen", return_value=contextlib.nullcontext(answer))

    def test_nothing_is_downloaded_unless_asked(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            with self.assertRaises(ValidationError) as caught:
                packs.require(self.folder)
        self.assertEqual(caught.exception.code, "PACK_MISSING")
        self.assertIn(self.pack["url"], str(caught.exception))
        self.assertFalse(self.folder.exists())

    def test_a_download_is_kept_only_with_the_right_bytes(self):
        for data in (b"HELLO", b"hello and more", b""):
            with self.response(data), self.assertRaises(ValidationError) as caught:
                packs.require(self.folder, download=True)
            self.assertEqual(caught.exception.code, "PACK_DIGEST")
            self.assertFalse(self.folder.exists())
        with self.response(b"hello", "http://example.org/AKWF.zip"), self.assertRaises(ValidationError) as caught:
            packs.require(self.folder, download=True)
        self.assertEqual(caught.exception.code, "PACK_DOWNLOAD")
        with self.response(b"hello"):
            found = packs.require(self.folder, download=True)
        self.assertEqual(found["akwf"].read_bytes(), b"hello")
        with patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            packs.require(self.folder, download=True)               # already there: not fetched again
        found["akwf"].write_bytes(b"HELLO")
        with self.assertRaises(ValidationError) as caught:
            packs.find(self.folder)
        self.assertEqual(caught.exception.code, "PACK_DIGEST")

    def test_every_pinned_address_is_https(self):
        for pack in packs.PACKS:
            self.assertTrue(pack["url"].startswith("https://"))
            self.assertEqual(len(pack["sha256"]), 64)
            self.assertEqual(pack["licence"], "CC0 1.0")


class FreeBankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.folder = Path(cls.temporary.name)
        cls.pinned = make_packs(cls.folder / "packs")
        patcher = patch.object(packs, "PACKS", cls.pinned)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.result = free_bank.build(cls.folder / "free", cls.folder / "packs")
        cls.bank = SampleLibrary(cls.folder / "free")
        cls.entries = cls.bank._manifest()["samples"]

    def test_names_are_unique_and_the_video_game_folders_are_left_out(self):
        names = [item[0] for item in free_bank.WAVES] + [item[0] + end for item in free_bank.DRUMS
                                                          for end in ("", free_bank.FULL)]
        self.assertEqual(len(set(names)), len(names))
        self.assertLessEqual(max(map(len, names)), 22)
        self.assertEqual(len({item[2] for item in free_bank.WAVES}), len(free_bank.WAVES))
        self.assertFalse([item for item in free_bank.WAVES if "vgame" in item[2]])
        self.assertEqual(self.result["entries"], len(names))
        self.assertEqual(len(self.entries), len(names))

    def test_waves_play_c_when_c_is_written_and_fit_a_mod(self):
        for entry in self.entries:
            if entry["role"] in PERCUSSION:
                continue
            info = sample_intake.tuning(self.bank.read_sample(entry["id"]), "mod")
            self.assertEqual(info.get("written_c_sounds"), "C", entry["name"])
            self.assertLessEqual(abs(info["cents"]), 5, entry["name"])
            self.assertTrue(entry["compatibility"]["compatible"], entry["name"])
            self.assertEqual(entry["source"]["file"], "AKWF.zip")

    def test_each_hit_is_there_for_mod_and_at_its_own_rate_for_xm(self):
        by_name = {entry["name"]: entry for entry in self.entries}
        small, full = by_name["Syn Kick 1"], by_name["Syn Kick 1" + free_bank.FULL]
        self.assertEqual((small["format_origin"], small["bits"], small["role"]), ("mod", 8, "kick"))
        self.assertTrue(small["compatibility"]["compatible"])
        self.assertEqual((full["format_origin"], full["bits"], full["role"]), ("xm", 16, "kick"))
        rate = 8363 * 2 ** ((full["relative_note"] + full["finetune"] / 128) / 12)
        self.assertAlmostEqual(rate / 48000, 1, delta=0.001)
        self.assertIn("full-rate", full["tags"])

    def test_palettes_insert_in_tune_and_the_credits_name_both_packs(self):
        from tracker4agents.xm import blank
        for index, (_, _, names, *fmt) in enumerate(free_bank.PALETTES, 1):
            module = blank("Blank", 8, 1, 64, 6, 125, {"sample_source": "library"}) if fmt else \
                Module("Blank", [Sample("", ())], [Pattern()], [0], metadata={"sample_source": "library"})
            _, info = self.bank.use_palette(f"PAL-{index:04d}", module)
            self.assertEqual(info["inserted"], len(names))
            self.assertTrue(info["tuning"]["consistent"], index)
        text = (self.folder / "free" / "CREDITS.txt").read_text(encoding="utf-8")
        for pack in self.pinned:
            for part in (pack["title"], pack["author"], pack["url"], pack["sha256"], "CC0"):
                self.assertIn(part, text)

    def test_resampling_keeps_what_the_new_rate_holds_and_removes_the_rest(self):
        level = {}
        for frequency in (1000, 7000):
            values = [math.sin(math.tau * frequency * index / 48000) for index in range(9600)]
            result = free_bank.resample(values, 48000, 8287.14)[200:-200]
            level[frequency] = math.sqrt(sum(value * value for value in result) / len(result))
        self.assertAlmostEqual(level[1000], math.sqrt(0.5), delta=0.01)
        self.assertLess(level[7000], 0.001)

    def test_the_cli_builds_it_from_the_owners_archives(self):
        def run(*arguments):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["samples", "bank", *arguments])
            return code, json.loads(out.getvalue() or err.getvalue())
        with patch.dict(os.environ, {"CHIPLOOM_HOME": str(self.folder / "home")}), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            os.environ.pop("CHIPLOOM_BANK", None)
            code, result = run("--free")
            self.assertNotEqual(code, 0)
            self.assertIn("PACK_MISSING", json.dumps(result))
            self.assertFalse((self.folder / "home" / "banks" / "free").exists())
            self.assertNotEqual(run("--download")[0], 0)
            code, result = run("--free", "--packs", str(self.folder / "packs"))
            self.assertEqual(code, 0, result)
            self.assertEqual(sample_intake.active_library(), sample_intake.generated_path("free"))
            self.assertNotEqual(run("--free", "--packs", str(self.folder / "packs"))[0], 0)   # never into a used folder


if __name__ == "__main__":
    unittest.main()
