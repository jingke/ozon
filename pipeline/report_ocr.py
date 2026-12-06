"""On-device OCR for printed review slips."""

import os
import platform
import shutil
import subprocess
from pathlib import Path

from .tracing import timing_span


LANGUAGES = {"en": ("eng", "en-US"), "zh-Hans": ("chi_sim", "zh-Hans"), "ru": ("rus", "ru-RU")}


class BlankReviewSlip(OSError):
    """A local reader ran successfully and found no legible lines."""


def _run_reader(command, env):
    return subprocess.run(
        command, check=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", timeout=30, env=env,
    ).stdout


def _timed_reader(reader, command, env):
    with timing_span("ocr.reader", reader=reader):
        return _run_reader(command, env)


@timing_span("ocr.read_report")
def read_report(path: Path, *, languages: tuple[str, ...] = ("en",)) -> tuple[str, list[str]]:
    """Return the local reader's name and its nonblank lines in reading order."""
    path = path.resolve()
    if not path.is_file():
        raise OSError(f"Review slip image is missing: {path}")
    ocr_languages = [LANGUAGES[language] for language in languages]
    tesseract_packs = [language[0] for language in ocr_languages]
    tesseract_languages = "+".join(tesseract_packs)

    # The pipeline can load API credentials into its environment. The OCR tools
    # only need the OS paths and their own installation settings.
    env_keys = (
        "PATH", "HOME", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP", "TESSDATA_PREFIX", "DEVELOPER_DIR",
    )
    env = {key: os.environ[key] for key in env_keys if key in os.environ}

    is_mac = platform.system() == "Darwin"
    tesseract = shutil.which("tesseract")
    swift = shutil.which("swift") if is_mac else None
    readers = []
    if tesseract:
        readers.append(("tesseract", [tesseract, str(path), "stdout", "-l", tesseract_languages, "--psm", "6"]))
    if swift:
        script = Path(__file__).resolve().with_name("read_report.swift")
        command = [swift, str(script), str(path)]
        if languages != ("en",):
            command.extend(language[1] for language in ocr_languages)
        readers.append(("apple_vision", command))

    ran = False
    for reader, command in readers:
        try:
            if reader == "tesseract" and len(tesseract_packs) > 1:
                available = _timed_reader("tesseract_list_languages", [tesseract, "--list-langs"], env).splitlines()
                if not set(tesseract_packs).issubset(available):
                    continue
            output = _timed_reader(reader, command, env)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            continue
        ran = True
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if lines:
            return reader, lines

    if ran:
        raise BlankReviewSlip("No legible text in the review slip")
    hint = f"Install Tesseract with English and required language data ({tesseract_languages}) and add tesseract to PATH."
    if is_mac:
        hint += " On macOS, xcode-select --install enables the Apple Vision fallback."
    raise OSError(f"Local OCR could not read the review slip. {hint}")
