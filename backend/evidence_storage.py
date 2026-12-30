import hashlib
import io
import logging
import os
import re
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from starlette.datastructures import UploadFile


logger = logging.getLogger("uvicorn.error")

MAX_EVIDENCE_FILES = 3
MAX_EVIDENCE_FILE_SIZE_BYTES = 5 * 1024 * 1024
MAX_EVIDENCE_REQUEST_SIZE_BYTES = (
    MAX_EVIDENCE_FILES * MAX_EVIDENCE_FILE_SIZE_BYTES + 1024 * 1024
)
MAX_EVIDENCE_IMAGE_PIXELS = 40_000_000

_BACKEND_DIR = Path(__file__).resolve().parent
_configured_storage_dir = os.getenv("EVIDENCE_STORAGE_DIR")
EVIDENCE_STORAGE_DIR = (
    Path(_configured_storage_dir).expanduser()
    if _configured_storage_dir
    else _BACKEND_DIR / "private_evidence"
)
if not EVIDENCE_STORAGE_DIR.is_absolute():
    EVIDENCE_STORAGE_DIR = _BACKEND_DIR / EVIDENCE_STORAGE_DIR

_SUPPORTED_FORMATS = {
    ".jpg": ("JPEG", "image/jpeg", ".jpg"),
    ".jpeg": ("JPEG", "image/jpeg", ".jpg"),
    ".png": ("PNG", "image/png", ".png"),
    ".webp": ("WEBP", "image/webp", ".webp"),
}
_STORAGE_NAME_PATTERN = re.compile(r"^[a-f0-9]{32}\.(?:jpg|png|webp)$")


@dataclass(frozen=True)
class PreparedEvidence:
    content: bytes
    content_type: str
    extension: str
    sha256: str
    # E04: small, validated subset of capture metadata extracted from the
    # original upload before Pillow re-encodes and strips metadata. Never
    # expose this mapping directly in public responses.
    capture_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StoredEvidence:
    storage_name: str
    content_type: str
    file_size: int
    sha256: str
    capture_metadata: dict[str, Any] = field(default_factory=dict)


_EXIF_DATETIME_TAGS = (0x9003, 0x9004, 0x0132)  # DateTimeOriginal, Digitized, DateTime
_EXIF_GPS_IFD_TAG = 0x8825
_EXIF_GPS_LAT_REF = 1
_EXIF_GPS_LAT = 2
_EXIF_GPS_LON_REF = 3
_EXIF_GPS_LON = 4


def _coerce_exif_datetime(value: Any) -> str | None:
    """Return a UTC ISO timestamp from a limited EXIF datetime value."""
    if isinstance(value, bytes):
        try:
            value = value.decode("ascii", errors="ignore")
        except Exception:
            return None
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\x00", "")
    for pattern in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            parsed = datetime.strptime(text[:19], pattern)
        except ValueError:
            continue
        return parsed.replace(tzinfo=timezone.utc).isoformat()
    return None


def _coerce_gps_degrees(value: Any) -> float | None:
    try:
        if isinstance(value, (tuple, list)):
            parts = [float(part) for part in value]
            if not parts:
                return None
            degrees = parts[0]
            if len(parts) > 1:
                degrees += parts[1] / 60.0
            if len(parts) > 2:
                degrees += parts[2] / 3600.0
            return degrees
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _extract_capture_metadata(image: Image.Image) -> dict[str, Any]:
    """Extract only non-identifying timestamp/GPS fields from untrusted EXIF.

    Failure to parse metadata is treated as absent metadata, never as evidence
    of tampering. The caller stores this mapping privately and E04 compares it
    only to produce an advisory verification outcome.
    """
    metadata: dict[str, Any] = {}
    try:
        exif = image.getexif()
    except Exception:
        return metadata
    if not exif:
        return metadata

    for tag in _EXIF_DATETIME_TAGS:
        captured_at = _coerce_exif_datetime(exif.get(tag))
        if captured_at:
            metadata["captured_at"] = captured_at
            break

    try:
        gps_ifd = exif.get_ifd(_EXIF_GPS_IFD_TAG) or {}
    except Exception:
        gps_ifd = {}
    try:
        latitude = _coerce_gps_degrees(gps_ifd.get(_EXIF_GPS_LAT))
        longitude = _coerce_gps_degrees(gps_ifd.get(_EXIF_GPS_LON))
        if latitude is not None:
            lat_ref = gps_ifd.get(_EXIF_GPS_LAT_REF)
            if isinstance(lat_ref, bytes):
                lat_ref = lat_ref.decode("ascii", errors="ignore")
            if isinstance(lat_ref, str) and lat_ref.strip().upper().startswith("S"):
                latitude = -abs(latitude)
        if longitude is not None:
            lon_ref = gps_ifd.get(_EXIF_GPS_LON_REF)
            if isinstance(lon_ref, bytes):
                lon_ref = lon_ref.decode("ascii", errors="ignore")
            if isinstance(lon_ref, str) and lon_ref.strip().upper().startswith("W"):
                longitude = -abs(longitude)
        if (
            latitude is not None
            and longitude is not None
            and -90.0 <= latitude <= 90.0
            and -180.0 <= longitude <= 180.0
        ):
            metadata["latitude"] = round(latitude, 6)
            metadata["longitude"] = round(longitude, 6)
    except Exception:
        pass
    return metadata


