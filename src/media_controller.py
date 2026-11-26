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
from typing import Optional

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

    def current_position_sec(self) -> float:
        if not self.active:
            return 0.0
        pos = self.position_sec
        if self.playing and self.last_updated > 0:
            pos += max(0.0, time.monotonic() - self.last_updated)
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


class SystemMediaController:
    """
    Thread-safe background WinRT SMTC watcher + remote command dispatcher.
    Polls active Windows media playback smoothly (~1 Hz) and executes
    play/pause/next/previous/stop commands immediately on demand.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._info = MediaInfo()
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
                return

            props = await session.try_get_media_properties_async()
            pb = session.get_playback_info()
            tl = session.get_timeline_properties()

            title = (props.title or "").strip() if props else ""
            artist = (props.artist or "").strip() if props else ""
            album = (props.album_title or "").strip() if props else ""
            status = int(pb.playback_status) if pb else 0
            playing = (status == int(PlaybackStatus.PLAYING))
            paused = (status == int(PlaybackStatus.PAUSED))

            pos_sec = 0.0
            dur_sec = 0.0
            if tl is not None:
                try:
                    pos_sec = max(0.0, float(tl.position.total_seconds()))
                    dur_sec = max(0.0, float(tl.end_time.total_seconds()))
                except Exception:
                    pass

            is_active = bool(title or artist) and (playing or paused)
            info = MediaInfo(
                active=is_active,
                playing=playing,
                title=title,
                artist=artist,
                album=album,
                source_app=_pretty_source_app(session.source_app_user_model_id),
                position_sec=pos_sec,
                duration_sec=dur_sec,
                last_updated=time.monotonic(),
            )
            with self._lock:
                self._info = info
        except Exception:
            pass
