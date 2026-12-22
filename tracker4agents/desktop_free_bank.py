"""Bank → New free bank…: build the bank of the two CC0 packs (`free_bank`) from the window.

`new_free_bank(window)` asks for a folder, then, if an archive is missing, shows what would be downloaded (file, size,
licence, address) and downloads nothing without a yes. The download and the build are those of the other banks
(`BankMixin.create_generated_bank`).

Relies on: window.t, window.message, window.bank_path, window.bank_folder_free and window.create_generated_bank
(`desktop_bank.BankMixin`, whose menu calls this module).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox

from . import packs, sample_intake
from .model import ValidationError


def new_free_bank(window) -> bool:
    default = sample_intake.generated_path("free")
    start = default if not default.exists() else window.bank_path().parent
    folder = QFileDialog.getExistingDirectory(window, window.t("Choose a new or empty folder for the free bank"), str(start),
                                              options=QFileDialog.Option.DontUseNativeDialog)
    if not folder or not window.bank_folder_free(Path(folder)):
        return False
    try:
        absent = packs.missing()
    except (ValidationError, OSError) as exc:
        window.message("Cannot build the bank here: {detail}", True, detail=exc)
        return False
    if absent and not agreed(window, absent):
        return False
    return window.create_generated_bank("free", Path(folder), bool(absent))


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