async def prepare_evidence_uploads(uploads: list[UploadFile]) -> list[PreparedEvidence]:
    if len(uploads) > MAX_EVIDENCE_FILES:
        raise HTTPException(
            status_code=413,
            detail=f"A maximum of {MAX_EVIDENCE_FILES} photos may be uploaded.",
        )

    prepared = []
    for upload in uploads:
        filename = upload.filename or ""
        extension = Path(filename).suffix.lower()
        supported = _SUPPORTED_FORMATS.get(extension)
        if not supported:
            raise HTTPException(
                status_code=415,
                detail="Photos must be JPG, JPEG, PNG, or WEBP images.",
            )

        raw_content = await upload.read(MAX_EVIDENCE_FILE_SIZE_BYTES + 1)
        if len(raw_content) > MAX_EVIDENCE_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Each photo must be 5 MB or smaller.",
            )
        if not raw_content:
            raise HTTPException(status_code=422, detail="Uploaded photos cannot be empty.")

        expected_format, content_type, output_extension = supported
        provided_type = (upload.content_type or "").lower().split(";", 1)[0].strip()
        accepted_types = {content_type}
        if expected_format == "JPEG":
            accepted_types.add("image/jpg")
        if provided_type and provided_type not in accepted_types:
            raise HTTPException(
                status_code=415,
                detail="The photo file type does not match its image format.",
            )

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw_content)) as image:
                    if image.format != expected_format:
                        raise HTTPException(
                            status_code=415,
                            detail="The photo content does not match its file extension.",
                        )
                    width, height = image.size
                    if width * height > MAX_EVIDENCE_IMAGE_PIXELS:
                        raise HTTPException(
                            status_code=413,
                            detail="The photo dimensions exceed the allowed limit.",
                        )
                    image.verify()

                with Image.open(io.BytesIO(raw_content)) as image:
                    image.load()
                    capture_metadata = _extract_capture_metadata(image)
                    if expected_format == "JPEG":
                        clean_image = image.convert("RGB")
                    else:
                        clean_image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
                    output = io.BytesIO()
                    if expected_format in {"JPEG", "WEBP"}:
                        clean_image.save(
                            output,
                            format=expected_format,
                            optimize=True,
                            quality=88,
                        )
                    else:
                        clean_image.save(output, format=expected_format, optimize=True)
                    clean_image.close()
        except HTTPException:
            raise
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            UnidentifiedImageError,
            OSError,
            ValueError,
        ) as exc:
            raise HTTPException(
                status_code=415,
                detail="The uploaded file is not a valid supported image.",
            ) from exc

        clean_content = output.getvalue()
        if len(clean_content) > MAX_EVIDENCE_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail="The processed photo exceeds the 5 MB limit.",
            )
        prepared.append(
            PreparedEvidence(
                content=clean_content,
                content_type=content_type,
                extension=output_extension,
                sha256=hashlib.sha256(clean_content).hexdigest(),
                capture_metadata=capture_metadata,
            )
        )
    return prepared


def store_prepared_evidence(items: list[PreparedEvidence]) -> list[StoredEvidence]:
    if not items:
        return []

    storage_dir = EVIDENCE_STORAGE_DIR.resolve()
    storage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(storage_dir, 0o700)
    stored = []
    partial_path = None
    try:
        for item in items:
            storage_name = f"{uuid4().hex}{item.extension}"
            path = storage_dir / storage_name
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            partial_path = path
            with os.fdopen(descriptor, "wb") as target:
                target.write(item.content)
            stored.append(
                StoredEvidence(
                    storage_name=storage_name,
                    content_type=item.content_type,
                    file_size=len(item.content),
                    sha256=item.sha256,
                    capture_metadata=dict(item.capture_metadata),
                )
            )
            partial_path = None
    except OSError:
        if partial_path is not None:
            try:
                partial_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(
                    "Could not remove incomplete evidence file (%s).",
                    type(exc).__name__,
                )
        remove_stored_evidence(stored)
        raise
    return stored


def get_evidence_path(storage_name: str) -> Path:
    if not _STORAGE_NAME_PATTERN.fullmatch(storage_name):
        raise FileNotFoundError("Evidence file not found.")
    root = EVIDENCE_STORAGE_DIR.resolve()
    path = (root / storage_name).resolve()
    if path.parent != root or not path.is_file():
        raise FileNotFoundError("Evidence file not found.")
    return path


def remove_stored_evidence(items: list[StoredEvidence]) -> None:
    root = EVIDENCE_STORAGE_DIR.resolve()
    for item in items:
        try:
            path = get_evidence_path(item.storage_name)
            if path.parent == root:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "Could not remove unreferenced evidence file (%s).",
                type(exc).__name__,
            )


class EvidenceRequestSizeLimitMiddleware:
    def __init__(self, app, max_body_size: int = MAX_EVIDENCE_REQUEST_SIZE_BYTES):
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != "/grievances":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_type = headers.get(b"content-type", b"").split(b";", 1)[0].lower()
        if content_type != b"multipart/form-data":
            await self.app(scope, receive, send)
            return

        async def send_too_large():
            body = b'{"detail":"The total photo upload request exceeds the allowed size."}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})

        content_length = headers.get(b"content-length")
        if content_length:
            try:
                if int(content_length) > self.max_body_size:
                    await send_too_large()
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_size:
                    raise HTTPException(
                        status_code=413,
                        detail="The total photo upload request exceeds the allowed size.",
                    )
            return message

        await self.app(scope, limited_receive, send)
