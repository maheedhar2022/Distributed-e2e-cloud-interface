from unittest.mock import MagicMock

from app.config import Settings
from infra.init_aws import ensure_table_indexes


def test_existing_table_receives_owner_index():
    settings = Settings(app_env="cloud", secret_key="test-secret", admin_api_key="test-admin", aws_access_key_id=None, aws_secret_access_key=None, aws_endpoint_url=None)
    clients = MagicMock()
    clients.dynamodb_client.describe_table.return_value = {"Table": {"GlobalSecondaryIndexes": []}}
    index = {"IndexName": "OwnerEventsIndex", "KeySchema": [{"AttributeName": "owner_user_id", "KeyType": "HASH"}, {"AttributeName": "ingested_at", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}
    ensure_table_indexes(clients, settings.ddb_events_table, [{"AttributeName": "owner_user_id", "AttributeType": "S"}, {"AttributeName": "ingested_at", "AttributeType": "S"}], [index])
    clients.dynamodb_client.update_table.assert_called_once_with(TableName=settings.ddb_events_table, AttributeDefinitions=[{"AttributeName": "owner_user_id", "AttributeType": "S"}, {"AttributeName": "ingested_at", "AttributeType": "S"}], GlobalSecondaryIndexUpdates=[{"Create": index}])
