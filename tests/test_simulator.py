from unittest.mock import MagicMock
import requests

from simulators.edge_simulator import EdgeDeviceSimulator, SimulatorConfig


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
