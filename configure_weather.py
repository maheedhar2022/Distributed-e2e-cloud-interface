"""Set the server-side OpenWeather key without exposing it in command history."""
from getpass import getpass
from pathlib import Path
from dotenv import set_key


def main():
    key = getpass("OpenWeather API key (hidden): ").strip()
    if not key or not key.isascii() or not key.isalnum():
        raise SystemExit("Expected an alphanumeric OpenWeather key. No changes made.")
    path = Path(__file__).resolve().parent / ".env"
    set_key(str(path), "OPENWEATHER_API_KEY", key)
    print("OpenWeather key saved to the local .env. Restart the API to apply.")


if __name__ == "__main__":
    main()
