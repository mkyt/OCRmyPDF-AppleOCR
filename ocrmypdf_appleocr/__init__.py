import logging
import platform
from pathlib import Path

import ocrmypdf
from ocrmypdf import OcrEngine, hookimpl
from ocrmypdf._exec import tesseract
from ocrmypdf.exceptions import ExitCodeException
from packaging.version import Version
from PIL import Image

from ocrmypdf_appleocr.common import (
    Textbox,
    is_undetermined_language,
    lang_code_to_locale,
    log,
    unsegmented_languages,
)
from ocrmypdf_appleocr.hocr import build_hocr_document
from ocrmypdf_appleocr.livetext import (
    livetext_supported,
    ocr_VKCImageAnalyzerRequest,
    supported_languages_livetext,
)
from ocrmypdf_appleocr.ocr_tree import build_ocr_tree
from ocrmypdf_appleocr.pdf import generate_pdf
from ocrmypdf_appleocr.vision import (
    ocr_VNRecognizeTextRequest,
    supported_languages_accurate,
    supported_languages_fast,
)

__version__ = "0.4.2"

# Name this engine registers under for OCRmyPDF's --ocr-engine option.
OCR_ENGINE_NAME = "appleocr"


def _register_ocr_engine_choice(parser):
    """Add ``appleocr`` to the core ``--ocr-engine`` choices, if present.

    OCRmyPDF defines ``--ocr-engine`` with a fixed set of choices; argparse has no
    public API to extend them, so we reach into the existing action. This lets
    users explicitly select ``--ocr-engine appleocr``.
    """
    for action in parser._actions:
        if action.dest == "ocr_engine" and action.choices is not None:
            if OCR_ENGINE_NAME not in action.choices:
                action.choices = [*action.choices, OCR_ENGINE_NAME]
            return


def perform_ocr(image: Path, options) -> tuple[list[Textbox], int, int, tuple[int, int]]:
    im = Image.open(image)
    width, height = im.size
    dpi = im.info["dpi"]

    if options.appleocr_recognition_mode == "livetext":
        locales = [lang_code_to_locale.get(lang, lang) for lang in options.languages]
        unit = (
            "line" if any(lang in unsegmented_languages for lang in options.languages) else "word"
        )
        textboxes = ocr_VKCImageAnalyzerRequest(image, width, height, locales, unit)
    else:
        textboxes = ocr_VNRecognizeTextRequest(image, width, height, options)

    return textboxes, width, height, dpi


@hookimpl
def add_options(parser):
    _register_ocr_engine_choice(parser)
    appleocr_options = parser.add_argument_group("Apple OCR", "Apple Vision OCR options")
    appleocr_options.add_argument(
        "--appleocr-disable-correction",
        action="store_true",
        help="Disable language correction in Apple Vision OCR (default: False)",
        default=False,
    )
    appleocr_options.add_argument(
        "--appleocr-recognition-mode",
        choices=["fast", "accurate", "livetext"],
        default="livetext" if livetext_supported else "accurate",
        help=(
            "Recognition mode for Apple Vision OCR (default: accurate for macOS 12 "
            "and earlier, livetext for macOS 13 and later)"
        ),
    )


@hookimpl
def check_options(options):
    if options.languages:
        if is_undetermined_language(options):
            if options.appleocr_recognition_mode == "livetext":
                raise ExitCodeException(
                    15, "Language detection is not supported by LiveText mode in Apple OCR"
                )
        else:
            supported_languages = AppleOCREngine.languages(options)
            for lang in options.languages:
                if "+" in lang:
                    raise ExitCodeException(
                        15, "Language combination with '+' is not supported by Apple OCR."
                    )
                if lang not in supported_languages:
                    raise ExitCodeException(
                        15,
                        f"Language '{lang}' is not supported by Apple OCR (supported in "
                        f"{options.appleocr_recognition_mode} mode: "
                        f"{', '.join(supported_languages)}). Use 'und' for undetermined "
                        "language.",
                    )
                if lang == "und":
                    raise ExitCodeException(
                        15,
                        "Undetermined language 'und' can only be used as the sole language. "
                        'Use a specific language code instead of "und" when specifying '
                        "multiple languages.",
                    )

    if options.pdf_renderer == "auto":
        options.pdf_renderer = "sandwich"


class AppleOCREngine(OcrEngine):
    """Implements OCR with Apple Vision Framework."""

    @staticmethod
    def version():
        return __version__

    @staticmethod
    def creator_tag(options):
        os_version = platform.mac_ver()[0]
        return f"AppleOCR Plugin {AppleOCREngine.version()} (on macOS {os_version})"

    def __str__(self):
        return f"AppleOCR Plugin {AppleOCREngine.version()}"

    @staticmethod
    def languages(options):
        if options.appleocr_recognition_mode == "livetext":
            return supported_languages_livetext
        elif options.appleocr_recognition_mode == "accurate":
            return supported_languages_accurate + ["und"]
        else:
            return supported_languages_fast + ["und"]

    @staticmethod
    def get_orientation(input_file, options):
        return tesseract.get_orientation(
            input_file,
            engine_mode=options.tesseract_oem,
            timeout=options.tesseract_non_ocr_timeout,
        )

    @staticmethod
    def get_deskew(input_file, options) -> float:
        return tesseract.get_deskew(
            input_file,
            languages=[] if is_undetermined_language(options) else options.languages,
            engine_mode=options.tesseract_oem,
            timeout=options.tesseract_non_ocr_timeout,
        )

    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options):
        logging.debug("Starting OCR with Apple Vision Framework (hOCR renderer)...")

        ocr_result, width, height, _ = perform_ocr(Path(input_file), options)

        plaintext = "\n".join(tb.text for tb in ocr_result)

        hocr = build_hocr_document(ocr_result, width, height)
        with open(output_hocr, "w", encoding="utf-8") as f:
            f.write(hocr)
        with open(output_text, "w", encoding="utf-8") as f:
            f.write(plaintext)

    @staticmethod
    def generate_pdf(input_file, output_pdf, output_text, options):
        logging.debug("Starting OCR with Apple Vision Framework (sandwich renderer)...")

        (
            res,
            w,
            h,
            dpi,
        ) = perform_ocr(Path(input_file), options)
        plaintext = "\n".join(tb.text for tb in res)

        generate_pdf(dpi, w, h, 1.0, res, Path(output_pdf))

        with open(output_text, "w", encoding="utf-8") as f:
            f.write(plaintext)

    @staticmethod
    def supports_generate_ocr() -> bool:
        return True

    @staticmethod
    def generate_ocr(input_file, options, page_number=0):
        logging.debug("Starting OCR with Apple Vision Framework (generate_ocr API)...")

        res, w, h, dpi = perform_ocr(Path(input_file), options)
        plaintext = "\n".join(tb.text for tb in res)

        page = build_ocr_tree(res, w, h, dpi, page_number)
        return page, plaintext


if Version(ocrmypdf.__version__) >= Version("17.0.0"):

    @hookimpl
    def get_ocr_engine(options):
        if options is not None:
            ocr_engine = getattr(options, "ocr_engine", "auto")
            log.debug(f"Specified OCR engine: {ocr_engine}")
            if ocr_engine not in ("auto", OCR_ENGINE_NAME):
                return None
        log.debug("  Using AppleOCR engine")
        return AppleOCREngine()

else:

    @hookimpl
    def get_ocr_engine():
        log.debug("Using AppleOCR engine")
        return AppleOCREngine()
