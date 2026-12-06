"""Write metric events for the sidecar to ship.

The app's only job for metrics is to append one JSON line per event to EVENTS_FILE.
The metrics sidecar in the same pod tails that file and pushes the lines to Redis.

If the file's folder doesn't exist (no sidecar, e.g. running the app on its own),
events are silently dropped. Writing an event never raises.
"""

import os
from pathlib import Path

from pydantic import BaseModel

from shared import schema

EVENTS_FILE = Path(os.environ.get("EVENTS_FILE", schema.EVENTS_FILE))


def emit(event: BaseModel) -> None:
    if not EVENTS_FILE.parent.is_dir():
        return
    try:
        # Open, append, close for every event: one short write in append mode, so
        # lines from the same process never interleave, and if the file is removed
        # it's simply created again.
        with EVENTS_FILE.open("a") as f:
            f.write(event.model_dump_json() + "\n")
    except OSError as e:
        print(f"metrics: could not write event: {e}", flush=True)
