"""
OpenMixer Potato v0.14 - Zero-Socket Native Windows SMTC Live Media Controller
Integrates Spotify, YouTube (Opera/Chrome/Edge), VLC, Apple Music, etc.
directly into the built-in Cassette Deck using WinRT SMTC async callbacks
with threading.Event (ZERO asyncio, ZERO loopback TCP socket pairs).
"""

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
    from winrt.windows.foundation import AsyncStatus
    HAS_WINRT_SMTC = True
except Exception as _winrt_exc:
    HAS_WINRT_SMTC = False
    WINRT_IMPORT_ERROR = f"{type(_winrt_exc).__name__}: {_winrt_exc}"


def _await_winrt(op, timeout: float = 2.0):
    """Awaits a WinRT IAsyncOperation/IAsyncAction using its native completed callback (zero asyncio/sockets)."""
    if op is None:
        return None
    ev = threading.Event()

    def _on_done(_info, _status):
        ev.set()

    try:
        op.completed = _on_done
    except Exception:
        # Fallback if operation already finished or completed property isn't writable
        pass

    try:
        status = getattr(op, "status", None)
        if status == AsyncStatus.STARTED:
            if not ev.wait(timeout):
                return None
    except Exception:
        if not ev.wait(timeout):
            return None

    try:
        if getattr(op, "status", None) != AsyncStatus.COMPLETED:
            return None
        return op.get_results()
    except Exception:
        return None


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

    if prev_state is not None:
        prev_key, prev_raw, prev_playing, prev_pos, prev_mono = prev_state
        if prev_key == track_key and prev_playing and abs(raw - prev_raw) < 0.05:
            return prev_pos, prev_mono

    if dur > 0:
        raw = min(raw, dur)
    return raw, now_mono


class SystemMediaController:
    """
    Thread-safe zero-socket WinRT SMTC watcher + remote command dispatcher.
    Uses Queue.get(timeout=...) + native WinRT completion callbacks (no asyncio event loop!).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._info = MediaInfo()
        self._prev_tl_state: Optional[tuple] = None
        self._cmd_queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_aumid: str = ""
        self._last_props: Tuple[str, str, str] = ("", "", "")
        self._last_props_ts: float = 0.0

    def start(self):
        if self._running or not HAS_WINRT_SMTC:
            return
        self._running = True
        self._thread = threading.Thread(target=self._thread_main, name="OpenMixer-SMTC", daemon=True)
        self._thread.start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        try:
            self._cmd_queue.put_nowait(None)
        except Exception:
            pass
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None
        with self._lock:
            self._info = MediaInfo(active=False)
            self._prev_tl_state = None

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
        if self._running and HAS_WINRT_SMTC and cmd:
            self._cmd_queue.put(cmd)

    def _thread_main(self):
        mgr = None
        try:
            mgr = _await_winrt(SMTCManager.request_async(), timeout=3.0)
        except Exception:
            mgr = None
        if mgr is None:
            return

        # Initial snapshot immediately on start
        self._refresh_state(mgr, force_props=True)

        while self._running:
            with self._lock:
                is_playing = self._info.playing
            poll_timeout = 1.0 if is_playing else 2.0

            try:
                cmd = self._cmd_queue.get(timeout=poll_timeout)
            except queue.Empty:
                cmd = ""

            if not self._running or cmd is None:
                break

            did_cmd = False
            if cmd:
                cmds = [cmd]
                while True:
                    try:
                        extra = self._cmd_queue.get_nowait()
                        if extra is None:
                            return
                        cmds.append(extra)
                    except queue.Empty:
                        break
                for c in cmds:
                    try:
                        session = self._pick_best_session(mgr)
                        if session is not None:
                            if c == "play_pause":
                                _await_winrt(session.try_toggle_play_pause_async(), timeout=1.5)
                            elif c == "next":
                                _await_winrt(session.try_skip_next_async(), timeout=1.5)
                            elif c == "prev":
                                _await_winrt(session.try_skip_previous_async(), timeout=1.5)
                            elif c == "stop":
                                ok = _await_winrt(session.try_stop_async(), timeout=1.5)
                                if not ok:
                                    _await_winrt(session.try_pause_async(), timeout=1.5)
                            did_cmd = True
                    except Exception:
                        pass

            self._refresh_state(mgr, force_props=did_cmd)

    def _pick_best_session(self, mgr):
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

    def _refresh_state(self, mgr, force_props: bool = False):
        try:
            session = self._pick_best_session(mgr)
            if session is None:
                self._last_aumid = ""
                self._last_props = ("", "", "")
                with self._lock:
                    self._info = MediaInfo(active=False)
                    self._prev_tl_state = None
                return

            aumid = str(session.source_app_user_model_id or "")
            src_app = _pretty_source_app(aumid)
            pb = session.get_playback_info()
            tl = session.get_timeline_properties()
            status = int(pb.playback_status) if pb else 0
            playing = (status == int(PlaybackStatus.PLAYING))
            paused = (status == int(PlaybackStatus.PAUSED))

            now_mono = time.monotonic()
            need_props = force_props or (aumid != self._last_aumid) or ((now_mono - self._last_props_ts) >= 2.0)
            if need_props:
                props = _await_winrt(session.try_get_media_properties_async(), timeout=1.5)
                if props is not None:
                    title = (props.title or "").strip()
                    artist = (props.artist or "").strip()
                    album = (props.album_title or "").strip()
                    self._last_props = (title, artist, album)
                self._last_aumid = aumid
                self._last_props_ts = now_mono
            title, artist, album = self._last_props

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
