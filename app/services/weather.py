"""Server-side OpenWeather adapter. Only normalized telemetry leaves this module."""
import hashlib
import threading
import time
from datetime import datetime, timezone

import requests

from app.schemas.events import SensorPayload


class WeatherError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class WeatherClient:
    URL = "https://api.openweathermap.org/data/2.5/weather"

    def __init__(self, key):
        self._key = key.strip()
        self._cache = {}
        self._lock = threading.Lock()
        self._next_call = 0

    def read(self, city):
        if not self._key:
            raise WeatherError("OpenWeather is not configured. Set OPENWEATHER_API_KEY and restart the API.", 503)
        with self._lock:
            now = time.monotonic()
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            if city.casefold() in self._cache:
                return self._cache[city.casefold()][1]
            if now < self._next_call:
                raise WeatherError("Weather requests are limited. Try again shortly.", 429)
            self._next_call = now + 5
        try:
            response = requests.get(self.URL, params={"q": city, "appid": self._key, "units": "metric"},
                                    timeout=(2, 4), allow_redirects=False)
            if response.status_code in (401, 403):
                raise WeatherError("OpenWeather rejected the server key. Check its activation and access.", 503)
            if response.status_code == 404:
                raise WeatherError("City not found. Try a city and country code such as Hyderabad,IN.", 404)
            if response.status_code == 429:
                raise WeatherError("OpenWeather quota reached. Try again later.", 429)
            if response.status_code != 200:
                raise WeatherError("OpenWeather is temporarily unavailable.")
            data = response.json()
            main = data["main"]
            observed = datetime.fromtimestamp(int(data["dt"]), timezone.utc).isoformat()
            payload = SensorPayload(temperature_c=main["temp"], humidity_pct=main["humidity"],
                                    pressure_hpa=main["pressure"]).model_dump(exclude_none=True)
            place = f'{data["name"]}, {data["sys"]["country"]}'
            ref = hashlib.sha256(f'{data["id"]}:{observed}'.encode()).hexdigest()[:24]
            reading = dict(observation_id=ref, location=place, observed_at=observed, payload=payload)
        except requests.Timeout:
            raise WeatherError("OpenWeather timed out. Please retry.", 504) from None
        except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError, OSError):
            # Request errors may contain the appid query string.
            raise WeatherError("Could not retrieve a valid weather observation.") from None
        with self._lock:
            self._cache[city.casefold()] = (time.monotonic() + 600, reading)
        return reading
