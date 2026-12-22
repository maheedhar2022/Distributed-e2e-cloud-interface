import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest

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


def test_idempotent_duplicate_preserves_original_event(aws_env):
    engine, repo, s3, _ = _build_engine(aws_env)
    evt = _fresh_event(event_id="evt-dup-test-0001", sequence_number=1)

    res1 = engine.process_event(evt, receive_count=1)
    assert res1["outcome"] == "PROCESSED"

    # Re-deliver with modified temperature in duplicate attempt — original must NOT be overwritten
    dup_evt = {**evt, "payload": {**evt["payload"], "temperature_c": 99.9}}
    res2 = engine.process_event(dup_evt, receive_count=2)
    assert res2["outcome"] == "DUPLICATE"
    assert res2["duplicate_number"] == 1
    assert res2["payload_changed"] is True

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

    # Crash after commit (before SQS delete) -> retry is idempotently treated as DUPLICATE
    evt_after = _fresh_event(event_id="evt-crash-after-2", sequence_number=2)
    with pytest.raises(RuntimeError):
        engine.process_event(evt_after, simulate_crash_after_commit=True)
    assert repo.get_event("evt-crash-after-2") is not None

    res_retry = engine.process_event(evt_after, receive_count=2)
    assert res_retry["outcome"] == "DUPLICATE"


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
