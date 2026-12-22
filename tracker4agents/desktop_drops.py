"""Files dropped on the ChipLoom window: what each target does with them, and the hint shown while dragging.

`drop_kind(mime)` reads a drag: ("module", path) for a MOD, XM or project, ("wav", path) for a WAV or a FLAC, ("midi", path), ("bank",
sample_id) for a bank entry dragged from the library tab, or None. `DropMixin` (mixed into `TrackerWindow`) handles
drops anywhere on the window that has no dedicated target (the pattern grid, the header, the LIBRARY panel...): a
module opens exactly like File → Open (`open_document`: the unsaved-changes prompt, the recent files, the live
session), a MIDI file goes to `midi_dropped`, which tells the owner that ChipLoom does not read MIDI (the tool stays a
tracker). `drag_hint(kind)` shows what a drop will do in the status bar and `drag_hint_done()` restores the
message that was there; the dedicated targets (`desktop_samples.SampleBrowser`, `desktop_bank.SongSampleList`) use them too.
Relies on: window.open_document, window.message, window.statusBar and window.t.
"""

from __future__ import annotations

from pathlib import Path

MODULE_SUFFIXES = (".mod", ".xm", ".json")
MIDI_SUFFIXES = (".mid", ".midi")
AUDIO_SUFFIXES = (".wav", ".flac")   # one recording each: the "wav" drop kind
BANK_MIME = "application/x-chiploom-bank-entry"
MIDI_NOTICE = "ChipLoom does not read MIDI files: drop a MOD, an XM or a project."
HINTS = {"open": "Drop to open", "bank": "Drop to choose samples for the bank", "wav": "Drop to add this recording to the bank",
         "song": "Drop to choose samples for the song", "entry": "Drop to insert the bank entry here",
         "midi": MIDI_NOTICE}


def drop_kind(mime) -> tuple[str, object] | None:
    """What a drag carries (see the module docstring); only the first usable local file counts."""
    if mime.hasFormat(BANK_MIME):
        return "bank", bytes(mime.data(BANK_MIME)).decode("ascii", "replace")
    for url in mime.urls():
        if not url.isLocalFile():
            continue
        path = Path(url.toLocalFile())
        suffix = path.suffix.lower()
        if suffix in MODULE_SUFFIXES:
            return "module", path
        if suffix in AUDIO_SUFFIXES:
            return "wav", path
        if suffix in MIDI_SUFFIXES:
            return "midi", path
    return None


class DropMixin:
    """Drops on the window itself and the drag hints (see the module docstring)."""
    _before_hint: tuple[str, str] | None = None   # (text, style) of the status bar before the current drag

    def drag_hint(self, kind: str):
        """Say in the status bar what dropping here will do."""
        bar = self.statusBar()
        if self._before_hint is None:
            self._before_hint = (bar.currentMessage(), bar.styleSheet())
        bar.setStyleSheet("")
        bar.showMessage(self.t(HINTS[kind]))

    def drag_hint_done(self):
        """Give the status bar back what it showed when the drag came in: often nothing, not the last message."""
        text, style = self._before_hint or ("", "")
        self._before_hint = None
        self.statusBar().setStyleSheet(style if text else "")
        if text:
            self.statusBar().showMessage(text, 7000)
        else:
            self.statusBar().clearMessage()

    def midi_dropped(self, path: Path):
        """A MIDI file is not a module: say so and open nothing."""
        self.message(MIDI_NOTICE)
        return None

    def window_drop(self, path: Path) -> bool:
        """A file dropped where no dedicated target took it: open a module, say that MIDI is not read."""
        suffix = Path(path).suffix.lower()
        if suffix in MIDI_SUFFIXES:
            self.midi_dropped(Path(path))
            return True
        if suffix in MODULE_SUFFIXES:
            return self.open_document(Path(path))
        return False

    def dragEnterEvent(self, event):
        found = drop_kind(event.mimeData())
        if found and found[0] in ("module", "midi"):
            event.acceptProposedAction()
            self.drag_hint("open" if found[0] == "module" else "midi")
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        found = drop_kind(event.mimeData())
        if found and found[0] in ("module", "midi"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.drag_hint_done()

    def dropEvent(self, event):
        found = drop_kind(event.mimeData())
        self.drag_hint_done()
        if found and found[0] in ("module", "midi"):
            event.acceptProposedAction()
            self.window_drop(found[1])
        else:
            event.ignore()


__all__ = ["AUDIO_SUFFIXES", "BANK_MIME", "HINTS", "MIDI_NOTICE", "MIDI_SUFFIXES", "MODULE_SUFFIXES", "DropMixin", "drop_kind"]
