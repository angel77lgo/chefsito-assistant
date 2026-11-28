import io
import os
from datetime import timedelta
from functools import lru_cache
from typing import Optional
from minio import Minio


@lru_cache(maxsize=1)
def get_minio_client() -> Minio:
    endpoint = os.environ["MINIO_ENDPOINT"]
    access_key = os.environ["MINIO_ACCESS_KEY"]
    secret_key = os.environ["MINIO_SECRET_KEY"]
    secure = os.environ.get("MINIO_SECURE", "False").lower() in ("true", "1", "yes")
    return Minio(
        endpoint=endpoint,
        access_key=access_key,
        secret_key=secret_key,
        secure=secure,
    )


def get_default_bucket() -> str:
    return os.environ.get("MINIO_BUCKET", "chefsito")


def ensure_bucket_exists(bucket_name: Optional[str] = None) -> str:
    client = get_minio_client()
    bucket = bucket_name or get_default_bucket()
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
    return bucket


def upload_bytes(
    *,
    object_name: str,
    data: bytes,
    content_type: str = "application/octet-stream",
    bucket_name: Optional[str] = None,
) -> str:
    client = get_minio_client()
    bucket = ensure_bucket_exists(bucket_name)
    client.put_object(
        bucket_name=bucket,
        object_name=object_name,
        data=io.BytesIO(data),
        length=len(data),
        content_type=content_type,
    )
    return object_name


def get_presigned_url(
    *,
    object_name: str,
    expires_seconds: int = 3600,
    bucket_name: Optional[str] = None,
) -> str:
    client = get_minio_client()
    bucket = bucket_name or get_default_bucket()
    return client.presigned_get_object(
        bucket_name=bucket,
        object_name=object_name,
        expires=timedelta(seconds=expires_seconds),
    )
