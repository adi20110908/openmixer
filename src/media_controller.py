"""
OpenMixer Potato - Native Windows SMTC Live Media Controller
Integrates Spotify, YouTube (Opera/Chrome/Edge), VLC, Apple Music, etc.
directly into the built-in Cassette Deck (track title, artist, live progress,
play/pause, skip previous/next, stop) using native Windows WinRT SMTC APIs.
"""

import asyncio
import queue
import threading
import time
from dataclasses import dataclass
from datetime import timezone
from typing import Any, Optional, Tuple

WINRT_IMPORT_ERROR: str = ""
try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SMTCManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    HAS_WINRT_SMTC = True
except Exception as _winrt_exc:
    HAS_WINRT_SMTC = False
    WINRT_IMPORT_ERROR = f"{type(_winrt_exc).__name__}: {_winrt_exc}"


def _pretty_source_app(aumid: str) -> str:
    low = (aumid or "").lower()
    if "spotify" in low:
        return "Spotify"
    if "opera" in low:
        return "Opera"
    if "chrome" in low:
        return "Chrome"
    if "msedge" in low or "edge" in low:
        return "Edge"
    if "firefox" in low:
        return "Firefox"
    if "vlc" in low:
        return "VLC"
    if "music" in low or "apple" in low:
        return "Music"
    if "tidal" in low:
        return "TIDAL"
    if "brave" in low:
        return "Brave"
    if not aumid:
        return "Media"
    # Extract clean short name from AUMID
    base = aumid.split("!")[-1].split(".")[0]
    return base[:14]


@dataclass
class MediaInfo:
    active: bool = False
    playing: bool = False
    title: str = ""
    artist: str = ""
    album: str = ""
    source_app: str = ""
    position_sec: float = 0.0
    duration_sec: float = 0.0
    last_updated: float = 0.0
    playback_rate: float = 1.0

    def current_position_sec(self) -> float:
        if not self.active:
            return 0.0
        pos = self.position_sec
        if self.playing and self.last_updated > 0:
            pos += max(0.0, time.monotonic() - self.last_updated) * self.playback_rate
        if self.duration_sec > 0:
            pos = min(pos, self.duration_sec)
        return max(0.0, pos)

    def time_str(self) -> str:
        sec = int(self.current_position_sec())
        return f"{sec // 60:02d}:{sec % 60:02d}"

    def progress(self) -> float:
        if self.duration_sec <= 0.5:
            return 0.0
        return max(0.0, min(1.0, self.current_position_sec() / self.duration_sec))


def compute_live_position(
    raw_pos_sec: float,
    dur_sec: float,
    playing: bool,
    last_updated_dt: Any,
    playback_rate: float,
    now_utc_ts: float,
    now_mono: float,
    prev_state: Optional[tuple],
    track_key: Tuple[str, str, str, float],
) -> Tuple[float, float]:
    """
    Computes an accurate monotonic anchor (position_sec, anchor_monotonic) from SMTC timeline fields.
    Windows SMTC reports `tl.position` as a static snapshot taken at `tl.last_updated_time` (UTC),
    so polling every ~0.75s must advance from `tl.last_updated_time` rather than resetting to `tl.position`.
    """
    try:
        r = float(playback_rate) if playback_rate else 1.0
    except Exception:
        r = 1.0
    rate = r if (0.25 <= r <= 4.0) else 1.0

    raw = max(0.0, float(raw_pos_sec or 0.0))
    dur = max(0.0, float(dur_sec or 0.0))

    if not playing:
        if dur > 0:
            raw = min(raw, dur)
        return raw, now_mono

    # Prefer anchoring via SMTC tl.last_updated_time (UTC)
    if last_updated_dt is not None and getattr(last_updated_dt, "year", 0) >= 2000:
        try:
            dt = last_updated_dt
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_ts = float(dt.timestamp())
            delta = now_utc_ts - dt_ts
            if -5.0 <= delta <= 86400.0 * 7:
                pos = raw + max(0.0, delta) * rate
                if dur > 0:
                    pos = min(pos, dur)
                return max(0.0, pos), now_mono
        except Exception:
            pass

    # Fallback when a player omits tl.last_updated_time: preserve previous monotonic anchor
    # while tl.position stays pinned on the same playing track.
    if prev_state is not None:
        prev_key, prev_raw, prev_playing, prev_pos, prev_mono = prev_state
        if prev_key == track_key and prev_playing and abs(raw - prev_raw) < 0.05:
            return prev_pos, prev_mono

    if dur > 0:
        raw = min(raw, dur)
    return raw, now_mono


