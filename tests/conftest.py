import os
import pytest
from moto import mock_aws

# Ensure mock_aws() runs in-memory without hitting an external HTTP endpoint
os.environ.pop("AWS_ENDPOINT_URL", None)
os.environ["APP_ENV"] = "cloud"
os.environ["AWS_REGION"] = "us-east-1"
os.environ["AWS_ACCESS_KEY_ID"] = "mock-test-key"
os.environ["AWS_SECRET_ACCESS_KEY"] = "mock-test-secret"


@pytest.fixture
def aws_env(monkeypatch):
    """Spin up isolated in-memory Moto AWS services and initialize all RelayGrid resources."""
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        from app.config import Settings
        from app.services.aws_clients import AWSClientBundle
        from infra.init_aws import (
            ensure_dynamodb_tables,
            ensure_s3_bucket,
            ensure_sns_topic_and_subscription,
            ensure_sqs_queues,
        )

        # In mock_aws(), boto3 should NOT hit an external HTTP endpoint_url
        settings = Settings(app_env="cloud", secret_key="test-session-secret", admin_api_key="test-admin-key", aws_access_key_id=None, aws_secret_access_key=None, aws_endpoint_url=None, edge_api_keys=["test-edge-key"])
        clients = AWSClientBundle(settings)
        queues = ensure_sqs_queues(clients, settings)
        ensure_dynamodb_tables(clients, settings)
        ensure_s3_bucket(clients, settings)
        topic_arn = ensure_sns_topic_and_subscription(clients, settings, queues["alert_queue_arn"])

        yield {
            "settings": settings,
            "clients": clients,
            "queues": queues,
            "topic_arn": topic_arn,
        }
