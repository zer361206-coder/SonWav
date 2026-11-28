from __future__ import annotations

import logging
import threading
from enum import Enum
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst

from sonwav.models import Track
from sonwav.services.queue_service import QueueService, RepeatMode

logger = logging.getLogger(__name__)


class PlaybackState(str, Enum):
    STOPPED = "stopped"
    PLAYING = "playing"
    PAUSED = "paused"


class PlaybackService:
    def __init__(self, queue_service: QueueService) -> None:
        Gst.init(None)
        self.queue_service = queue_service
        self._lock = threading.Lock()
        self._switch_generation = 0

        self._playbin = Gst.ElementFactory.make("playbin", "player")
        if self._playbin is None:
            raise RuntimeError("Failed to create GStreamer playbin element.")

        self._bus = self._playbin.get_bus()
        self._bus.add_signal_watch()
        self._bus_handler_id = self._bus.connect("message", self._on_bus_message)

        self._state = PlaybackState.STOPPED
        self._shuffle = False
        self._repeat = RepeatMode.OFF
        self._volume = 0.8
        self._muted = False
        self._position_timer_id: int | None = None

        self.on_state_changed: Callable[[PlaybackState], None] | None = None
        self.on_track_changed: Callable[[Track | None], None] | None = None
        self.on_position_updated: Callable[[float, float], None] | None = None
        self.on_error: Callable[[str], None] | None = None

        self.set_volume(self._volume)

    @property
    def state(self) -> PlaybackState:
        return self._state

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    @property
    def repeat(self) -> RepeatMode:
        return self._repeat

    @property
    def volume(self) -> float:
        return self._volume

    @property
    def muted(self) -> bool:
        return self._muted

    def set_shuffle(self, enabled: bool) -> None:
        self._shuffle = enabled

    def cycle_repeat(self) -> RepeatMode:
        order = (RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE)
        idx = (order.index(self._repeat) + 1) % len(order)
        self._repeat = order[idx]
        return self._repeat

    def set_volume(self, value: float) -> None:
        self._volume = max(0.0, min(1.0, value))
        self._playbin.set_property("volume", self._volume)

    def set_mute(self, muted: bool) -> None:
        self._muted = muted
        self._playbin.set_property("mute", muted)

    def play_track(self, track: Track) -> None:
        file_path = Path(track.path).resolve()
        if not file_path.exists():
            msg = f"Track file not found: {file_path}"
            logger.warning(msg)
            self._notify_error(msg)
            return

        with self._lock:
            self._switch_generation += 1
            self._playbin.set_state(Gst.State.READY)
            self._playbin.set_property("uri", file_path.as_uri())
            result = self._playbin.set_state(Gst.State.PLAYING)

        if result == Gst.StateChangeReturn.FAILURE:
            msg = f"Failed to start playback for {file_path.name}"
            logger.error(msg)
            self._notify_error(msg)
            return

        self._set_state(PlaybackState.PLAYING)
        self._start_position_timer()
        if self.on_track_changed:
            self.on_track_changed(track)

    def play_index(self, index: int) -> None:
        track = self.queue_service.set_current_index(index)
        if track:
            self.play_track(track)

    def pause(self) -> None:
        if self._state == PlaybackState.PLAYING:
            self._playbin.set_state(Gst.State.PAUSED)
            self._set_state(PlaybackState.PAUSED)
            self._stop_position_timer()

    def resume(self) -> None:
        if self._state == PlaybackState.PAUSED:
            self._playbin.set_state(Gst.State.PLAYING)
            self._set_state(PlaybackState.PLAYING)
            self._start_position_timer()
        elif self._state == PlaybackState.STOPPED:
            current = self.queue_service.get_current_track()
            if current:
                self.play_track(current)

    def toggle_play_pause(self) -> None:
        if self._state == PlaybackState.PLAYING:
            self.pause()
        else:
            self.resume()

    def stop(self) -> None:
        self._stop_position_timer()
        self._playbin.set_state(Gst.State.READY)
        self._set_state(PlaybackState.STOPPED)
        if self.on_position_updated:
            self.on_position_updated(0.0, 0.0)

    def next_track(self, auto_advance: bool = False) -> None:
        idx = self.queue_service.next_index(self._shuffle, self._repeat, auto_advance=auto_advance)
        if idx is None:
            self.stop()
            return
        self.play_index(idx)

    def previous_track(self) -> None:
        pos, _ = self.get_position_duration()
        if pos > 3.0 and self._state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
            self.seek_to(0.0)
            return
        idx = self.queue_service.previous_index(self._shuffle, self._repeat)
        if idx is not None:
            self.play_index(idx)

    def seek_to(self, seconds: float) -> None:
        target_ns = max(0, int(seconds * Gst.SECOND))
        self._playbin.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            target_ns,
        )
        _, dur = self.get_position_duration()
        if self.on_position_updated:
            self.on_position_updated(max(0.0, seconds), dur)

    def seek_relative(self, delta_seconds: float) -> None:
        pos, dur = self.get_position_duration()
        target = max(0.0, min(dur if dur > 0 else pos + delta_seconds, pos + delta_seconds))
        self.seek_to(target)

    def get_position_duration(self) -> tuple[float, float]:
        ok_pos, pos_ns = self._playbin.query_position(Gst.Format.TIME)
        ok_dur, dur_ns = self._playbin.query_duration(Gst.Format.TIME)
        pos = (pos_ns / Gst.SECOND) if ok_pos and pos_ns >= 0 else 0.0
        dur = (dur_ns / Gst.SECOND) if ok_dur and dur_ns >= 0 else 0.0
        return pos, dur

    def _set_state(self, new_state: PlaybackState) -> None:
        if self._state != new_state:
            self._state = new_state
            if self.on_state_changed:
                self.on_state_changed(new_state)

    def _start_position_timer(self) -> None:
        if self._position_timer_id is None:
            self._position_timer_id = GLib.timeout_add(250, self._poll_position)

    def _stop_position_timer(self) -> None:
        if self._position_timer_id is not None:
            GLib.source_remove(self._position_timer_id)
            self._position_timer_id = None

    def _poll_position(self) -> bool:
        if self._state != PlaybackState.PLAYING:
            self._position_timer_id = None
            return False
        pos, dur = self.get_position_duration()
        if self.on_position_updated:
            self.on_position_updated(pos, dur)
        return True

    def _notify_error(self, msg: str) -> None:
        if self.on_error:
            self.on_error(msg)

    def _on_bus_message(self, _bus: Gst.Bus, message: Gst.Message) -> None:
        mtype = message.type
        if mtype == Gst.MessageType.EOS:
            self.next_track(auto_advance=True)
        elif mtype == Gst.MessageType.STATE_CHANGED:
            if message.src == self._playbin:
                _, new_state, _ = message.parse_state_changed()
                if new_state == Gst.State.PLAYING:
                    self._set_state(PlaybackState.PLAYING)
                elif new_state == Gst.State.PAUSED:
                    self._set_state(PlaybackState.PAUSED)
                elif new_state in (Gst.State.READY, Gst.State.NULL):
                    self._set_state(PlaybackState.STOPPED)
        elif mtype == Gst.MessageType.ERROR:
            err, debug = message.parse_error()
            logger.error("GStreamer error: %s | debug: %s", err.message, debug)
            self.stop()
            if "missing" in err.message.lower() or "decoder" in err.message.lower():
                hint = (
                    f"Playback error: {err.message}\n"
                    "Missing codec plugin. Try installing:\n"
                    "sudo apt install gstreamer1.0-plugins-good gstreamer1.0-plugins-bad "
                    "gstreamer1.0-plugins-ugly gstreamer1.0-libav"
                )
                self._notify_error(hint)
            else:
                self._notify_error(f"Playback error: {err.message}")

    def cleanup(self) -> None:
        self._stop_position_timer()
        if self._bus_handler_id:
            self._bus.disconnect(self._bus_handler_id)
            self._bus_handler_id = 0
        self._bus.remove_signal_watch()
        self._playbin.set_state(Gst.State.NULL)
