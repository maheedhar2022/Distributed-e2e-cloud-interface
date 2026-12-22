from unittest.mock import MagicMock
import requests

from simulators.edge_simulator import (
    EdgeDeviceSimulator,
    MALFORMED_VARIANTS,
    RAW_BODY_KEY,
    SimulatorConfig,
)


def test_offline_buffer_preserves_event_id_and_flushes(tmp_path):
    db_path = str(tmp_path / "buffer.db")
    cfg = SimulatorConfig(
        devices=1,
        events_per_device=2,
        rate_per_sec=0,
        scenario="normal",
        buffer_db_path=db_path,
        max_retries=1,
        base_backoff_sec=0.01,
        max_backoff_sec=0.02,
    )

    # First simulate network outage -> events should buffer locally
    sim_offline = EdgeDeviceSimulator(cfg, sleep_fn=lambda _: None)
    evt = sim_offline.build_valid_event("edge-us-east-01")
    res = sim_offline.send_with_retry(evt, simulate_outage=True)
    assert res["status"] == "buffered"
    assert sim_offline.buffer.count() == 1

    # Now simulate connectivity restored -> flush_buffer preserves exact event_id
    mock_resp = MagicMock(status_code=202)
    mock_post = MagicMock(return_value=mock_resp)
    sim_online = EdgeDeviceSimulator(cfg, post_fn=mock_post, sleep_fn=lambda _: None)
    flush_stats = sim_online.flush_buffer()

    assert flush_stats["flushed"] == 1
    assert flush_stats["remaining"] == 0
    sent_json = mock_post.call_args.kwargs["json"]
    assert sent_json["event_id"] == evt["event_id"]


def test_duplicate_scenario_reuses_event_id(tmp_path):
    cfg = SimulatorConfig(
        devices=1,
        events_per_device=4,
        rate_per_sec=0,
        scenario="duplicates",
        buffer_db_path=str(tmp_path / "dup.db"),
    )
    sim = EdgeDeviceSimulator(cfg, sleep_fn=lambda _: None)
    events = sim.generate_scenario_events()
    ids = [e["event_id"] for e in events]
    assert len(ids) > len(set(ids))


def test_concurrent_duplicates_scenario_sends_burst(tmp_path):
    mock_resp = MagicMock(status_code=202)
    mock_post = MagicMock(return_value=mock_resp)
    cfg = SimulatorConfig(
        devices=1,
        events_per_device=2,
        rate_per_sec=0,
        scenario="concurrent_duplicates",
        concurrent_duplicates=3,
        workers=3,
        buffer_db_path=str(tmp_path / "cdup.db"),
    )
    sim = EdgeDeviceSimulator(cfg, post_fn=mock_post, sleep_fn=lambda _: None)
    result = sim.run()
    assert result["total"] == 6
    assert result["accepted"] == 6
    assert result["workers"] == 3


def test_malformed_variants_and_raw_json_sending(tmp_path):
    cfg = SimulatorConfig(
        devices=1,
        events_per_device=2,
        rate_per_sec=0,
        scenario="malformed",
        buffer_db_path=str(tmp_path / "mal.db"),
    )
    mock_resp = MagicMock(status_code=400)
    mock_resp.json.return_value = {"failure_class": "INVALID_JSON"}
    mock_post = MagicMock(return_value=mock_resp)
    sim = EdgeDeviceSimulator(cfg, post_fn=mock_post, sleep_fn=lambda _: None)

    for variant in MALFORMED_VARIANTS:
        sample = sim.build_malformed_event("edge-test-01", variant=variant)
        assert isinstance(sample, dict)
        if variant == "invalid_json":
            assert RAW_BODY_KEY in sample
            res = sim.send_with_retry(sample)
            assert res["status"] == "rejected"
            assert res["failure_class"] == "INVALID_JSON"
            assert "data" in mock_post.call_args.kwargs


def test_simultaneous_and_custom_rates(tmp_path):
    cfg = SimulatorConfig(
        devices=2,
        events_per_device=10,
        rate_per_sec=0,
        scenario="simultaneous",
        duplicate_rate=1.0,
        delay_rate=1.0,
        out_of_order_rate=0.0,
        malformed_rate=0.0,
        buffer_db_path=str(tmp_path / "sim.db"),
    )
    sim = EdgeDeviceSimulator(cfg, sleep_fn=lambda _: None)
    events = sim.generate_scenario_events()
    ids = [e["event_id"] for e in events]
    assert len(events) == 40  # 20 originals + 20 duplicates
    assert len(ids) > len(set(ids))


def test_failed_flush_does_not_duplicate_or_skip_pending_events(tmp_path):
    cfg = SimulatorConfig(buffer_db_path=str(tmp_path / "retry.db"), max_retries=0)
    post = MagicMock(side_effect=requests.ConnectionError("offline"))
    sim = EdgeDeviceSimulator(cfg, post_fn=post)
    events = [sim.build_valid_event("device-01") for _ in range(2)]
    for event in events:
        sim.buffer.enqueue(event)
    for _ in range(2):
        assert sim.flush_buffer()["remaining"] == 2
    assert post.call_count == 2
    assert [row["event"] for row in sim.buffer.fetch_pending()] == events
    post.side_effect = None
    post.return_value.status_code = 202
    assert sim.flush_buffer()["flushed"] == 2
    assert sim.buffer.count() == 0


def test_registered_device_check_and_rate_limit(tmp_path):
    cfg = SimulatorConfig(device_id="dev-01", api_url="https://example.test/api/v1/events",
                          buffer_db_path=str(tmp_path / "network.db"))
    check = MagicMock(status_code=200)
    check.json.return_value = dict(status="connected", device_id="dev-01", last_sequence=7)
    post = MagicMock(side_effect=[check, MagicMock(status_code=429, headers={"Retry-After": "2"}),
                                 requests.Timeout(), MagicMock(status_code=202)])
    sleep = MagicMock()
    sim = EdgeDeviceSimulator(cfg, post_fn=post, sleep_fn=sleep)
    assert sim.check_connection()["last_sequence"] == 7
    assert post.call_args.args[0].endswith("/edge/check")
    assert sim.device_ids() == ["dev-01"]
    event = sim.build_valid_event("dev-01")
    assert event["sequence_number"] == 8
    assert sim.send_with_retry(event)["status"] == "accepted"
    assert sleep.call_args_list[0].args[0] == 2
    assert all(call.kwargs["json"] == event for call in post.call_args_list[1:])
    assert post.call_args.kwargs["allow_redirects"] is False
    assert post.call_args.kwargs["timeout"] == (3.0, 5.0)


def test_long_retry_after_buffers_subsequent_events(tmp_path):
    cfg = SimulatorConfig(buffer_db_path=str(tmp_path / "busy.db"))
    post = MagicMock(return_value=MagicMock(status_code=503, headers={"Retry-After": "60"}))
    sim = EdgeDeviceSimulator(cfg, post_fn=post)
    for _ in range(2):
        assert sim.send_with_retry(sim.build_valid_event("dev-01"))["status"] == "buffered"
    assert post.call_count == 1
    assert sim.buffer.count() == 2
