import json
import logging
from typing import Dict
from botocore.exceptions import ClientError

from app.config import Settings, get_settings
from app.services.aws_clients import AWSClientBundle

logger = logging.getLogger(__name__)


def ensure_table_indexes(clients: AWSClientBundle, table_name: str, attr_defs: list, indexes: list) -> None:
    """Add missing secondary indexes to an existing table."""
    if not indexes:
        return
    description = clients.dynamodb_client.describe_table(TableName=table_name)["Table"]
    known = {index["IndexName"] for index in description.get("GlobalSecondaryIndexes", [])}
    missing = [index for index in indexes if index["IndexName"] not in known]
    if not missing:
        return
    new_attrs = []
    for index in missing:
        for key in index["KeySchema"]:
            attr = next(item for item in attr_defs if item["AttributeName"] == key["AttributeName"])
            if attr not in new_attrs:
                new_attrs.append(attr)
    clients.dynamodb_client.update_table(
        TableName=table_name,
        AttributeDefinitions=new_attrs,
        GlobalSecondaryIndexUpdates=[{"Create": index} for index in missing],
    )


def ensure_sqs_queues(clients: AWSClientBundle, settings: Settings) -> Dict[str, str]:
    """Create DLQ and main queue with redrive policy, visibility timeout, and long polling."""
    dlq_resp = clients.sqs.create_queue(
        QueueName=settings.sqs_dlq_name,
        Attributes={"MessageRetentionPeriod": "1209600"},
    )
    dlq_url = dlq_resp["QueueUrl"]
    dlq_attrs = clients.sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])
    dlq_arn = dlq_attrs["Attributes"]["QueueArn"]

    redrive_policy = json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"})
    main_resp = clients.sqs.create_queue(
        QueueName=settings.sqs_queue_name,
        Attributes={
            "VisibilityTimeout": "30",
            "ReceiveMessageWaitTimeSeconds": str(settings.worker_poll_wait_seconds),
            "MessageRetentionPeriod": "345600",
            "RedrivePolicy": redrive_policy,
        },
    )
    main_url = main_resp["QueueUrl"]

    # Local alert inbox queue for verifying SNS notifications locally
    alert_resp = clients.sqs.create_queue(QueueName=settings.sns_alert_queue_name)
    alert_url = alert_resp["QueueUrl"]
    alert_attrs = clients.sqs.get_queue_attributes(QueueUrl=alert_url, AttributeNames=["QueueArn"])

    return {
        "main_queue_url": main_url,
        "dlq_url": dlq_url,
        "dlq_arn": dlq_arn,
        "alert_queue_url": alert_url,
        "alert_queue_arn": alert_attrs["Attributes"]["QueueArn"],
    }


