import logging
from time import gmtime

import uvicorn
from pydantic import ValidationError

from vibecoding.config import Settings
from vibecoding.main import create_app

if __name__ == "__main__":
    try:
        settings = Settings()
    except ValidationError:
        raise SystemExit("BLOCKED: invalid application settings") from None
    request_logger = logging.getLogger("vibecoding.request")
    request_logger.setLevel(settings.log_level)
    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        "%(asctime)sZ %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    formatter.converter = gmtime
    handler.setFormatter(formatter)
    request_logger.addHandler(handler)
    request_logger.propagate = False
    uvicorn.run(
        create_app(settings),
        host=settings.app_host,
        port=settings.app_port,
        access_log=False,
        log_level=settings.log_level.lower(),
    )
