"""Agent image upload storage (filesystem under HM_IMAGES_DIR)."""
import os
import re
import tempfile
from pathlib import Path
from typing import AsyncIterator

from . import config, db
from .core import IMAGE_RE, NotFound, ValidationError, norm_mac, upsert_host

ARTIFACT_RE = re.compile(
    r"^(manifest\.json|[a-z0-9][a-z0-9._-]*\.(partclone|raw)\.zst)$"
)


def images_root() -> Path:
    return Path(config.IMAGES_DIR)


def validate_artifact(name: str) -> str:
    name = name.strip()
    if not ARTIFACT_RE.match(name):
        raise ValidationError("bad artifact name")
    if ".." in name or "/" in name or "\\" in name:
        raise ValidationError("bad artifact name")
    return name


def image_dir(image: str) -> Path:
    if not IMAGE_RE.match(image):
        raise ValidationError("bad image name")
    return images_root() / image


def check_upload_request(mac: str, image: str, artifact: str, ip: str = "") -> None:
    """Validate upload and open a DB connection in the caller's thread (for async routes)."""
    conn = db.connect()
    try:
        with db.tx(conn):
            check_upload(conn, mac, image, artifact, ip)
    finally:
        conn.close()


def check_upload(conn, mac: str, image: str, artifact: str, ip: str = "") -> str:
    """Validate upload request; register host by MAC if needed (same as other agent APIs)."""
    m = norm_mac(mac)
    if not m:
        raise ValidationError("bad mac")
    upsert_host(conn, m, ip)
    validate_artifact(artifact)
    if not IMAGE_RE.match(image):
        raise ValidationError("bad image name")
    return m


async def save_artifact(image: str, artifact: str, chunks: AsyncIterator[bytes]) -> int:
    """Stream body to disk. Caller must run check_upload() first."""
    dest_dir = image_dir(image)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / artifact
    nbytes = 0
    fd, tmp = tempfile.mkstemp(prefix=f".{artifact}.", dir=dest_dir)
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        with open(tmp_path, "wb") as f:
            async for chunk in chunks:
                if chunk:
                    nbytes += len(chunk)
                    max_b = config.UPLOAD_MAX_BYTES
                    if max_b and nbytes > max_b:
                        raise ValidationError("artifact too large")
                    f.write(chunk)
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return nbytes


def artifact_path(image: str, artifact: str) -> Path:
    validate_artifact(artifact)
    if not IMAGE_RE.match(image):
        raise ValidationError("bad image name")
    path = image_dir(image) / artifact
    if not path.is_file():
        raise NotFound(f"missing artifact {artifact}")
    return path


def check_download_request(mac: str, image: str, artifact: str, ip: str = "") -> None:
    conn = db.connect()
    try:
        with db.tx(conn):
            check_upload(conn, mac, image, artifact, ip)
        artifact_path(image, artifact)
    finally:
        conn.close()