def ensure_dynamodb_tables(clients: AWSClientBundle, settings: Settings) -> None:
    """Idempotently create all DynamoDB tables."""
    table_specs = [
        (settings.ddb_events_table, [{"AttributeName": "event_id", "KeyType": "HASH"}], [{"AttributeName": "event_id", "AttributeType": "S"}, {"AttributeName": "owner_user_id", "AttributeType": "S"}, {"AttributeName": "ingested_at", "AttributeType": "S"}], [{"IndexName": "OwnerEventsIndex", "KeySchema": [{"AttributeName": "owner_user_id", "KeyType": "HASH"}, {"AttributeName": "ingested_at", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}]),
        (settings.ddb_device_state_table, [{"AttributeName": "device_id", "KeyType": "HASH"}], [{"AttributeName": "device_id", "AttributeType": "S"}, {"AttributeName": "owner_user_id", "AttributeType": "S"}], [{"IndexName": "OwnerDevicesIndex", "KeySchema": [{"AttributeName": "owner_user_id", "KeyType": "HASH"}, {"AttributeName": "device_id", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}]),
        (
            settings.ddb_attempts_table,
            [{"AttributeName": "event_id", "KeyType": "HASH"}, {"AttributeName": "attempt_id", "KeyType": "RANGE"}],
            [{"AttributeName": "event_id", "AttributeType": "S"}, {"AttributeName": "attempt_id", "AttributeType": "S"}],
            [],
        ),
        (settings.ddb_reconciliations_table, [{"AttributeName": "reconciliation_id", "KeyType": "HASH"}], [{"AttributeName": "reconciliation_id", "AttributeType": "S"}], []),
        (settings.ddb_audit_table, [{"AttributeName": "audit_id", "KeyType": "HASH"}], [{"AttributeName": "audit_id", "AttributeType": "S"}], []),
        (settings.ddb_users_table, [{"AttributeName": "email", "KeyType": "HASH"}], [{"AttributeName": "email", "AttributeType": "S"}], []),
        (settings.ddb_notifications_table, [{"AttributeName": "notification_id", "KeyType": "HASH"}], [{"AttributeName": "notification_id", "AttributeType": "S"}, {"AttributeName": "user_id", "AttributeType": "S"}, {"AttributeName": "created_at", "AttributeType": "S"}], [{"IndexName": "OwnerNotificationsIndex", "KeySchema": [{"AttributeName": "user_id", "KeyType": "HASH"}, {"AttributeName": "created_at", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}]),
    ]

    existing = set(clients.dynamodb_client.list_tables().get("TableNames", []))
    for table_name, key_schema, attr_defs, indexes in table_specs:
        try:
            if table_name not in existing:
                create_args = dict(
                    TableName=table_name,
                    KeySchema=key_schema,
                    AttributeDefinitions=attr_defs,
                    BillingMode="PAY_PER_REQUEST",
                )
                if indexes:
                    create_args["GlobalSecondaryIndexes"] = indexes
                clients.dynamodb_client.create_table(**create_args)
                clients.dynamodb_client.get_waiter("table_exists").wait(TableName=table_name)
            elif indexes:
                ensure_table_indexes(clients, table_name, attr_defs, indexes)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceInUseException":
                raise


def ensure_s3_bucket(clients: AWSClientBundle, settings: Settings) -> None:
    """Idempotently create the S3 archive bucket."""
    try:
        clients.s3.head_bucket(Bucket=settings.s3_bucket_name)
    except ClientError:
        if settings.aws_region == "us-east-1":
            clients.s3.create_bucket(Bucket=settings.s3_bucket_name)
        else:
            clients.s3.create_bucket(
                Bucket=settings.s3_bucket_name,
                CreateBucketConfiguration={"LocationConstraint": settings.aws_region},
            )


def ensure_sns_topic_and_subscription(
    clients: AWSClientBundle, settings: Settings, alert_queue_arn: str
) -> str:
    """Idempotently create SNS topic and subscribe the local SQS alert inbox."""
    topic_resp = clients.sns.create_topic(Name=settings.sns_topic_name)
    topic_arn = topic_resp["TopicArn"]

    existing_subs = clients.sns.list_subscriptions_by_topic(TopicArn=topic_arn).get("Subscriptions", [])
    already_subscribed = any(s.get("Endpoint") == alert_queue_arn for s in existing_subs)
    if not already_subscribed:
        clients.sns.subscribe(
            TopicArn=topic_arn,
            Protocol="sqs",
            Endpoint=alert_queue_arn,
        )
    return topic_arn


def init_all_resources(settings: Settings | None = None) -> Dict[str, str]:
    settings = settings or get_settings()
    clients = AWSClientBundle(settings)
    queues = ensure_sqs_queues(clients, settings)
    ensure_dynamodb_tables(clients, settings)
    ensure_s3_bucket(clients, settings)
    topic_arn = ensure_sns_topic_and_subscription(clients, settings, queues["alert_queue_arn"])
    result = {
        "main_queue_url": queues["main_queue_url"],
        "dlq_url": queues["dlq_url"],
        "alert_queue_url": queues["alert_queue_url"],
        "s3_bucket": settings.s3_bucket_name,
        "sns_topic_arn": topic_arn,
    }
    logger.info("Local AWS infrastructure initialized", extra={"outcome": "READY"})
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    summary = init_all_resources()
    print(json.dumps(summary, indent=2))
