import json
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask
import requests

from app.routes.weather import weather_bp
from app.services.weather import WeatherClient


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "tests"
        self.app.register_blueprint(weather_bp)
        self.repo = MagicMock()
        self.repo.get_user.return_value = {"user_id": "one", "status": "active"}
        self.repo.get_device.return_value = {"owner_user_id": "one", "status": "active", "last_sequence": 7}
        self.repo.get_event.return_value = None
        self.clients = MagicMock()
        self.app.extensions["relaygrid"] = dict(repo=self.repo, clients=self.clients, settings=MagicMock(),
                                            weather=WeatherClient("provider-secret"))
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session.update(user_id="one", user_email="one@example.test")
        self.url = "/api/v1/portal/weather/"
        self.body = {"city": "Hyderabad,IN"}
        mock = patch("app.services.weather.requests.get")
        self.fetch = mock.start()
        self.addCleanup(mock.stop)
        self.fetch.return_value.status_code = 200
        self.fetch.return_value.json.return_value = {
            "id": 123, "dt": 1700000000, "name": "Hyderabad", "sys": {"country": "IN"},
            "main": {"temp": 25.5, "pressure": 1005, "humidity": 66},
        }

    def test_preview_import_cache_and_deduplication(self):
        preview = self.client.post(self.url + "preview", json=self.body)
        self.assertEqual(preview.status_code, 200)
        self.assertNotIn("provider-secret", preview.text)
        self.clients.sqs.send_message.assert_not_called()
        body = dict(self.body, device_id="device-1", observation_id=preview.json["observation_id"])
        result = self.client.post(self.url + "import", json=body)
        self.assertEqual(result.status_code, 202)
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.kwargs["params"]["appid"], "provider-secret")
        queued = self.clients.sqs.send_message.call_args.kwargs["MessageBody"]
        self.assertNotIn("provider-secret", queued)
        event = json.loads(queued)
        self.assertEqual(event["sequence_number"], 8)
        self.assertEqual(event["metadata"]["source"], "openweather")
        self.assertEqual(event["payload"]["temperature_c"], 25.5)
        self.repo.get_event.return_value = event
        self.assertEqual(self.client.post(self.url + "import", json=body).json["status"], "already stored")
        self.clients.sqs.send_message.assert_called_once()

    def test_owner_and_session(self):
        self.assertEqual(self.app.test_client().post(self.url + "preview", json=self.body).status_code, 401)
        self.repo.get_device.return_value = {"owner_user_id": "other", "status": "active"}
        self.assertEqual(self.client.post(self.url + "import", json=dict(self.body, device_id="other")).status_code, 403)
        self.fetch.assert_not_called()

    def test_missing_key(self):
        self.app.extensions["relaygrid"]["weather"] = WeatherClient("")
        self.assertEqual(self.client.post(self.url + "preview", json=self.body).status_code, 503)
        self.fetch.assert_not_called()

    def test_provider_exception_does_not_leak_key(self):
        self.fetch.side_effect = requests.Timeout("appid=provider-secret")
        result = self.client.post(self.url + "preview", json=self.body)
        self.assertEqual(result.status_code, 504)
        self.assertNotIn("provider-secret", result.text)
