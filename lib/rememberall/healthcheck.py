'''
Check that the server on this machine answers. Docker runs this as
`python -m rememberall.healthcheck`, and exit code 1 marks the container unhealthy.
'''
import logging
import sys

import requests

from rememberall.config import ServerConfig, load_config
from rememberall.errors import ConfigError

log: logging.Logger = logging.getLogger(__name__)

# Shorter than the HEALTHCHECK timeout in the Dockerfile, so a hang is logged here before Docker
# kills the check.
TIMEOUT_SECONDS: float = 3.0

# A server that listens on every address is reached through loopback.
LOOPBACK: dict[str, str] = {'0.0.0.0': '127.0.0.1', '::': '::1'}


def health_url(config: ServerConfig) -> str:
    host: str = LOOPBACK.get(config.host, config.host)
    return f'http://{f"[{host}]" if ":" in host else host}:{config.port}/health'


def main() -> int:
    try:
        url: str = health_url(load_config().server)
        requests.get(url, timeout=TIMEOUT_SECONDS).raise_for_status()
    except (ConfigError, requests.RequestException) as error:
        log.error('Unhealthy: %s', error)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
