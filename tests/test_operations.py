import json
from unittest.mock import MagicMock


from app import create_app
from app.schemas.examples import VALID_EVENT_EXAMPLE


def test_operations_access_and_report(aws_env):
    client = create_app(aws_env["settings"]).test_client()
    for endpoint in ("dead-letters", "benchmark-report"):
        assert client.get("/api/v1/admin/" + endpoint).status_code == 403
    assert client.post("/api/v1/admin/dead-letters/replay", json={"id": "x"}).status_code == 403


def test_dead_letter_replay(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    ctx = app.extensions["relaygrid"]
    settings = ctx["settings"]
    headers = {"X-Admin-API-Key": settings.admin_api_key}
    url = "/api/v1/admin/dead-letters"
    sqs = MagicMock()
    sqs.get_queue_url.side_effect = lambda QueueName: {"QueueUrl": QueueName}
    ctx["clients"].sqs = sqs
    msg = {"MessageId": "abc", "ReceiptHandle": "private", "Body": json.dumps(VALID_EVENT_EXAMPLE)}
    sqs.receive_message.return_value = {"Messages": [msg]}
    assert client.get(url, headers=headers).json["items"][0]["valid"]
    replay = url + "/replay"
    assert client.post(replay, headers=headers, json={"id": "other"}).status_code == 409
    msg["Body"] = "{}"
    assert client.post(replay, headers=headers, json={"id": "abc"}).status_code == 422
    sqs.send_message.assert_not_called()
    sqs.delete_message.assert_not_called()
    msg["Body"] = json.dumps(VALID_EVENT_EXAMPLE)
    sqs.send_message.side_effect = RuntimeError("queue unavailable")
    app.config["PROPAGATE_EXCEPTIONS"] = False
    assert client.post(replay, headers=headers, json={"id": "abc"}).status_code == 500
    sqs.delete_message.assert_not_called()
    sqs.send_message.side_effect = None
    sqs.send_message.return_value = {"MessageId": "new"}
    assert client.post(replay, headers=headers, json={"id": "abc"}).status_code == 202
    sqs.send_message.assert_called_with(QueueUrl=settings.sqs_queue_name, MessageBody=msg["Body"])
    sqs.delete_message.assert_called_once_with(QueueUrl=settings.sqs_dlq_name, ReceiptHandle="private")
