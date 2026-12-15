"""Agent image upload storage (filesystem under HM_IMAGES_DIR)."""
import os
import re
import tempfile
from pathlib import Path
from typing import AsyncIterator

from . import config
from .core import IMAGE_RE, ValidationError, norm_mac, NotFound

ARTIFACT_RE = re.compile(
    r"^(manifest\.json|[a-z0-9][a-z0-9.-]*\.partclone\.zst)$"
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


def require_host(conn, mac: str) -> str:
    m = norm_mac(mac)
    if not m:
        raise ValidationError("bad mac")
    row = conn.execute("SELECT id FROM hosts WHERE mac=?", (m,)).fetchone()
    if row is None:
        raise NotFound("unknown host")
    return m


def check_upload(conn, mac: str, image: str, artifact: str) -> None:
    require_host(conn, mac)
    validate_artifact(artifact)
    if not IMAGE_RE.match(image):
        raise ValidationError("bad image name")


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