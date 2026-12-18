from __future__ import annotations

import logging
from enum import Enum
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst

from sonwav.models import Track
from sonwav.services.queue_service import QueueService, RepeatMode

logger = logging.getLogger(__name__)

_CROSSFADE_MIN = 1.0
_CROSSFADE_MAX = 5.0
_RAMP_INTERVAL_MS = 50
_POSITION_POLL_MS = 250
_PREROLL_GRACE_MS = 1500


class PlaybackState(str, Enum):
    STOPPED = "stopped"
    PLAYING = "playing"
    PAUSED = "paused"


class PlaybackService:
    """GStreamer playback with a two-player crossfade.

    Two independent ``playbin`` elements output to the desktop's audio server
    (PipeWire/PulseAudio mixes the streams). Only the active player decodes
    while no transition is running, so normal playback keeps the same cost as
    a single-player implementation. During the last N seconds of a track the
    next one starts silently and both volumes ramp for a real overlap.
    """

    def __init__(self, queue_service: QueueService) -> None:
        Gst.init(None)
        self.queue_service = queue_service

        self._players: list[Gst.Element] = []
        self._bus_ids: list[int] = []
        self._bus_watches: list[bool] = []
        for index in range(2):
            player = Gst.ElementFactory.make("playbin", f"sonwav-player-{index}")
            if player is None:
                raise RuntimeError("Failed to create GStreamer playbin element.")
            bus = player.get_bus()
            bus.add_signal_watch()
            self._bus_watches.append(True)
            self._bus_ids.append(
                bus.connect(
                    "message",
                    lambda _bus, message, player_index=index: self._on_bus_message(
                        player_index, message
                    ),
                )
            )
            player.set_property("volume", 0.0)
            self._players.append(player)

        self._active = 0
        self._loaded = [False, False]
        self._state = PlaybackState.STOPPED
        self._shuffle = False
        self._repeat = RepeatMode.OFF
        self._volume = 0.8
        self._muted = False
        self._crossfade = 1.0
        self._crossfade_enabled = True
        self._position_timer_id: int | None = None

        self._transitioning = False
        self._transition_waiting = False
        self._transition_progress = 0.0
        self._transition_elapsed = 0
        self._fade_duration = 1.0
        self._transition_source: int | None = None
        self._transition_from_queue: int | None = None
        self._transition_attempted = False
        self._pending_restore_position: float | None = None
        self._pending_seek_source: int | None = None
        self._restore_attempts = 0

        self.on_state_changed: Callable[[PlaybackState], None] | None = None
        self.on_track_changed: Callable[[Track | None], None] | None = None
        self.on_position_updated: Callable[[float, float], None] | None = None
        self.on_error: Callable[[str], None] | None = None

        self.set_volume(self._volume)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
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

    @property
    def crossfade(self) -> float:
        return self._crossfade

    @property
    def crossfade_enabled(self) -> bool:
        return self._crossfade_enabled

    @property
    def is_transitioning(self) -> bool:
        """True while a crossfade has queued the next track but not swapped."""
        return self._transitioning

    @property
    def _inactive(self) -> int:
        return 1 - self._active

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def set_shuffle(self, enabled: bool) -> None:
        self._shuffle = enabled

    def cycle_repeat(self) -> RepeatMode:
        order = (RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE)
        idx = (order.index(self._repeat) + 1) % len(order)
        self._repeat = order[idx]
        return self._repeat

    def set_repeat(self, mode: RepeatMode) -> None:
        self._repeat = mode

    def set_volume(self, value: float) -> None:
        self._volume = max(0.0, min(1.0, value))
        if not self._transitioning:
            self._players[self._active].set_property("volume", self._volume)
            self._players[self._inactive].set_property("volume", 0.0)

    def set_mute(self, muted: bool) -> None:
        self._muted = muted
        for player in self._players:
            player.set_property("mute", muted)

    def set_crossfade(self, seconds: float) -> None:
        self._crossfade = max(_CROSSFADE_MIN, min(_CROSSFADE_MAX, float(seconds)))

    def set_crossfade_enabled(self, enabled: bool) -> None:
        self._crossfade_enabled = bool(enabled)
        if not self._crossfade_enabled and self._transitioning:
            # Stop any in-flight overlap immediately so the next transition
            # starts from a clean single-player state.
            self._cancel_transition(notify=False)

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------
    def play_track(self, track: Track) -> None:
        file_path = Path(track.path).resolve()
        if not file_path.exists():
            msg = f"Track file not found: {file_path}"
            logger.warning(msg)
            self._notify_error(msg)
            return

        self._cancel_transition(notify=False)
        self._cancel_pending_restore()
        self._stop_player(self._active)
        self._stop_player(self._inactive)
        self._transition_attempted = False

        index = self._active
        player = self._players[index]
        player.set_property("uri", file_path.as_uri())
        player.set_property("volume", self._volume)
        result = player.set_state(Gst.State.PLAYING)
        self._loaded[index] = True

        if result == Gst.StateChangeReturn.FAILURE:
            self._loaded[index] = False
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

    def restore_paused(self, track: Track, position: float = 0.0) -> bool:
        """Load *track* paused at *position* without starting audio output."""
        file_path = Path(track.path).resolve()
        if not file_path.exists():
            logger.warning("Cannot restore missing track: %s", file_path)
            return False

        self._cancel_transition(notify=False)
        self._cancel_pending_restore()
        self._stop_player(self._active)
        self._stop_player(self._inactive)
        self._transition_attempted = False

        index = self._active
        player = self._players[index]
        player.set_property("uri", file_path.as_uri())
        player.set_property("volume", self._volume)
        self._pending_restore_position = max(0.0, float(position or 0.0))
        self._restore_attempts = 0
        self._loaded[index] = True
        result = player.set_state(Gst.State.PAUSED)
        if result == Gst.StateChangeReturn.FAILURE:
            self._loaded[index] = False
            self._pending_restore_position = None
            logger.error("Failed to restore paused playback for %s", file_path.name)
            self._notify_error(f"Failed to restore playback for {file_path.name}")
            return False

        self._set_state(PlaybackState.PAUSED)
        if self.on_track_changed:
            self.on_track_changed(track)
        self._pending_seek_source = GLib.timeout_add(120, self._retry_restore_position)
        return True

    def pause(self) -> None:
        if self._state != PlaybackState.PLAYING:
            return
        for index, player in enumerate(self._players):
            if self._loaded[index]:
                player.set_state(Gst.State.PAUSED)
        self._set_state(PlaybackState.PAUSED)
        self._stop_position_timer()

    def resume(self) -> None:
        if self._state == PlaybackState.PAUSED:
            if self._pending_restore_position is not None:
                self._apply_pending_restore_position()
            for index, player in enumerate(self._players):
                if self._loaded[index]:
                    player.set_state(Gst.State.PLAYING)
            self._set_state(PlaybackState.PLAYING)
            self._start_position_timer()
            if self._pending_restore_position is not None and self._pending_seek_source is None:
                self._pending_seek_source = GLib.timeout_add(120, self._retry_restore_position)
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
        self._cancel_transition(notify=False)
        self._cancel_pending_restore()
        self._stop_position_timer()
        self._stop_player(0)
        self._stop_player(1)
        self._transition_attempted = False
        self._set_state(PlaybackState.STOPPED)
        if self.on_position_updated:
            self.on_position_updated(0.0, 0.0)

    def next_track(self, auto_advance: bool = False) -> None:
        # A manual skip during a transition should play the incoming track
        # immediately instead of skipping it as well.
        self._cancel_transition(notify=False)
        if self._repeat == RepeatMode.ONE:
            # Repeat One pins playback to the current file: even the Next
            # button restarts that same track instead of advancing the queue.
            current = self.queue_service.get_current_track()
            if current is not None:
                self.play_track(current)
            return
        idx = self.queue_service.next_index(
            self._shuffle, self._repeat, auto_advance=auto_advance
        )
        if idx is None:
            self.stop()
            return
        self.play_index(idx)

    def previous_track(self) -> None:
        self._cancel_transition(notify=False)
        pos, _ = self.get_position_duration()
        if pos > 3.0 and self._state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
            self.seek_to(0.0)
            return
        idx = self.queue_service.previous_index(self._shuffle, self._repeat)
        if idx is not None:
            self.play_index(idx)

    def seek_to(self, seconds: float) -> None:
        # A manual seek replaces any not-yet-applied restore position;
        # otherwise the delayed retry could jump back to the saved timestamp.
        self._cancel_pending_restore()
        target = max(0.0, float(seconds))
        target_ns = int(target * Gst.SECOND)
        seeked = self._players[self._active].seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            target_ns,
        )
        if not seeked and self._state in (PlaybackState.PAUSED, PlaybackState.PLAYING):
            # A paused pipeline may still be prerolling (for example directly
            # after startup restore), so retry the user's seek like a restore.
            self._pending_restore_position = target
            self._restore_attempts = 0
            self._pending_seek_source = GLib.timeout_add(
                120, self._retry_restore_position
            )
        _, duration = self.get_position_duration()
        if self.on_position_updated:
            self.on_position_updated(target, duration)

    def get_position_duration(self) -> tuple[float, float]:
        player = self._players[self._active]
        ok_pos, pos_ns = player.query_position(Gst.Format.TIME)
        ok_dur, dur_ns = player.query_duration(Gst.Format.TIME)
        pos = (pos_ns / Gst.SECOND) if ok_pos and pos_ns >= 0 else 0.0
        dur = (dur_ns / Gst.SECOND) if ok_dur and dur_ns >= 0 else 0.0
        return pos, dur

    # ------------------------------------------------------------------
    # Restored pause position
    # ------------------------------------------------------------------
    def _cancel_pending_restore(self) -> None:
        if self._pending_seek_source is not None:
            GLib.source_remove(self._pending_seek_source)
            self._pending_seek_source = None
        self._pending_restore_position = None
        self._restore_attempts = 0

    def _retry_restore_position(self) -> bool:
        self._pending_seek_source = None
        if self._pending_restore_position is None:
            return GLib.SOURCE_REMOVE
        if self._state not in (PlaybackState.PAUSED, PlaybackState.PLAYING):
            self._pending_restore_position = None
            return GLib.SOURCE_REMOVE
        if not self._apply_pending_restore_position():
            self._restore_attempts += 1
            if self._restore_attempts < 30:
                self._pending_seek_source = GLib.timeout_add(
                    120, self._retry_restore_position
                )
            else:
                self._pending_restore_position = None
        return GLib.SOURCE_REMOVE

    def _apply_pending_restore_position(self) -> bool:
        position = self._pending_restore_position
        if position is None:
            return True
        player = self._players[self._active]
        ok_dur, dur_ns = player.query_duration(Gst.Format.TIME)
        duration = dur_ns / Gst.SECOND if ok_dur and dur_ns > 0 else 0.0
        target = max(0.0, position)
        if duration > 0:
            target = min(target, max(0.0, duration - 0.25))
        seeked = player.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            int(target * Gst.SECOND),
        )
        if not seeked:
            return False
        self._pending_restore_position = None
        if self._pending_seek_source is not None:
            GLib.source_remove(self._pending_seek_source)
            self._pending_seek_source = None
        self._restore_attempts = 0
        if self.on_position_updated:
            self.on_position_updated(target, duration)
        return True

    # ------------------------------------------------------------------
    # Crossfade
    # ------------------------------------------------------------------
    def _start_transition(self, duration: float) -> None:
        if not self._crossfade_enabled:
            return
        # Repeat One must replay the very same file from the beginning. A
        # crossfade into another instance of that file makes it sound like a
        # track change, so let the end-of-stream handler restart it cleanly.
        if self._repeat == RepeatMode.ONE:
            return
        self._transition_attempted = True
        idx = self.queue_service.next_index(
            self._shuffle, self._repeat, auto_advance=True
        )
        if idx is None:
            return
        tracks = self.queue_service.get_tracks()
        if not 0 <= idx < len(tracks):
            return
        candidate = tracks[idx]
        next_path = Path(candidate.path).resolve()
        if not next_path.exists():
            logger.warning("Crossfade skipped; next file is missing: %s", next_path)
            return
        previous_queue = self.queue_service.get_current_index()
        next_track = self.queue_service.set_current_index(idx)
        if next_track is None:
            return

        new_index = self._inactive
        new_player = self._players[new_index]
        new_player.set_property("uri", next_path.as_uri())
        new_player.set_property("volume", 0.0)
        result = new_player.set_state(Gst.State.PLAYING)
        if result == Gst.StateChangeReturn.FAILURE:
            logger.warning("Crossfade could not start %s", next_path.name)
            if previous_queue >= 0:
                self.queue_service.set_current_index(previous_queue)
            return

        self._loaded[new_index] = True
        self._transitioning = True
        self._transition_waiting = True
        self._transition_progress = 0.0
        self._transition_elapsed = 0
        self._transition_from_queue = previous_queue
        self._fade_duration = max(0.5, min(self._crossfade, duration / 2.0))

        if self.on_track_changed:
            self.on_track_changed(next_track)
        if self._transition_source is None:
            self._transition_source = GLib.timeout_add(
                _RAMP_INTERVAL_MS, self._tick_transition
            )

    def _tick_transition(self) -> bool:
        if not self._transitioning:
            self._transition_source = None
            return GLib.SOURCE_REMOVE

        if self._state != PlaybackState.PLAYING:
            return GLib.SOURCE_CONTINUE

        new_player = self._players[self._inactive]
        if self._transition_waiting:
            self._transition_elapsed += _RAMP_INTERVAL_MS
            current, _pending = new_player.get_state(0)[1:]
            if current != Gst.State.PLAYING and self._transition_elapsed < _PREROLL_GRACE_MS:
                return GLib.SOURCE_CONTINUE
            self._transition_waiting = False

        self._transition_progress += (_RAMP_INTERVAL_MS / 1000.0) / self._fade_duration
        progress = min(1.0, self._transition_progress)
        old_player = self._players[self._active]
        old_player.set_property("volume", self._volume * (1.0 - progress))
        new_player.set_property("volume", self._volume * progress)

        if progress >= 1.0:
            self._finish_transition()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _finish_transition(self) -> None:
        old_index = self._active
        new_index = self._inactive
        self._stop_player(old_index)
        self._active = new_index
        self._transitioning = False
        self._transition_waiting = False
        self._transition_progress = 0.0
        self._transition_elapsed = 0
        self._fade_duration = self._crossfade
        self._transition_source = None
        self._transition_from_queue = None
        self._transition_attempted = False
        self._players[new_index].set_property("volume", self._volume)
        self._set_state(PlaybackState.PLAYING)
        self._start_position_timer()

    def _cancel_transition(self, *, notify: bool) -> None:
        if not self._transitioning:
            return
        if self._transition_source is not None:
            GLib.source_remove(self._transition_source)
            self._transition_source = None

        new_index = self._inactive
        self._stop_player(new_index)
        self._transitioning = False
        self._transition_waiting = False
        self._transition_progress = 0.0
        self._transition_elapsed = 0
        self._transition_attempted = False
        previous_queue = self._transition_from_queue
        self._transition_from_queue = None
        self._players[self._active].set_property("volume", self._volume)
        # Only an aborted incoming track rewinds the queue. A user skip or an
        # explicit play keeps the queue at the track that was selected.
        if notify and previous_queue is not None and previous_queue >= 0:
            self.queue_service.set_current_index(previous_queue)
        if notify and self.on_track_changed:
            self.on_track_changed(self.queue_service.get_current_track())

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _stop_player(self, index: int) -> None:
        player = self._players[index]
        player.set_state(Gst.State.READY)
        player.set_property("volume", 0.0)
        self._loaded[index] = False

    def _set_state(self, new_state: PlaybackState) -> None:
        if self._state != new_state:
            self._state = new_state
            if self.on_state_changed:
                self.on_state_changed(new_state)

    def _start_position_timer(self) -> None:
        if self._position_timer_id is None:
            self._position_timer_id = GLib.timeout_add(
                _POSITION_POLL_MS, self._poll_position
            )

    def _stop_position_timer(self) -> None:
        if self._position_timer_id is not None:
            GLib.source_remove(self._position_timer_id)
            self._position_timer_id = None

    def _poll_position(self) -> bool:
        if self._state != PlaybackState.PLAYING:
            self._position_timer_id = None
            return False
        pos, dur = self.get_position_duration()

        if (
            not self._transitioning
            and not self._transition_attempted
            and dur > 0
            and pos > 0
            and dur - pos <= self._crossfade + _POSITION_POLL_MS / 1000.0
        ):
            self._start_transition(dur)

        if self.on_position_updated:
            self.on_position_updated(pos, dur)
        return True

    def _notify_error(self, msg: str) -> None:
        if self.on_error:
            self.on_error(msg)

    def _on_bus_message(self, index: int, message: Gst.Message) -> None:
        mtype = message.type
        if mtype == Gst.MessageType.EOS:
            if self._transitioning:
                if index == self._active:
                    self._finish_transition()
                return
            if index == self._active:
                self.next_track(auto_advance=True)
            return

        if mtype == Gst.MessageType.ASYNC_DONE:
            if index == self._active and self._pending_restore_position is not None:
                self._apply_pending_restore_position()
            return

        if mtype != Gst.MessageType.ERROR:
            return

        # A stopped player can report a late error while the other one is
        # already playing; never let that stale message stop the transport.
        if index != self._active and not (self._transitioning and index == self._inactive):
            logger.debug("Ignoring stale player error: %s", message)
            return

        err, debug = message.parse_error()
        logger.error("GStreamer error: %s | debug: %s", err.message, debug)
        if self._transitioning and index == self._inactive:
            # The incoming track failed; keep the current one and fall back to
            # the normal end-of-stream advance instead of stopping playback.
            self._cancel_transition(notify=True)
            self._notify_error(f"Playback error: {err.message}")
            return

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
        self._cancel_transition(notify=False)
        self._cancel_pending_restore()
        self._stop_position_timer()
        for index, player in enumerate(self._players):
            bus = player.get_bus()
            if self._bus_ids[index]:
                bus.disconnect(self._bus_ids[index])
                self._bus_ids[index] = 0
            if self._bus_watches[index]:
                bus.remove_signal_watch()
                self._bus_watches[index] = False
            player.set_state(Gst.State.NULL)
