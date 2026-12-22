"""Reading FLAC audio with the standard library alone, so a free sample pack can be imported without FFmpeg.

`decode(data)` returns `(channels, rate, bits)`: one list of integers per channel, the sample rate and the bit
depth. It reads the whole format of RFC 9639 that files on disk use: constant, verbatim, fixed and linear
prediction subframes, both residual codings, stereo decorrelation, wasted bits, 4 to 24 bits. The MD5 of the
audio that the encoder stored in the file is checked, so a wrong decode is refused, never returned; the few encoders
that store none leave nothing to check.

A file is data from outside: its size, length and every field are bounded before use (`SAMPLE_FLAC`).
"""
from __future__ import annotations

import hashlib

from .model import ValidationError

MAX_BYTES = 64 * 1024 * 1024
MAX_FRAMES = 1_048_576   # what an XM sample holds: a few bytes of FLAC can announce hours of silence
BLOCK_SIZES = {1: 192, **{code: 576 << (code - 2) for code in range(2, 6)}, **{code: 256 << (code - 8) for code in range(8, 16)}}
FIXED = ((), (1,), (2, -1), (3, -3, 1), (4, -6, 4, -1))   # fixed predictors, latest sample first


def _bad(message: str) -> ValidationError:
    return ValidationError(f"Not a FLAC file ChipLoom can read: {message}.", "SAMPLE_FLAC")


class _Bits:
    """Big-endian bits of a byte string."""

    def __init__(self, data: bytes, position: int):
        self.data, self.position = data, position   # position: next byte to load
        self.value, self.count = 0, 0               # bits loaded and not read yet

    def _fill(self, wanted: int) -> None:
        while self.count < wanted:
            chunk = self.data[self.position:self.position + 32]
            if not chunk:
                raise _bad("it ends too early")
            self.value = self.value << 8 * len(chunk) | int.from_bytes(chunk, "big")
            self.position += len(chunk)
            self.count += 8 * len(chunk)

    def read(self, size: int) -> int:
        if size > self.count:
            self._fill(size)
        self.count -= size
        result = self.value >> self.count
        self.value &= (1 << self.count) - 1
        return result

    def signed(self, size: int) -> int:
        result = self.read(size)
        return result - (1 << size) if size and result >> (size - 1) else result

    def zeros(self) -> int:
        """The zero bits before the next one bit, which is read too."""
        total = 0
        while not self.value:
            total += self.count
            self.count = 0
            self._fill(1)
        found = self.count - self.value.bit_length()
        self.count -= found + 1
        self.value &= (1 << self.count) - 1
        return total + found

    def align(self) -> None:
        self.read(self.count % 8)

    def rice(self, parameter: int, amount: int) -> list[int]:
        """`amount` Rice-coded signed numbers: the inner loop of the format, kept free of calls where it can be."""
        result = []
        mask = (1 << parameter) - 1
        for _ in range(amount):
            value = self.value
            rest = value.bit_length() - 1 - parameter      # the bits left once this number is read
            if rest >= 0:
                folded = (self.count - value.bit_length() << parameter) | value >> rest & mask
                self.count = rest
                self.value = value & (1 << rest) - 1
            else:                                          # too few bits loaded: the slow way, which loads more
                folded = self.zeros() << parameter
                folded |= self.read(parameter)
            result.append(folded >> 1 ^ -(folded & 1))
        return result


def _residual(bits: _Bits, block: int, order: int) -> list[int]:
    method = bits.read(2)
    if method > 1:
        raise _bad("unknown residual coding")
    size, escape = (4, 15) if method == 0 else (5, 31)
    partitions = 1 << bits.read(4)
    if block % partitions or block // partitions < order:
        raise _bad("invalid residual partitions")
    result: list[int] = []
    for index in range(partitions):
        amount = block // partitions - (order if index == 0 else 0)
        parameter = bits.read(size)
        if parameter == escape:
            width = bits.read(5)
            result.extend(bits.signed(width) for _ in range(amount))
        else:
            result.extend(bits.rice(parameter, amount))
    return result


def _predict(values: list[int], residual: list[int], coefficients: tuple[int, ...], shift: int,
             depth: int) -> list[int]:
    # A sample outside its bit depth means a damaged or hostile file. Checked at every step: the next samples are
    # predicted from it, so its size would otherwise double again and again until the memory is full.
    lowest, highest = -(1 << depth - 1), (1 << depth - 1) - 1
    order = len(coefficients)
    reversed_coefficients = coefficients[::-1]
    for extra in residual:
        total = 0
        for coefficient, value in zip(reversed_coefficients, values[-order:] if order else ()):
            total += coefficient * value
        result = extra + (total >> shift)
        if not lowest <= result <= highest:
            raise _bad("a sample is outside its bit depth")
        values.append(result)
    return values


