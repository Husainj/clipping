"""One live stream being recorded: recorder, transcriber, chat watcher and clip finder threads."""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from typing import Any

from .. import db
from ..config import settings
from ..pipeline import segment
from ..pipeline.llm import LLMError
from ..storage import ProjectStore
from .asr import LiveTranscriber
from .capture import Recorder
from .chat import ChatWatcher
from .clipper import LiveClipper
from .timeline import Timeline

log = logging.getLogger("clipper.live")

TAIL_SENTENCES = 6
# How far behind the newest transcript the auto-suggest window stops: the last sentence may still be going.
AUTO_EDGE_S = 3.0
REQUEST_WAIT_S = 120.0


class LiveSession:
    def __init__(self, project_id: str):
        self.project_id = project_id
        project = db.get_project(project_id)
        if project is None:
            raise ValueError("project vanished")
        self.store = ProjectStore(project_id)
        self.info: dict[str, Any] = self.store.read_json(self.store.info_json) if self.store.info_json.exists() else {}
        self.url = self.info.get("webpage_url") or project["source_url"]
        self.timeline = Timeline(self.store.segments_dir)
        self.state_path = self.store.live_dir / "state.json"
        self.state: dict[str, Any] = self.store.read_json(self.state_path) if self.state_path.exists() else {}

        self.recorder = Recorder(self.url, self.timeline, self._on_recorder_status)
        self.transcriber = LiveTranscriber(self.store, self.timeline)
        self.chat = ChatWatcher(self.url, self.store.live_dir, self.timeline)
        self.clipper = LiveClipper(self)

        self.abort = threading.Event()      # app shutting down: leave the session resumable
        self.finishing = threading.Event()  # stream over or user pressed Stop: wrap up and end
        self.asr_done = threading.Event()
        self.finished = threading.Event()
        self._rec_state = "starting"
        self._message = ""
        self._threads: list[threading.Thread] = []

    # ---------------------------------------------------------------- control

    def start(self) -> None:
        log.info("[%s] live session starting: %s", self.project_id, self.url)
        db.update_project(self.project_id, stage="Connecting to stream", error=None)
        for name, target in (("rec", self.recorder.run), ("asr", self._asr_loop), ("chat", self.chat.run),
                             ("brain", self._brain_loop), ("beat", self._heartbeat_loop)):
            t = threading.Thread(target=target, name=f"live-{name}-{self.project_id}", daemon=True)
            t.start()
            self._threads.append(t)

    def request_stop(self) -> None:
        if not self.finishing.is_set():
            log.info("[%s] stopping recording", self.project_id)
            self.finishing.set()
            self.recorder.stop()

    def shutdown(self) -> None:
        """App is exiting: stop quickly, keep everything on disk so the session resumes next start."""
        self.abort.set()
        self.recorder.stop()
        self.chat.stop()

    def join(self, timeout: float = 15.0) -> None:
        end = time.time() + timeout
        for t in self._threads:
            t.join(max(0.1, end - time.time()))

    # ---------------------------------------------------------------- threads

    def _on_recorder_status(self, state: str, message: str) -> None:
        self._rec_state, self._message = state, message
        stage = "Recording live" if state == "recording" else message or state
        db.update_project(self.project_id, stage=stage)

    def _asr_loop(self) -> None:
        try:
            while not self.abort.is_set():
                rec_done = self.recorder.done.is_set()
                try:
                    worked = self.transcriber.step(flush=rec_done)
                except Exception:
                    log.error("[%s] transcription step failed:\n%s", self.project_id, traceback.format_exc())
                    worked = False
                    self.abort.wait(5)
                if rec_done and not worked:
                    break  # recorder finished and the transcript has caught up
                if not worked:
                    self.abort.wait(1.0)
        finally:
            self.asr_done.set()

    def handle_pending_requests(self) -> None:
        for req in db.list_clip_requests(self.project_id, statuses=("pending",)):
            if self.abort.is_set():
                return
            _, commit_t = self.transcriber.snapshot()
            waited = time.time() - req["created_at"]
            ready = commit_t >= req["at_s"] - 2.0 or self.asr_done.is_set() or waited > REQUEST_WAIT_S
            if not ready:
                continue  # transcript hasn't reached that moment yet
            db.update_clip_request(req["id"], status="working")
            try:
                self.clipper.handle_request(req)
            except Exception as e:
                log.error("[%s] clip request failed:\n%s", self.project_id, traceback.format_exc())
                db.update_clip_request(req["id"], status="failed", error=str(e)[:300])

    def _brain_loop(self) -> None:
        try:
            while not self.abort.is_set():
                self.handle_pending_requests()
                if self.asr_done.is_set():
                    break
                live = db.get_live(self.project_id) or {}
                _, commit_t = self.transcriber.snapshot()
                upto = commit_t - AUTO_EDGE_S
                mark = float(self.state.get("auto_mark", 0.0))
                if live.get("auto_clips") and not self.finishing.is_set() and upto - mark >= settings.live_auto_every_s:
                    try:
                        new_mark = self.clipper.auto_pass(upto)
                    except LLMError as e:
                        log.warning("[%s] auto-clips skipped %.0f-%.0fs: %s", self.project_id, mark, upto, e)
                        new_mark = upto
                    except Exception:
                        log.error("[%s] auto-clips failed:\n%s", self.project_id, traceback.format_exc())
                        new_mark = upto
                    if self.abort.is_set():
                        break  # interrupted by shutdown: leave the mark so this stretch is retried on restart
                    self.state["auto_mark"] = new_mark
                    self.store.write_json(self.state_path, self.state)
                    continue
                self.abort.wait(1.0)
            if not self.abort.is_set():
                self.handle_pending_requests()  # anything clicked during the final seconds
                self._end()
        finally:
            self.finished.set()

    def _heartbeat_loop(self) -> None:
        while not self.finished.is_set() and not self.abort.is_set():
            try:
                self._heartbeat()
            except Exception:
                log.error("[%s] heartbeat failed:\n%s", self.project_id, traceback.format_exc())
            self.finished.wait(2.0)

    def _heartbeat(self) -> None:
        if db.get_project(self.project_id) is None:  # deleted from the UI
            self.shutdown()
            return
        live = db.get_live(self.project_id) or {}
        if live.get("stop_requested"):
            self.request_stop()
        if self.recorder.done.is_set() and not self.finishing.is_set():
            self.finishing.set()  # stream ended by itself (or the recorder gave up)
            self.chat.stop()
        words, commit_t = self.transcriber.snapshot()
        tail = [{"t": s["start"], "text": s["text"]}
                for s in segment.build_sentences(words[-200:])[-TAIL_SENTENCES:]] if words else []
        state = self._rec_state
        if self.finishing.is_set():
            state = "stopping"
        message = self._message
        if self.finishing.is_set():
            message = "Finishing: transcribing the last seconds and pending clips…"
        db.update_live(self.project_id, state=state, recorded_s=round(self.timeline.end, 1),
                       transcribed_s=round(commit_t, 1), chat_ok=int(self.chat.ok),
                       chat_rate=self.chat.rate_per_min(), tail_json=json.dumps(tail, ensure_ascii=False),
                       message=message, heartbeat_at=time.time())
        db.update_project(self.project_id, duration_s=round(self.timeline.end, 1))

    def _end(self) -> None:
        self.chat.stop()
        for req in db.list_clip_requests(self.project_id, statuses=("pending", "working")):
            db.update_clip_request(req["id"], status="failed", error="The stream ended before this could be clipped.")
        reason = self.recorder.error or self.recorder.ended_reason or "Recording stopped."
        n = len(db.clip_ids(self.project_id))
        failed = bool(self.recorder.error) and self.timeline.end == 0
        db.update_live(self.project_id, state="error" if failed else "ended", ended_at=time.time(),
                       recorded_s=round(self.timeline.end, 1), transcribed_s=round(self.transcriber.commit_t, 1),
                       message=reason, heartbeat_at=time.time())
        if failed:
            db.update_project(self.project_id, status="failed", stage="Failed", error=reason)
        else:
            db.update_project(self.project_id, status="done", progress=1.0, duration_s=round(self.timeline.end, 1),
                              stage=f"{reason} {n} clip{'s' if n != 1 else ''} made live.")
        log.info("[%s] live session ended: %s", self.project_id, reason)
