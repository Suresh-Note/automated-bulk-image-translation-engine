"""Shared utilities for image validation and file handling."""

from contextlib import ExitStack
from dataclasses import asdict, dataclass
from hashlib import file_digest
from io import BytesIO
from os import fstat
from pathlib import Path
import re
from shutil import copyfile, copyfileobj
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from PIL import Image, ImageChops, ImageOps, ImageSequence, ImageStat


_FORMAT_BY_SUFFIX = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}
_SUPPORTED_FORMATS = tuple(dict.fromkeys(_FORMAT_BY_SUFFIX.values()))
_EXTENSION_BY_FORMAT = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")


class ImageValidationError(Exception):
    """A file could not be used as a supported image."""


class OutputValidationError(ImageValidationError):
    def __init__(self, code: str, message: str, evidence: dict) -> None:
        super().__init__(message)
        self.code = code
        self.evidence = evidence


@dataclass(frozen=True, slots=True)
class ImageInfo:
    """Metadata from a verified and decoded image."""

    format: str
    width: int
    height: int
    size_bytes: int
    frame_count: int


def target_language_code(value: str) -> str:
    language = value.strip()
    if not _LANGUAGE_CODE.fullmatch(language):
        raise ValueError("Choose a Google Translate language code, such as en or fr.")
    return language


def translation_languages(source: str | None, target: str) -> tuple[str, str]:
    target_code = target_language_code(target)
    source_code = (
        "auto" if source is None or source.strip().casefold() == "auto"
        else target_language_code(source)
    )
    if source_code.casefold() == target_code.casefold():
        raise ValueError("Choose a different target language when setting an explicit source.")
    return source_code, target_code


def supported_image_name(name: str) -> bool:
    return Path(name).suffix.lower() in _FORMAT_BY_SUFFIX


def output_image_name(original: Path, image_format: str) -> str:
    if _FORMAT_BY_SUFFIX.get(original.suffix.lower()) == image_format:
        return original.name
    return f"{original.stem}{_EXTENSION_BY_FORMAT[image_format]}"


def available_translations(images: list[dict], *, approved_only: bool = False) -> list[dict]:
    return [
        item for item in images
        if item["status"] in {"needs_review", "succeeded", "reused"} and item["output_path"]
        and (not approved_only or (item["status"] in {"succeeded", "reused"} and item["reviewed_at"]))
    ]


def unique_png_name(filename: str, used: set[str]) -> str:
    stem = Path(filename).stem
    name, suffix = f"{stem}.png", 2
    while name.casefold() in used:
        name = f"{stem}_{suffix}.png"
        suffix += 1
    used.add(name.casefold())
    return name