def _subframe(bits: _Bits, block: int, depth: int) -> list[int]:
    if bits.read(1):
        raise _bad("invalid subframe")
    kind = bits.read(6)
    wasted = bits.zeros() + 1 if bits.read(1) else 0
    depth -= wasted
    if depth < 1:
        raise _bad("invalid bit depth")
    if kind == 0:
        values = [bits.signed(depth)] * block
    elif kind == 1:
        values = [bits.signed(depth) for _ in range(block)]
    elif 8 <= kind <= 12 or kind >= 32:
        order = kind - 8 if kind < 32 else kind - 31
        if order > block:
            raise _bad("invalid predictor order")
        values = [bits.signed(depth) for _ in range(order)]
        if kind < 32:
            coefficients, shift = FIXED[order], 0
        else:
            precision = bits.read(4) + 1
            shift = bits.signed(5)
            if precision == 16 or shift < 0:
                raise _bad("invalid predictor")
            coefficients = tuple(bits.signed(precision) for _ in range(order))
        values = _predict(values, _residual(bits, block, order), coefficients, shift, depth)
    else:
        raise _bad("reserved subframe type")
    return [value << wasted for value in values] if wasted else values


def _frame(bits: _Bits, channels: int, depth: int) -> list[list[int]]:
    if bits.read(15) != 0x7FFC:
        raise _bad("a frame is missing")
    bits.read(1)
    block_code, rate_code, assignment, depth_code = bits.read(4), bits.read(4), bits.read(4), bits.read(3)
    bits.read(1)
    lead = bits.read(8)              # the frame or sample number, in the style of UTF-8: its value is not needed
    while lead & 0xC0 == 0xC0:
        bits.read(8)
        lead = lead << 1 & 0xFF
    block = bits.read(8) + 1 if block_code == 6 else bits.read(16) + 1 if block_code == 7 else BLOCK_SIZES.get(block_code)
    if block is None or rate_code == 15:
        raise _bad("invalid frame header")
    bits.read({12: 8, 13: 16, 14: 16}.get(rate_code, 0))
    bits.read(8)                     # CRC-8 of the header: the MD5 of the audio covers everything
    count = assignment + 1 if assignment < 8 else 2
    if assignment > 10 or count != channels or {1: 8, 2: 12, 4: 16, 5: 20, 6: 24}.get(depth_code, depth) != depth:
        raise _bad("a frame differs from the stream header")
    side_channel = {8: 1, 9: 0, 10: 1}.get(assignment)      # a side channel holds one more bit
    parts = [_subframe(bits, block, depth + (index == side_channel)) for index in range(count)]
    if assignment == 8:
        parts[1] = [left - side for left, side in zip(*parts)]
    elif assignment == 9:
        parts[0] = [side + right for side, right in zip(*parts)]
    elif assignment == 10:
        middle = [mid * 2 | side & 1 for mid, side in zip(*parts)]
        side = parts[1]
        parts = [[(mid + half) >> 1 for mid, half in zip(middle, side)],
                 [(mid - half) >> 1 for mid, half in zip(middle, side)]]
    bits.align()
    bits.read(16)                    # CRC-16 of the frame
    return parts


def decode(data: bytes, max_frames: int = MAX_FRAMES) -> tuple[list[list[int]], int, int]:
    """(one list of samples per channel, rate, bits) of a FLAC file; see the module docstring."""
    if len(data) > MAX_BYTES:
        raise _bad("it is too large")
    if data[:4] != b"fLaC":
        raise _bad("the signature is missing")
    position, last, header = 4, False, None
    while not last:
        if position + 4 > len(data):
            raise _bad("it ends too early")
        kind, size = data[position] & 0x7F, int.from_bytes(data[position + 1:position + 4], "big")
        last = bool(data[position] & 0x80)
        if kind == 0 and size == 34 and header is None:
            header = data[position + 4:position + 38]
        position += 4 + size
    if header is None or len(header) < 34:
        raise _bad("the stream header is missing")
    facts = int.from_bytes(header[10:18], "big")
    rate, channels, depth, total = facts >> 44, (facts >> 41 & 7) + 1, (facts >> 36 & 31) + 1, facts & (1 << 36) - 1
    if not 4 <= depth <= 24 or not 1000 <= rate <= 192000 or not total:
        raise _bad("4 to 24 bits, 1 to 192 kHz and a known length expected")
    if total > max_frames:
        raise ValidationError(f"FLAC too long: at most {max_frames} frames ({max_frames / rate:.1f} s at its rate).",
                              "SAMPLE_FLAC")
    result: list[list[int]] = [[] for _ in range(channels)]
    bits = _Bits(data, position)
    while len(result[0]) < total:
        for channel, part in zip(result, _frame(bits, channels, depth)):
            channel.extend(part)
    if len(result[0]) != total:
        raise _bad("its length differs from the stream header")
    if any(header[18:34]):
        width = (depth + 7) // 8
        try:
            raw = b"".join(value.to_bytes(width, "little", signed=True) for frame in zip(*result) for value in frame)
        except OverflowError as exc:
            raise _bad("a sample is outside its bit depth") from exc
        if hashlib.md5(raw, usedforsecurity=False).digest() != header[18:34]:
            raise _bad("its audio does not match the MD5 it stores")
    return result, rate, depth
