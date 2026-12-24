import pytest
from app.config import Settings

@pytest.mark.parametrize("url", ["http://localhost:5000", "http://127.0.0.1:5000", "http://moto:5000", "http://localstack:4566"])
def test_local_endpoint_accepts_emulator_hosts(url):
    Settings(app_env="local", aws_endpoint_url=url, aws_access_key_id="test").validate_safety()

@pytest.mark.parametrize("url", ["http://localhost.example.com:5000", "http://example.com/localhost", "http://localhost@example.com:5000", "https://localhost:5000", "http://localhost:0", "http://localhost:bad"])
def test_local_endpoint_rejects_non_emulators(url):
    with pytest.raises(RuntimeError, match="Unsafe local endpoint"):
        Settings(app_env="local", aws_endpoint_url=url, aws_access_key_id="test").validate_safety()

@pytest.mark.parametrize("keys", [["relaygrid-edge-key-01"], ["custom", "relaygrid-edge-key-02"]])
def test_cloud_rejects_default_edge_keys(keys):
    settings = Settings(app_env="cloud", aws_access_key_id=None, aws_secret_access_key=None, secret_key="custom-secret", admin_api_key="custom-admin", edge_api_keys=keys)
    with pytest.raises(RuntimeError, match="default EDGE_API_KEYS"):
        settings.validate_safety()

@pytest.mark.parametrize("keys", [[], ["custom-key"]])
def test_cloud_accepts_non_default_edge_keys(keys):
    Settings(app_env="cloud", aws_access_key_id=None, aws_secret_access_key=None, secret_key="custom-secret", admin_api_key="custom-admin", edge_api_keys=keys).validate_safety()