class SystemMediaController:
    """
    Thread-safe background WinRT SMTC watcher + remote command dispatcher.
    Polls active Windows media playback smoothly (~1 Hz) and executes
    play/pause/next/previous/stop commands immediately on demand.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._info = MediaInfo()
        self._prev_tl_state: Optional[tuple] = None
        self._cmd_queue: "queue.Queue[str]" = queue.Queue()
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._running or not HAS_WINRT_SMTC:
            return
        self._running = True
        self._thread = threading.Thread(target=self._thread_main, name="OpenMixer-SMTC", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None

    def get_info(self) -> MediaInfo:
        with self._lock:
            return MediaInfo(
                active=self._info.active,
                playing=self._info.playing,
                title=self._info.title,
                artist=self._info.artist,
                album=self._info.album,
                source_app=self._info.source_app,
                position_sec=self._info.position_sec,
                duration_sec=self._info.duration_sec,
                last_updated=self._info.last_updated,
                playback_rate=self._info.playback_rate,
            )

    def send_command(self, cmd: str):
        """Queues a media command: 'play_pause', 'next', 'prev', 'stop'."""
        if self._running and HAS_WINRT_SMTC:
            self._cmd_queue.put(cmd)

    def _thread_main(self):
        try:
            asyncio.run(self._async_loop())
        except Exception:
            pass

    async def _async_loop(self):
        mgr = await SMTCManager.request_async()
        last_poll = 0.0

        while self._running:
            # 1. Process any queued transport commands with ultra-low latency
            did_cmd = False
            while True:
                try:
                    cmd = self._cmd_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    session = self._pick_best_session(mgr)
                    if session is not None:
                        if cmd == "play_pause":
                            await session.try_toggle_play_pause_async()
                        elif cmd == "next":
                            await session.try_skip_next_async()
                        elif cmd == "prev":
                            await session.try_skip_previous_async()
                        elif cmd == "stop":
                            ok = await session.try_stop_async()
                            if not ok:
                                await session.try_pause_async()
                        did_cmd = True
                except Exception:
                    pass

            now = time.monotonic()
            if did_cmd or (now - last_poll >= 0.75):
                last_poll = now
                await self._refresh_state(mgr)

            await asyncio.sleep(0.08)

    def _pick_best_session(self, mgr):
        """Prefers an actively playing session (e.g. Spotify), falling back to current session."""
        try:
            sessions = list(mgr.get_sessions())
        except Exception:
            sessions = []
        playing_status = int(PlaybackStatus.PLAYING)
        for s in sessions:
            try:
                if int(s.get_playback_info().playback_status) == playing_status:
                    return s
            except Exception:
                continue
        try:
            cur = mgr.get_current_session()
            if cur is not None:
                return cur
        except Exception:
            pass
        return sessions[0] if sessions else None

    async def _refresh_state(self, mgr):
        try:
            session = self._pick_best_session(mgr)
            if session is None:
                with self._lock:
                    self._info = MediaInfo(active=False)
                    self._prev_tl_state = None
                return

            props = await session.try_get_media_properties_async()
            pb = session.get_playback_info()
            tl = session.get_timeline_properties()

            title = (props.title or "").strip() if props else ""
            artist = (props.artist or "").strip() if props else ""
            album = (props.album_title or "").strip() if props else ""
            src_app = _pretty_source_app(session.source_app_user_model_id)
            status = int(pb.playback_status) if pb else 0
            playing = (status == int(PlaybackStatus.PLAYING))
            paused = (status == int(PlaybackStatus.PAUSED))

            rate = 1.0
            try:
                if pb is not None and pb.playback_rate is not None:
                    r_val = float(pb.playback_rate)
                    if 0.25 <= r_val <= 4.0:
                        rate = r_val
            except Exception:
                rate = 1.0

            pos_sec = 0.0
            dur_sec = 0.0
            last_upd_dt = None
            if tl is not None:
                try:
                    pos_sec = max(0.0, float(tl.position.total_seconds()))
                except Exception:
                    pos_sec = 0.0
                try:
                    dur_sec = max(0.0, float(tl.end_time.total_seconds()))
                except Exception:
                    dur_sec = 0.0
                try:
                    last_upd_dt = getattr(tl, "last_updated_time", None)
                except Exception:
                    last_upd_dt = None

            is_active = bool(title or artist) and (playing or paused)
            track_key = (src_app, title, artist, round(dur_sec, 1))
            now_utc_ts = time.time()
            now_mono = time.monotonic()

            with self._lock:
                prev_tl = self._prev_tl_state
                computed_pos, anchor_mono = compute_live_position(
                    raw_pos_sec=pos_sec,
                    dur_sec=dur_sec,
                    playing=playing,
                    last_updated_dt=last_upd_dt,
                    playback_rate=rate,
                    now_utc_ts=now_utc_ts,
                    now_mono=now_mono,
                    prev_state=prev_tl,
                    track_key=track_key,
                )
                self._prev_tl_state = (
                    (track_key, pos_sec, playing, computed_pos, anchor_mono)
                    if is_active else None
                )
                self._info = MediaInfo(
                    active=is_active,
                    playing=playing,
                    title=title,
                    artist=artist,
                    album=album,
                    source_app=src_app,
                    position_sec=computed_pos,
                    duration_sec=dur_sec,
                    last_updated=anchor_mono,
                    playback_rate=rate,
                )
        except Exception:
            pass
