"""Container host mode: True only inside the factory's Docker container.

host/entrypoint.sh sets SOFTWARE_FACTORY_HOST=container for the claude process. The env var alone is not trusted: a
laptop session could export it, so the container marker file must exist too.
"""

import os
from pathlib import Path

CONTAINER_MARKER = Path("/.dockerenv")  # tests point this at a temp file
HOST_ENV = "SOFTWARE_FACTORY_HOST"


def in_container():
    return os.environ.get(HOST_ENV) == "container" and CONTAINER_MARKER.exists()
