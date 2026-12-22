from waitress import serve
from app import create_app
from app.config import get_settings

if __name__ == "__main__":
    settings = get_settings()
    app = create_app(settings)
    repo = app.extensions["relaygrid"]["repo"]
    if repo.local_accounts:
        repo.local_accounts.restore(repo.users_table, repo.device_table)
    print(f"Starting RelayGrid API on http://{settings.api_host}:{settings.api_port} ({settings.app_env} mode)")
    serve(app, host=settings.api_host, port=settings.api_port, threads=8)
