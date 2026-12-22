import logging
import sys
import uuid

import orjson


class JsonFormatter(logging.Formatter):
    """Structured JSON log formatter without leaking secrets."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ("correlation_id", "user_id", "document_id", "worker_id"):
            val = getattr(record, field, None)
            if val is not None:
                payload[field] = str(val)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return orjson.dumps(payload).decode("utf-8")


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    # Reduce noisy Azure SDK HTTP headers logging
    logging.getLogger("azure.core.pipeline.policies.http_logging_policy").setLevel(logging.WARNING)


def new_correlation_id() -> str:
    return str(uuid.uuid4())
