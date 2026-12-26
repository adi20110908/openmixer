"""
OpenMixer Potato (Linux) - MPRIS2 Live Media Controller
Integrates Spotify, Firefox, Chrome/Opera, VLC, Rhythmbox, etc. directly into
the built-in Cassette Deck using `playerctl` (if available) or standard `gdbus` MPRIS2.
"""

import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple


def _pretty_player_name(raw_id: str) -> str:
    low = (raw_id or "").lower()
    if "spotify" in low:
        return "Spotify"
    if "opera" in low:
        return "Opera"
    if "chromium" in low:
        return "Chromium"
    if "chrome" in low:
        return "Chrome"
    if "firefox" in low:
        return "Firefox"
    if "vlc" in low:
        return "VLC"
    if "brave" in low:
        return "Brave"
    if "tidal" in low:
        return "TIDAL"
    if "rhythmbox" in low:
        return "Rhythmbox"
    if "clementine" in low:
        return "Clementine"
    if not raw_id:
        return "Media"
    name = raw_id.replace("org.mpris.MediaPlayer2.", "").split(".")[0]
    return (name[:1].upper() + name[1:])[:14]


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

    if prev_state is not None:
        prev_key, prev_raw, prev_playing, prev_pos, prev_mono = prev_state
        if prev_key == track_key and prev_playing and abs(raw - prev_raw) < 0.05:
            return prev_pos, prev_mono

    if dur > 0:
        raw = min(raw, dur)
    return raw, now_mono


def parse_gdbus_mpris_props(raw: str, bus_name: str = "") -> Optional[Dict[str, Any]]:
    """Parses `gdbus call ... Properties.GetAll org.mpris.MediaPlayer2.Player` output."""
    if not raw or "PlaybackStatus" not in raw:
        return None
    m_st = re.search(r"'PlaybackStatus':\s*<'([^']+)'>", raw)
    status = m_st.group(1) if m_st else "Stopped"
    playing = (status.lower() == "playing")
    paused = (status.lower() == "paused")

    m_title = re.search(r"'xesam:title':\s*<'([^']*)'>", raw)
    title = m_title.group(1).strip() if m_title else ""

    m_artist = re.search(r"'xesam:artist':\s*<\['([^']*)'", raw)
    artist = m_artist.group(1).strip() if m_artist else ""

    m_album = re.search(r"'xesam:album':\s*<'([^']*)'>", raw)
    album = m_album.group(1).strip() if m_album else ""

    m_len = re.search(r"'mpris:length':\s*<(?:uint64|int64)?\s*(\d+)>", raw)
    dur_sec = (int(m_len.group(1)) / 1_000_000.0) if m_len else 0.0

    m_pos = re.search(r"'Position':\s*<(?:int64|uint64)?\s*(-?\d+)>", raw)
    pos_sec = max(0.0, int(m_pos.group(1)) / 1_000_000.0) if m_pos else 0.0

    m_rate = re.search(r"'Rate':\s*<([0-9.]+)>", raw)
    rate = float(m_rate.group(1)) if m_rate else 1.0

    return {
        "bus_name": bus_name,
        "source_app": _pretty_player_name(bus_name),
        "playing": playing,
        "paused": paused,
        "title": title,
        "artist": artist,
        "album": album,
        "position_sec": pos_sec,
        "duration_sec": dur_sec,
        "rate": rate,
    }


def _run_silent(args: list, timeout: float = 2.5) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            args, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        return res.returncode, (res.stdout or "").strip()
    except Exception:
        return -1, ""


