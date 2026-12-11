"""S3 storage for /report attachments (screenshots, logs, etc.).

Discord CDN URLs expire, and committing binaries into GitHub repos via the
Contents API required a broad PAT. Instead, attachments are stored in a
private S3 bucket and the issue body references the exact S3 path.

The bucket name comes from the REPORT_ASSETS_BUCKET env var; with it unset,
attachments are not stored, the upload returns an error (callers log it) and
the issue keeps the Discord attachment link. Credentials
come from the standard boto3 chain (on EC2, the instance profile).
"""

import asyncio
import logging
import os
import re
import time
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def get_bucket() -> str:
    return os.getenv("REPORT_ASSETS_BUCKET", "").strip()


def build_asset_key(repo: Optional[str], filename: str) -> str:
    """Build a unique, sanitized S3 key for a report attachment."""
    safe_name = _SAFE_CHARS.sub("_", filename).strip("._") or "attachment"
    if repo and "/" in repo:
        owner, name = repo.split("/", 1)
        prefix = f"{_SAFE_CHARS.sub('_', owner.lower())}/{_SAFE_CHARS.sub('_', name.lower())}"
    else:
        prefix = _SAFE_CHARS.sub("_", (repo or "unrouted").lower())
    timestamp = int(time.time() * 1000)
    return f"reports/{prefix}/{timestamp}_{safe_name}"


def _guess_content_type(filename: str) -> str:
    import mimetypes

    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


async def upload_report_asset(
    data: bytes,
    filename: str,
    *,
    repo: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Upload a report attachment to the private assets bucket.

    Args:
        data: File content
        filename: Original filename (sanitized for the key)
        repo: Target "owner/repo" the report is for, used as key prefix

    Returns:
        (s3_uri, error). On success error is None; on failure s3_uri is None.
    """
    bucket = get_bucket()
    if not bucket:
        logger.warning("Report attachment not stored: REPORT_ASSETS_BUCKET is not set")
        return None, "Attachment storage is not configured (REPORT_ASSETS_BUCKET is not set)."
    key = build_asset_key(repo, filename)

    def _put() -> None:
        import boto3

        boto3.client("s3").put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=_guess_content_type(filename),
        )

    try:
        await asyncio.to_thread(_put)
        s3_uri = f"s3://{bucket}/{key}"
        logger.info(f"Uploaded report asset: {s3_uri}")
        return s3_uri, None
    except Exception as e:
        logger.error(f"Failed to upload report asset {filename} to s3://{bucket}: {e}")
        return None, str(e)
