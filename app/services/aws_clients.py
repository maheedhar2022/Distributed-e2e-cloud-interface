from typing import Any, Dict
import boto3
from botocore.config import Config as BotoConfig

from app.config import Settings


class AWSClientBundle:
    """Provides Boto3 clients/resources with local-mode safety guards."""

    def __init__(self, settings: Settings) -> None:
        settings.validate_safety()
        self.settings = settings
        kwargs: Dict[str, Any] = {
            "region_name": settings.aws_region,
            "config": BotoConfig(
                retries={"max_attempts": 3, "mode": "standard"},
                s3={"addressing_style": "path"},
            ),
        }
        if settings.is_local:
            kwargs["endpoint_url"] = settings.aws_endpoint_url
            kwargs["aws_access_key_id"] = settings.aws_access_key_id or "test"
            kwargs["aws_secret_access_key"] = settings.aws_secret_access_key or "test"

        self.sqs = boto3.client("sqs", **kwargs)
        self.s3 = boto3.client("s3", **kwargs)
        self.sns = boto3.client("sns", **kwargs)
        self.dynamodb_client = boto3.client("dynamodb", **kwargs)
        self.dynamodb = boto3.resource("dynamodb", **kwargs)
