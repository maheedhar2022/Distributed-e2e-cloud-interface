from app.config import get_settings
from app.logging_config import configure_logging
from app.worker.processor import SQSWorker

if __name__ == "__main__":
    settings = get_settings()
    configure_logging(settings.log_level)
    SQSWorker(settings).run_forever()
