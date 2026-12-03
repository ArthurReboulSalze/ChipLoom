"""Bank → New free bank…: build the bank of the two CC0 packs (`free_bank`) from the window.

`new_free_bank(window)` asks for a folder, then, if an archive is missing, shows what would be downloaded (file, size,
licence, address) and downloads nothing without a yes. The download and the build run in the window's task pool;
`build_free_bank(window, path, download)` is that second half, also used by the tests.

Relies on: window.t, window.message, window.submit, window.open_bank, window.bank_path and `desktop_bank.BankMixin`,
whose menu calls this module.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox

from . import free_bank, packs, sample_intake
from .model import ValidationError


def new_free_bank(window) -> bool:
    default = sample_intake.generated_path("free")
    start = default if not default.exists() else window.bank_path().parent
    folder = QFileDialog.getExistingDirectory(window, window.t("Choose a new or empty folder for the free bank"), str(start),
                                              options=QFileDialog.Option.DontUseNativeDialog)
    if not folder:
        return False
    try:
        absent = packs.missing()
    except (ValidationError, OSError) as exc:
        window.message("Cannot build the bank here: {detail}", True, detail=exc)
        return False
    if absent and not agreed(window, absent):
        return False
    build_free_bank(window, Path(folder), bool(absent))
    return True


def agreed(window, absent: list[dict]) -> bool:
    """Ask before any download, naming each file, its size, its licence and where it comes from."""
    listed = "\n\n".join(f"{pack['title']}, {pack['author']}\n{pack['file']}, {pack['bytes'] / 1e6:.1f} MB, "
                         f"{pack['licence']}\n{pack['url']}" for pack in absent)
    box = QMessageBox(QMessageBox.Icon.Question, window.t("Free bank"),
                      window.t("ChipLoom needs these free sample packs. Download them now?"), parent=window)
    box.setInformativeText(listed)
    yes = box.addButton(window.t("Download and build"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(window.t("Cancel"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return box.clickedButton() is yes


def build_free_bank(window, path: Path, download: bool) -> None:
    window.message("Building the free bank…")

    def done(result: dict) -> None:
        if window.open_bank(path):
            window.message("Bank built: {count} sounds and {palettes} palettes in {path}", count=result["entries"],
                           palettes=result["palettes"], path=str(path))

    window.submit(lambda: free_bank.build(path, None, download), done,
                  lambda text: window.message("Cannot build the bank here: {detail}", True, detail=text))
