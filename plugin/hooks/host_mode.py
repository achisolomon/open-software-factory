"""Container host mode: True only inside the factory's Docker container.

host/entrypoint.sh (root) sets SOFTWARE_FACTORY_HOST=container for the claude process and creates the marker file with
mode 0444. The env var alone is not trusted (a repo's settings env block can set it), so the marker must be a regular
file owned by root that group and others cannot write.
"""

import os
from pathlib import Path
import stat

CONTAINER_MARKER = Path("/run/factory-host-container")  # tests point this at a temp file
MARKER_UID = 0  # tests set this to the current uid
HOST_ENV = "SOFTWARE_FACTORY_HOST"


def _marker_is_trusted():
    try:
        info = os.lstat(CONTAINER_MARKER)  # lstat: a symlink is never trusted
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == MARKER_UID
            and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def in_container():
    return os.environ.get(HOST_ENV) == "container" and _marker_is_trusted()
