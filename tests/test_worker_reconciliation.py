import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from botocore.exceptions import ClientError

from app.reconciliation.engine import PayloadValidationError, ReconciliationEngine
from app.schemas.examples import VALID_EVENT_EXAMPLE
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService
from app.worker.processor import SQSWorker


def _build_engine(aws_env):
    settings = aws_env["settings"]
    clients = aws_env["clients"]
    repo = DynamoDBRepository(clients, settings)
    s3 = S3ArchiveService(clients, settings)
    sns = SNSAlertService(clients, settings)
    return ReconciliationEngine(repo, s3, sns, settings), repo, s3, sns


def _fresh_event(**overrides):
    base = {
        **VALID_EVENT_EXAMPLE,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    base.update(overrides)
    return base


def _raw_archive(s3, event):
    key = f"raw/{event['device_id']}/{event['event_id']}.json"
    return s3.s3.get_object(Bucket=s3.bucket, Key=key)["Body"].read()


def test_idempotent_duplicate_preserves_original_event(aws_env):
    engine, repo, s3, _ = _build_engine(aws_env)
    evt = _fresh_event(event_id="evt-dup-test-0001", sequence_number=1)

    res1 = engine.process_event(evt, receive_count=1)
    assert res1["outcome"] == "PROCESSED"

    original = _raw_archive(s3, evt)
    assert json.loads(original)["payload"]["temperature_c"] == 23.4

    # Re-deliver with modified temperature in duplicate attempt — original must NOT be overwritten
    dup_evt = {**evt, "payload": {**evt["payload"], "temperature_c": 99.9}}
    res2 = engine.process_event(dup_evt, receive_count=2)
    assert res2["outcome"] == "DUPLICATE"
    assert res2["duplicate_number"] == 1
    assert res2["payload_changed"] is True
    assert _raw_archive(s3, evt) == original

    # Third duplicate with identical payload
    res3 = engine.process_event(evt, receive_count=3)
    assert res3["outcome"] == "DUPLICATE"
    assert res3["duplicate_number"] == 2
    assert res3["payload_changed"] is False

    stored = repo.get_event("evt-dup-test-0001")
    assert stored["payload"]["temperature_c"] == VALID_EVENT_EXAMPLE["payload"]["temperature_c"]
    assert stored["duplicate_count"] == 2
    assert stored.get("last_duplicate_at")
    attempts = repo.list_attempts(event_id="evt-dup-test-0001")
    assert len(attempts) == 3
    assert {a["status"] for a in attempts} == {"PROCESSED", "DUPLICATE"}
    dev_state = repo.get_device(evt["device_id"])
    assert dev_state["duplicate_count"] == 2
    dup_audits = [a for a in repo.list_audit_logs() if a.get("action") == "DUPLICATE_DETECTED"]
    assert len(dup_audits) == 2


def test_concurrent_duplicate_submissions_process_exactly_once(aws_env):
    engine, repo, _, _ = _build_engine(aws_env)
    evt = _fresh_event(event_id="evt-concurrent-dup-1", device_id="edge-conc-01", sequence_number=1)

    def _send(i):
        copy = {**evt, "metadata": {**evt["metadata"], "client_id": f"client-{i}"}}
        return engine.process_event(copy, receive_count=i + 1)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_send, range(6)))

    outcomes = [r["outcome"] for r in results]
    assert outcomes.count("PROCESSED") == 1
    assert outcomes.count("DUPLICATE") == 5
    stored = repo.get_event("evt-concurrent-dup-1")
    assert stored["duplicate_count"] == 5