class SystemMediaController:
    """Thread-safe Linux MPRIS2 media watcher and command dispatcher."""

    def __init__(self):
        self._lock = threading.Lock()
        self._info = MediaInfo()
        self._prev_tl_state: Optional[tuple] = None
        self._cmd_queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._active_bus: Optional[str] = None
        self._has_playerctl = shutil.which("playerctl") is not None
        self._has_gdbus = shutil.which("gdbus") is not None

    def start(self):
        if self._running or (not self._has_playerctl and not self._has_gdbus):
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, name="OpenMixer-MPRIS2", daemon=True)
        self._thread.start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        try:
            self._cmd_queue.put_nowait(None)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=1.2)
            self._thread = None
        with self._lock:
            self._info = MediaInfo(active=False)
            self._prev_tl_state = None

    def get_info(self) -> MediaInfo:
        with self._lock:
            m = self._info
            return MediaInfo(
                active=m.active, playing=m.playing, title=m.title, artist=m.artist,
                album=m.album, source_app=m.source_app, position_sec=m.position_sec,
                duration_sec=m.duration_sec, last_updated=m.last_updated,
                playback_rate=m.playback_rate,
            )

    def send_command(self, cmd: str):
        if self._running:
            self._cmd_queue.put(cmd)

    def _poll_loop(self):
        self._refresh_state()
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
            if cmd:
                self._exec_cmd(cmd)
                while True:
                    try:
                        extra = self._cmd_queue.get_nowait()
                        if extra is None:
                            return
                        self._exec_cmd(extra)
                    except queue.Empty:
                        break
            self._refresh_state()

    def _exec_cmd(self, cmd: str):
        if self._has_playerctl:
            sub = {"play_pause": "play-pause", "next": "next", "prev": "previous", "stop": "stop"}.get(cmd)
            if sub:
                _run_silent(["playerctl", sub])
                return
        if self._has_gdbus and self._active_bus:
            method = {
                "play_pause": "PlayPause",
                "next": "Next",
                "prev": "Previous",
                "stop": "Stop",
            }.get(cmd)
            if method:
                _run_silent([
                    "gdbus", "call", "--session",
                    "--dest", self._active_bus,
                    "--object-path", "/org/mpris/MediaPlayer2",
                    "--method", f"org.mpris.MediaPlayer2.Player.{method}",
                ])

    def _query_via_playerctl(self) -> Optional[Dict[str, Any]]:
        rc, out = _run_silent([
            "playerctl", "metadata", "--format",
            "{{playerName}}||{{status}}||{{title}}||{{artist}}||{{album}}||{{position}}||{{mpris:length}}",
        ])
        if rc != 0 or not out or "||" not in out:
            return None
        parts = out.splitlines()[0].split("||")
        if len(parts) < 7:
            return None
        player, st, title, artist, album, pos_us, len_us = parts[:7]
        try:
            pos_sec = max(0.0, float(pos_us) / 1_000_000.0) if pos_us.strip() else 0.0
        except Exception:
            pos_sec = 0.0
        try:
            dur_sec = max(0.0, float(len_us) / 1_000_000.0) if len_us.strip() else 0.0
        except Exception:
            dur_sec = 0.0
        st_l = st.strip().lower()
        return {
            "bus_name": player,
            "source_app": _pretty_player_name(player),
            "playing": (st_l == "playing"),
            "paused": (st_l == "paused"),
            "title": title.strip(),
            "artist": artist.strip(),
            "album": album.strip(),
            "position_sec": pos_sec,
            "duration_sec": dur_sec,
            "rate": 1.0,
        }

    def _query_via_gdbus(self) -> Optional[Dict[str, Any]]:
        if not self._has_gdbus:
            return None
        rc, out = _run_silent([
            "gdbus", "call", "--session",
            "--dest", "org.freedesktop.DBus",
            "--object-path", "/org/freedesktop/DBus",
            "--method", "org.freedesktop.DBus.ListNames",
        ])
        if rc != 0 or not out:
            return None
        buses = re.findall(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9._-]+", out)
        best = None
        for b in buses:
            rc2, p_out = _run_silent([
                "gdbus", "call", "--session",
                "--dest", b,
                "--object-path", "/org/mpris/MediaPlayer2",
                "--method", "org.freedesktop.DBus.Properties.GetAll",
                "org.mpris.MediaPlayer2.Player",
            ])
            if rc2 == 0:
                parsed = parse_gdbus_mpris_props(p_out, b)
                if parsed:
                    if parsed["playing"]:
                        self._active_bus = b
                        return parsed
                    if best is None and parsed["paused"]:
                        best = parsed
        if best is not None:
            self._active_bus = best["bus_name"]
        return best

    def _refresh_state(self):
        data = self._query_via_playerctl() if self._has_playerctl else None
        if data is None and self._has_gdbus:
            data = self._query_via_gdbus()

        if data is None:
            with self._lock:
                self._info = MediaInfo(active=False)
                self._prev_tl_state = None
            return

        is_active = bool(data["title"] or data["artist"]) and (data["playing"] or data["paused"])
        track_key = (data["source_app"], data["title"], data["artist"], round(data["duration_sec"], 1))
        now_utc = time.time()
        now_mono = time.monotonic()

        with self._lock:
            prev_tl = self._prev_tl_state
            computed_pos, anchor_mono = compute_live_position(
                raw_pos_sec=data["position_sec"],
                dur_sec=data["duration_sec"],
                playing=data["playing"],
                last_updated_dt=None,
                playback_rate=data["rate"],
                now_utc_ts=now_utc,
                now_mono=now_mono,
                prev_state=prev_tl,
                track_key=track_key,
            )
            self._prev_tl_state = (
                (track_key, data["position_sec"], data["playing"], computed_pos, anchor_mono)
                if is_active else None
            )
            self._info = MediaInfo(
                active=is_active,
                playing=data["playing"],
                title=data["title"],
                artist=data["artist"],
                album=data["album"],
                source_app=data["source_app"],
                position_sec=computed_pos,
                duration_sec=data["duration_sec"],
                last_updated=anchor_mono,
                playback_rate=data["rate"],
            )
