"""Tests for input and output image validation."""

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from backend.utils import (
    ImageInfo, ImageValidationError, OutputValidationError, validate_image,
    validate_translation_output,
)


IMAGE_SIZE = (24, 18)


def test_unchanged_pixels_are_rejected_after_lossless_reencoding(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "output.webp"
    with Image.new("RGB", IMAGE_SIZE, "red") as image:
        image.save(source)
        image.save(output, lossless=True)
    with pytest.raises(OutputValidationError) as failure:
        validate_translation_output(source, output)
    assert failure.value.code == "UNCHANGED_OUTPUT"
    assert failure.value.evidence["byte_identical"] is False
    assert failure.value.evidence["pixels_identical"] is True


def test_changed_output_records_dimensions_and_checksum(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "output.png"
    with Image.new("RGB", IMAGE_SIZE, "red") as image:
        image.save(source)
    with Image.new("RGB", (12, 9), "blue") as image:
        image.save(output)
    result, evidence = validate_translation_output(source, output)
    assert (result.width, result.height) == (12, 9)
    assert evidence["dimensions_changed"] is True
    assert evidence["original_sha256"] != evidence["output_sha256"]


def test_accepts_a_bilinear_browser_preview_of_fine_text_edges(tmp_path):
    source = tmp_path / "original.png"
    output = tmp_path / "translated.png"
    Image.new("L", (256, 128), 255).save(source)
    with Image.new("L", (256, 128), 255) as rendered:
        for x in range(0, rendered.width, 8):
            rendered.paste(0, (x, 0, x + 3, rendered.height))
        rendered.save(output)
        with BytesIO() as sample:
            rendered.resize((91, 46), Image.Resampling.BILINEAR).save(sample, format="PNG")
            _, evidence = validate_translation_output(source, output, preview=sample.getvalue())
    assert evidence["preview_matches_download"] is True


def _write_image(path: Path, image_format: str) -> None:
    with Image.new("RGB", IMAGE_SIZE, "red") as image:
        image.save(path, format=image_format)


@pytest.mark.parametrize(
    ("extension", "image_format"),
    [(".jpg", "JPEG"), (".JPEG", "JPEG"), (".png", "PNG"), (".webp", "WEBP")],
)
def test_validate_image_returns_metadata(
    tmp_path: Path, extension: str, image_format: str
) -> None:
    path = tmp_path / f"poster{extension}"
    _write_image(path, image_format)

    assert validate_image(path) == ImageInfo(
        format=image_format,
        width=IMAGE_SIZE[0],
        height=IMAGE_SIZE[1],
        size_bytes=path.stat().st_size,
        frame_count=1,
    )


@pytest.mark.parametrize(("extension", "image_format"), [(".png", "PNG"), (".webp", "WEBP")])
def test_validate_image_counts_animation_frames(
    tmp_path: Path, extension: str, image_format: str
) -> None:
    path = tmp_path / f"banner{extension}"
    with (
        Image.new("RGB", IMAGE_SIZE, "red") as first,
        Image.new("RGB", IMAGE_SIZE, "blue") as second,
    ):
        first.save(path, format=image_format, save_all=True, append_images=[second], duration=100)

    assert validate_image(path).frame_count == 2


def test_validate_image_detects_format_of_temporary_download(tmp_path: Path) -> None:
    path = tmp_path / "translation.part"
    _write_image(path, "PNG")

    assert validate_image(path, require_matching_extension=False).format == "PNG"


def test_validate_image_rejects_unsupported_extension(tmp_path: Path) -> None:
    path = tmp_path / "poster.part"
    _write_image(path, "PNG")

    with pytest.raises(ImageValidationError, match="expected a JPG, JPEG, PNG, or WebP file"):
        validate_image(path)


def test_validate_image_rejects_mismatched_extension(tmp_path: Path) -> None:
    path = tmp_path / "poster.jpg"
    _write_image(path, "PNG")

    with pytest.raises(ImageValidationError, match="contains PNG but its extension requires JPEG"):
        validate_image(path)


def test_validate_image_rejects_unsupported_download_format(tmp_path: Path) -> None:
    path = tmp_path / "translation.part"
    _write_image(path, "GIF")

    with pytest.raises(ImageValidationError, match="could not decode"):
        validate_image(path, require_matching_extension=False)


def test_validate_image_rejects_html_download(tmp_path: Path) -> None:
    path = tmp_path / "translation.part"
    path.write_text("<html><body>Download failed</body></html>", encoding="utf-8")

    with pytest.raises(ImageValidationError, match="could not decode"):
        validate_image(path, require_matching_extension=False)


def test_validate_image_rejects_truncated_jpeg(tmp_path: Path) -> None:
    path = tmp_path / "poster.jpg"
    _write_image(path, "JPEG")
    path.write_bytes(path.read_bytes()[:-12])

    with pytest.raises(ImageValidationError, match="could not decode"):
        validate_image(path)


def test_validate_image_rejects_invalid_png_checksum(tmp_path: Path) -> None:
    path = tmp_path / "poster.png"
    _write_image(path, "PNG")
    contents = bytearray(path.read_bytes())
    chunk_type_offset = contents.index(b"IDAT")
    data_length = int.from_bytes(contents[chunk_type_offset - 4:chunk_type_offset], "big")
    checksum_offset = chunk_type_offset + len(b"IDAT") + data_length
    contents[checksum_offset] ^= 1
    path.write_bytes(contents)

    with pytest.raises(ImageValidationError, match="could not decode"):
        validate_image(path)


def test_validate_image_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ImageValidationError, match="file not found"):
        validate_image(tmp_path / "missing.png")


def test_validate_image_enforces_pillow_pixel_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "poster.png"
    _write_image(path, "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    with pytest.raises(ImageValidationError, match="exceeds Pillow's pixel limit"):
        validate_image(path)