def test_out_of_order_and_gap_detection_protects_device_state(aws_env):
    engine, repo, _, _ = _build_engine(aws_env)
    dev = "edge-ooo-01"

    # Seq 1 arrives normally
    r1 = engine.process_event(_fresh_event(event_id="evt-ooo-0001", device_id=dev, sequence_number=1))
    assert r1["outcome"] == "PROCESSED"

    # Seq 4 arrives next -> gap [2, 3] detected, device state advances to 4
    r4 = engine.process_event(
        _fresh_event(
            event_id="evt-ooo-0004",
            device_id=dev,
            sequence_number=4,
            payload={"temperature_c": 31.5},
        )
    )
    assert "GAP_DETECTED" in r4["anomalies"]
    assert r4["missing_sequences"] == [2, 3]

    # Seq 2 arrives late -> OUT_OF_ORDER, fills gap 2, must NOT overwrite seq 4 or temperature 31.5
    r2 = engine.process_event(
        _fresh_event(
            event_id="evt-ooo-0002",
            device_id=dev,
            sequence_number=2,
            payload={"temperature_c": 12.0},
        )
    )
    assert r2["outcome"] == "OUT_OF_ORDER"
    assert r2["filled_gap"] is True
    assert "GAP_FILLED" in r2["anomalies"]

    state = repo.get_device(dev)
    assert state["last_sequence"] == 4
    assert state["latest_payload"]["temperature_c"] == 31.5
    assert state["missing_sequences"] == [3]
    assert state["gaps_filled_count"] == 1
    assert state["reconciliation_status"] == "GAP_OPEN"

    # Seq 3 closes remaining gap -> device transitions to RECONCILED_LATE
    r3 = engine.process_event(
        _fresh_event(event_id="evt-ooo-0003", device_id=dev, sequence_number=3, payload={"temperature_c": 22.0})
    )
    assert r3["filled_gap"] is True
    state_after = repo.get_device(dev)
    assert state_after["missing_sequences"] == []
    assert state_after["reconciliation_status"] == "RECONCILED_LATE"
    assert state_after["gaps_filled_count"] == 2
    gap_fill_audits = [a for a in repo.list_audit_logs() if a.get("action") == "SEQUENCE_GAP_FILLED"]
    assert len(gap_fill_audits) == 2


def test_delayed_event_and_reconciliation_window_tracking(aws_env):
    engine, repo, _, _ = _build_engine(aws_env)
    # Within window (120s > 30s threshold, <= 300s window)
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
    evt = {
        **VALID_EVENT_EXAMPLE,
        "event_id": "evt-delay-0001",
        "device_id": "edge-win-01",
        "timestamp": old_ts,
        "sequence_number": 1,
    }
    res = engine.process_event(evt)
    assert res["outcome"] == "DELAYED"
    assert res["window_status"] == "LATE_WITHIN_WINDOW"
    assert "DELAYED" in res["anomalies"]

    # Outside reconciliation window (600s > 300s window) -> still preserved without losing data!
    expired_ts = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat().replace("+00:00", "Z")
    evt_exp = {
        **VALID_EVENT_EXAMPLE,
        "event_id": "evt-delay-expired",
        "device_id": "edge-win-01",
        "timestamp": expired_ts,
        "sequence_number": 2,
    }
    res_exp = engine.process_event(evt_exp)
    assert res_exp["outcome"] == "DELAYED"
    assert res_exp["window_status"] == "EXPIRED_WINDOW"
    assert res_exp["reconciliation_status"] == "EXPIRED_WINDOW"
    assert "WINDOW_EXPIRED" in res_exp["anomalies"]
    assert repo.get_event("evt-delay-expired") is not None
    expired_audits = [a for a in repo.list_audit_logs() if a.get("action") == "LATE_EVENT_OUTSIDE_WINDOW"]
    assert len(expired_audits) == 1


def test_worker_crash_recovery_before_and_after_commit(aws_env):
    engine, repo, _, _ = _build_engine(aws_env)
    evt_before = _fresh_event(event_id="evt-crash-before-1", sequence_number=1)

    with pytest.raises(RuntimeError):
        engine.process_event(evt_before, simulate_crash_before_commit=True)
    # Event was not committed -> retry succeeds cleanly
    res = engine.process_event(evt_before, receive_count=2)
    assert res["outcome"] == "PROCESSED"

    # A claim is not a completed reconciliation. Resume the same decimal-valued payload.
    evt_after = _fresh_event(event_id="evt-crash-after-2", sequence_number=2)
    with pytest.raises(RuntimeError):
        engine.process_event(evt_after, simulate_crash_after_commit=True)
    assert repo.get_event(evt_after["event_id"])["status"] == "PROCESSING"
    assert repo.get_device(evt_after["device_id"])["last_sequence"] == 1

    res_retry = engine.process_event(evt_after, receive_count=2)
    assert res_retry["outcome"] == "PROCESSED"
    stored = repo.get_event(evt_after["event_id"])
    assert stored["status"] == "PROCESSED" and stored["duplicate_count"] == 0
    assert stored["reconciliation_status"] == "RECONCILED"
    assert repo.get_device(evt_after["device_id"])["last_sequence"] == 2
    records = [r for r in repo.list_reconciliations() if r["event_id"] == evt_after["event_id"]]
    assert [r["outcome"] for r in records] == ["PROCESSED"]
    assert engine.process_event(evt_after, receive_count=3)["outcome"] == "DUPLICATE"
    assert repo.get_device(evt_after["device_id"])["total_events"] == 2
    following = engine.process_event(_fresh_event(event_id="evt-after-recovery", sequence_number=3))
    assert following["missing_sequences"] == []