def save_png(source: Path, destination: BinaryIO) -> None:
    with source.open("rb") as input_file, Image.open(input_file) as image:
        if image.format == "PNG":
            input_file.seek(0)
            copyfileobj(input_file, destination)
            return

        frames = []
        durations = []
        with ExitStack() as resources:
            for frame in ImageSequence.Iterator(image):
                oriented = resources.enter_context(ImageOps.exif_transpose(frame))
                mode = "RGBA" if oriented.has_transparency_data else "RGB"
                frames.append(resources.enter_context(oriented.convert(mode)))
                durations.append(frame.info.get("duration", 0))
            options = {}
            if len(frames) > 1:
                options = {
                    "save_all": True,
                    "append_images": frames[1:],
                    "duration": durations,
                    "loop": image.info.get("loop", 0),
                }
            frames[0].save(destination, format="PNG", **options)


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def copy_image_atomically(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as temporary:
        staged = Path(temporary.name)
    try:
        copyfile(source, staged)
        staged.replace(destination)
    finally:
        staged.unlink(missing_ok=True)


def validate_image(
    path: str | Path, *, require_matching_extension: bool = True
) -> ImageInfo:
    """Verify image contents and return metadata.

    Set require_matching_extension to False for a download saved to a temporary
    filename. The image must still decode as JPEG, PNG, or WebP.
    """
    image_path = Path(path)
    expected_format = _FORMAT_BY_SUFFIX.get(image_path.suffix.lower())
    if require_matching_extension and expected_format is None:
        raise ImageValidationError(
            f"{image_path.name}: expected a JPG, JPEG, PNG, or WebP file."
        )

    try:
        with image_path.open("rb") as source:
            size_bytes = fstat(source.fileno()).st_size
            with Image.open(source, formats=_SUPPORTED_FORMATS) as image:
                image_format = image.format
                if image_format is None or image_format not in _SUPPORTED_FORMATS:
                    raise ImageValidationError(
                        f"{image_path.name}: unsupported image format {image_format!r}."
                    )
                if require_matching_extension and image_format != expected_format:
                    raise ImageValidationError(
                        f"{image_path.name}: the file contains {image_format} "
                        f"but its extension requires {expected_format}."
                    )
                width, height = image.size
                image.verify()

            # Pillow requires a new image object to decode after verify().
            source.seek(0)
            with Image.open(source, formats=_SUPPORTED_FORMATS) as image:
                frame_count = getattr(image, "n_frames", 1)
                for frame_index in range(frame_count):
                    image.seek(frame_index)
                    image.load()
    except FileNotFoundError as error:
        raise ImageValidationError(f"{image_path.name}: file not found.") from error
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ImageValidationError(
            f"{image_path.name}: image exceeds Pillow's pixel limit."
        ) from error
    except (EOFError, OSError, SyntaxError, ValueError) as error:
        raise ImageValidationError(
            f"{image_path.name}: could not decode a complete JPEG, PNG, or WebP image."
        ) from error

    return ImageInfo(image_format, width, height, size_bytes, frame_count)


def _rendered_frame(image: Image.Image) -> Image.Image:
    with ImageOps.exif_transpose(image) as oriented:
        return oriented.convert("RGBA")


def _same_pixels(source: Path, output: Path, frame_count: int) -> bool:
    with Image.open(source) as original, Image.open(output) as result:
        for index in range(frame_count):
            original.seek(index)
            result.seek(index)
            with _rendered_frame(original) as left, _rendered_frame(result) as right:
                if left.size != right.size:
                    return False
                with ImageChops.difference(left, right) as delta:
                    if delta.getbbox(alpha_only=False) is not None:
                        return False
    return True


def _preview_matches(output: Path, preview: bytes) -> bool:
    with Image.open(BytesIO(preview)) as snapshot, Image.open(output) as result:
        with _rendered_frame(result) as rendered:
            if abs((snapshot.width / snapshot.height) / (rendered.width / rendered.height) - 1) > 0.02:
                return False
            with snapshot.convert("RGBA") as frame:
                # Canvas downsampling varies by browser. Compare both renderings at the same tolerance.
                for resampling in (Image.Resampling.BILINEAR, Image.Resampling.LANCZOS):
                    with rendered.resize(snapshot.size, resampling) as scaled:
                        with ImageChops.difference(frame, scaled) as delta:
                            if max(ImageStat.Stat(delta).mean) <= 3:
                                return True
            return False


def validate_translation_output(
    source: Path, output: Path, *, preview: bytes | None = None,
    require_matching_extension: bool = True,
) -> tuple[ImageInfo, dict]:
    """Compare the source and candidate before the candidate enters visual review."""
    original = validate_image(source)
    evidence = {
        "original_sha256": sha256_file(source),
        "output_sha256": sha256_file(output),
        "original_image": asdict(original),
    }
    try:
        translated = validate_image(output, require_matching_extension=require_matching_extension)
    except ImageValidationError as error:
        raise OutputValidationError(
            "DOWNLOAD_FAILED", "Google Translate returned an invalid image.", evidence
        ) from error
    evidence["output_image"] = asdict(translated)
    evidence["dimensions_changed"] = (original.width, original.height) != (
        translated.width, translated.height
    )
    identical = evidence["original_sha256"] == evidence["output_sha256"]
    evidence["byte_identical"] = identical
    evidence["pixels_identical"] = identical or (
        original.frame_count == translated.frame_count
        and _same_pixels(source, output, original.frame_count)
    )
    if evidence["pixels_identical"]:
        raise OutputValidationError(
            "UNCHANGED_OUTPUT", "The downloaded image has the same pixels as the input.", evidence
        )
    if preview is not None:
        try:
            matches = _preview_matches(output, preview)
        except (OSError, ValueError) as error:
            raise OutputValidationError(
                "DOWNLOAD_FAILED", "The translated preview could not be decoded.", evidence
            ) from error
        evidence["preview_matches_download"] = matches
        if not matches:
            raise OutputValidationError(
                "DOWNLOAD_FAILED", "The downloaded image differs from the translated preview.", evidence
            )
    return translated, evidence
