"""Job bodies that run inside a stoppable child process (see app/killable.py).

They live in a normal module (not a package __main__) because spawned child processes must be
able to import them.
"""

from __future__ import annotations

import logging
import traceback

from . import db
from .pipeline.common import PipelineError

log = logging.getLogger("clipper.worker")


def project_job(project_id: str) -> None:
    from .pipeline.run import run_project

    db.update_project(project_id, status="processing", stage="Starting", error=None, progress=0)
    try:
        run_project(project_id)
    except PipelineError as e:
        log.warning("[%s] failed: %s", project_id, e)
        db.update_project(project_id, status="failed", stage="Failed", error=str(e))
        return
    except Exception as e:  # unexpected: keep the traceback in the log, short message for the UI
        log.error("[%s] crashed:\n%s", project_id, traceback.format_exc())
        db.update_project(project_id, status="failed", stage="Failed", error=f"Internal error: {e}"[:500])
        return
    db.update_project(project_id, status="done", stage="Done", progress=1.0)