def test_conflicting_delivery_cannot_archive_an_incomplete_claim(aws_env):
    engine, repo, s3, _ = _build_engine(aws_env)
    event = _fresh_event(event_id="evt-pending-archive", payload={"temperature_c": 23.4})
    with pytest.raises(RuntimeError):
        engine.process_event(event, simulate_crash_after_commit=True)
    changed = {**event, "payload": {"temperature_c": 99.9}}
    assert engine.process_event(changed)["outcome"] == "DUPLICATE"
    assert repo.get_event(event["event_id"])["status"] == "PROCESSING"
    assert s3.s3.list_objects_v2(Bucket=s3.bucket, Prefix="raw/")["KeyCount"] == 0
    assert engine.process_event(event, receive_count=2)["outcome"] == "PROCESSED"
    assert json.loads(_raw_archive(s3, event))["payload"]["temperature_c"] == 23.4
    assert engine.process_event(event)["payload_changed"] is False


def test_cancelled_transaction_leaves_only_claim_and_archive(aws_env, monkeypatch):
    engine, repo, s3, _ = _build_engine(aws_env)
    event = _fresh_event(event_id="evt-transaction-retry", sequence_number=1)
    transact = repo.ddb_client.transact_write_items

    def reject_attempt(**kwargs):
        # Fail one condition inside the actual DynamoDB transaction.
        kwargs["TransactItems"][2]["Put"]["ConditionExpression"] = "attribute_exists(attempt_id)"
        return transact(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(repo.ddb_client, "transact_write_items", reject_attempt)
        with pytest.raises(ClientError, match="TransactionCanceledException"):
            engine.process_event(event)
    assert repo.get_event(event["event_id"])["status"] == "PROCESSING"
    assert repo.get_device(event["device_id"]) is None
    assert not repo.list_attempts(event_id=event["event_id"])
    assert not repo.list_reconciliations()
    archived = _raw_archive(s3, event)
    assert engine.process_event(event, receive_count=2)["outcome"] == "PROCESSED"
    assert _raw_archive(s3, event) == archived
    assert repo.get_device(event["device_id"])["total_events"] == 1
    assert len(repo.list_reconciliations()) == 1


def test_archive_failure_leaves_recoverable_claim(aws_env, monkeypatch):
    engine, repo, s3, _ = _build_engine(aws_env)
    event = _fresh_event(event_id="evt-archive-retry", sequence_number=1)
    with monkeypatch.context() as patch:
        def fail(**kwargs):
            assert kwargs["IfNoneMatch"] == "*"
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
        patch.setattr(s3.s3, "put_object", fail)
        with pytest.raises(ClientError, match="AccessDenied"):
            engine.process_event(event)
    assert repo.get_event(event["event_id"])["status"] == "PROCESSING"
    assert repo.get_device(event["device_id"]) is None
    assert engine.process_event(event, receive_count=2)["outcome"] == "PROCESSED"


def test_recovery_race_only_commits_device_state_once(aws_env, monkeypatch):
    engine, repo, s3, _ = _build_engine(aws_env)
    other, _, _, _ = _build_engine(aws_env)
    event = _fresh_event(event_id="evt-recovery-race", sequence_number=1)
    commit = repo.commit_reconciliation

    def finish_on_other_worker(*args):
        # Both workers see PROCESSING before either one commits.
        assert other.process_event(event, receive_count=2)["outcome"] == "PROCESSED"
        return commit(*args)

    monkeypatch.setattr(repo, "commit_reconciliation", finish_on_other_worker)
    assert engine.process_event(event)["outcome"] == "DUPLICATE"
    assert repo.get_device(event["device_id"])["total_events"] == 1
    assert repo.get_event(event["event_id"])["status"] == "PROCESSED"
    assert sorted(r["outcome"] for r in repo.list_reconciliations()) == ["DUPLICATE", "PROCESSED"]


def test_retry_after_s3_precondition_failure(aws_env, monkeypatch):
    engine, repo, s3, _ = _build_engine(aws_env)
    event = _fresh_event(event_id="evt-archive-existing", sequence_number=1)
    s3.archive_raw_event(event["device_id"], event["event_id"], event)
    original = _raw_archive(s3, event)
    with monkeypatch.context() as patch:
        def already_archived(**kwargs):
            assert kwargs["IfNoneMatch"] == "*"
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")

        patch.setattr(s3.s3, "put_object", already_archived)
        assert engine.process_event(event)["outcome"] == "PROCESSED"
    assert repo.get_event(event["event_id"])["s3_uri"].endswith("/evt-archive-existing.json")
    assert _raw_archive(s3, event) == original


def test_sqs_dlq_redrive_and_sns_alerting(aws_env):
    settings = aws_env["settings"]
    clients = aws_env["clients"]
    sqs = clients.sqs
    main_url = aws_env["queues"]["main_queue_url"]
    dlq_url = aws_env["queues"]["dlq_url"]

    # Send a poison message that fails dual JSON Schema + Pydantic validation in worker
    sqs.send_message(QueueUrl=main_url, MessageBody=json.dumps({"event_id": "poison-0001", "bad": True}))

    worker = SQSWorker(settings)
    worker.clients = clients
    worker.repo = DynamoDBRepository(clients, settings)
    worker.s3 = S3ArchiveService(clients, settings)
    worker.sns = SNSAlertService(clients, settings)
    worker.engine = ReconciliationEngine(worker.repo, worker.s3, worker.sns, settings)

    # Set VisibilityTimeout=0 for fast redelivery test
    sqs.set_queue_attributes(QueueUrl=main_url, Attributes={"VisibilityTimeout": "0"})

    for _ in range(3):
        worker.poll_once()

    # 4th receive should trigger DLQ redrive (maxReceiveCount=3)
    worker.poll_once()
    dlq_msgs = sqs.receive_message(QueueUrl=dlq_url, MaxNumberOfMessages=5).get("Messages", [])
    assert len(dlq_msgs) == 1


def test_worker_validation_error_is_classified(aws_env):
    engine, _, _, _ = _build_engine(aws_env)
    with pytest.raises(PayloadValidationError) as exc_info:
        engine.process_event({"event_id": "poison-0002", "bad": True})
    assert exc_info.value.failure_report["failure_class"] in ("MISSING_FIELD", "UNEXPECTED_FIELD")


def test_first_delivery_with_gap_tracks_late_arrivals(aws_env):
    engine, repo, _, _ = _build_engine(aws_env)
    device = "edge-initial-gap"
    engine.process_event(_fresh_event(event_id="evt-first-004", device_id=device, sequence_number=4))
    assert repo.get_device(device)["missing_sequences"] == [1, 2, 3]
    engine.process_event(_fresh_event(event_id="evt-later-002", device_id=device, sequence_number=2))
    state = repo.get_device(device)
    assert state["last_sequence"] == 4
    assert state["missing_sequences"] == [1, 3]
    assert state["gaps_filled_count"] == 1

def test_worker_continues_after_failed_archive():
    from types import SimpleNamespace
    from unittest.mock import Mock
    worker = SQSWorker.__new__(SQSWorker)
    worker.settings = SimpleNamespace(worker_batch_size=2, worker_poll_wait_seconds=0)
    worker.get_queue_url = Mock(return_value='q')
    worker.clients = SimpleNamespace(sqs=Mock())
    worker.clients.sqs.receive_message.return_value = {'Messages': [{'ReceiptHandle': 'r1', 'Body': json.dumps({'event_id': 'bad', 'metadata': {'_owner_user_id': 'u'}}), 'Attributes': {'ApproximateReceiveCount': '2'}}, {'ReceiptHandle': 'r2', 'Body': json.dumps({'event_id': 'ok'})}]}
    worker.engine = Mock()
    worker.engine.process_event.side_effect = [ValueError('bad'), {'event_id': 'ok', 'device_id': 'd', 'outcome': 'PROCESSED', 'latency_ms': 1}]
    worker.s3 = Mock()
    worker.s3.archive_failed_event.side_effect = RuntimeError('archive unavailable')
    worker.repo = Mock()
    worker.sns = Mock()
    worker._check_dlq_alert = Mock()
    assert worker.poll_once() == 1
    worker.repo.record_notification.assert_called_once()
    worker.repo.record_audit_log.assert_called_once()
    worker.sns.publish_alert.assert_called_once()
    worker.clients.sqs.delete_message.assert_called_once_with(QueueUrl='q', ReceiptHandle='r2')
    worker._check_dlq_alert.assert_called_once()

def test_dlq_alert_failure_is_logged(caplog):
    from unittest.mock import Mock
    worker = SQSWorker.__new__(SQSWorker)
    worker.get_dlq_url = Mock(side_effect=RuntimeError('down'))
    worker._check_dlq_alert()
    assert 'Failed to check DLQ alerts' in caplog.text
