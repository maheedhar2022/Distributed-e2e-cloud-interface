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
