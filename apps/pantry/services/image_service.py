import uuid
from apps.pantry.models import User, UserImage
from config.storage import get_presigned_url, upload_bytes


class InvalidImageError(Exception):
    """Raised when an uploaded file is not a valid supported image."""


class ImageTooLargeError(Exception):
    """Raised when an uploaded image exceeds the maximum allowed size."""


ALLOWED_IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}
MAX_IMAGE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB


def _detect_image_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def process_image(*, prefix: str, data: bytes, content_type: str | None) -> dict:
    """
    Validates that the uploaded bytes are a supported image and stores them in MinIO.
    """
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise InvalidImageError("Only image files (JPEG, PNG, WEBP, GIF) are allowed.")

    if not data:
        raise InvalidImageError("Empty file is not allowed.")

    if len(data) > MAX_IMAGE_SIZE_BYTES:
        raise ImageTooLargeError("Image exceeds the 10 MB size limit.")

    detected_type = _detect_image_type(data)
    if detected_type is None or detected_type != content_type:
        raise InvalidImageError("Invalid or corrupted image file.")

    ext = ALLOWED_IMAGE_TYPES[detected_type]
    object_name = f"{prefix}/{uuid.uuid4().hex}.{ext}"

    upload_bytes(
        object_name=object_name,
        data=data,
        content_type=detected_type,
    )

    return {
        "object_name": object_name,
        "url": get_presigned_url(object_name=object_name),
        "content_type": detected_type,
        "size": len(data),
    }


def upload_user_image(*, user: User, data: bytes, content_type: str | None) -> dict:
    """Store an image under the user's prefix and record its URL."""
    result = process_image(prefix=f"users/{user.id}", data=data, content_type=content_type)
    UserImage.objects.create(user=user, url=result["url"])
    return result
