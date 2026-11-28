# OpenMixer Potato — Changelog

## v0.13 (2026-11-28)
- **Fixed CS2 / Game Volume Locked at `1` (`AUDCLNT_E_DEVICE_IN_USE`), Zombie USB/IP PDOs & Topology Race:**
  - Added zombie USB/IP PDO detection in `AttachManager.HealAllPortsPaced()` (`driver_src/OpenMixerAudioService.cs`): whenever any `VID_FFFF&PID_D001..D006` PDO survives `usbip detach -a` (such as a wedged cold-boot `\Device\USBPDO-8` that rejects shared streams with `0x8889000A`), `OpenMixerAudioService` automatically resets `ROOT\USB\0001` before re-attaching.
  - `OpenMixerAudioService` now automatically disables Windows **Exclusive Mode** (`{b3f8fa53-0004-438e-9003-51a46e139bfc},3 = 0`, `,4 = 0`) on all OpenMixer Render/Capture MMDevice endpoints during startup and port healing so no game or background utility can exclusively lock a shared virtual mixer cable.
  - Increased post-detach release delay (`1200 ms`), post-attach topology settle delay (`350 ms`), and inter-cable pacing (`250 ms`) in `HealAllPortsPaced` so `usbaudio2.sys` + `AudioEndpointBuilder` cleanly bind `msft_topo` every time (preventing fallback to software-only volume or `AUDCLNT_E_DEVICE_IN_USE`).
  - Updated `installer/setup_app.py` (`_restart_audiosrv_cleanly`) to refresh `Audiosrv` / `audiodg.exe` after upgrading `OpenMixerAudioService` before attaching the 6 cables so stale KS pin locks never carry over across service updates.
- **Accidental MiniAppRow Title-Click Guard (`src/widgets.py`):**
  - Clicking the top app-title / dot strip in `MiniAppRow` no longer drags that application's Windows per-app session volume down unintentionally.

## v0.12 (2026-11-28)
- **Fixed Cold-Boot 1/6 Ports & False "Restart PC" Lock (`src/virtual_ports.py`, `src/desktop_gui.py`, `driver_src/OpenMixerAudioService.cs`):**
  - Replaced slow `powershell.exe` queries in `check_pnp_6_ports()` and `check_usbip_reboot_needed()` (which timed out on startup and returned `0/6` even when all 6 OpenMixer ports were active!) with instant native `pnputil.exe` (~110 ms) and `sc.exe` (~30 ms) inspection.
  - Eliminated false-positive `need_reboot` lockups whenever `usbip2_filter` is already `RUNNING`, and replaced the one-shot `--autostart` rescan in `src/desktop_gui.py` with a continuous lightweight background port watchdog that automatically recovers `1/6 → 6/6` on both autostart and manual launches.
  - Made `OpenMixerAudioService` wait briefly for `Audiosrv` readiness on cold boots, increased per-cable PnP settle timeout from `5.5 s` to `9.0 s`, and shortened incomplete-port watchdog intervals from `15 s` to `5 s`.
- **Clean Single-Instance Manual Start (`main.py`):**
  - Automatically closes any stale/previous `OpenMixer.exe` instance when launching manually so duplicate instances never fight over UDP port `32410` or WASAPI endpoints.

## v0.11 (2026-11-27)
- **Fixed Post-Reboot Missing Drivers (`OpenMixerAudio` Service Delayed-Boot Bug):**
  - Switched `OpenMixerAudio` Windows Service from `start= delayed-auto` (which Windows delayed ~144 seconds after boot, leaving 0/6 ports active for > 2 minutes after restart!) to immediate `start= auto` with `depend= Tcpip` and `OnShutdown` handling (`driver_src/OpenMixerAudioService.cs`).
  - Replaced repeated slow `powershell.exe` queries (~1.5 s each) in `AttachManager` with native `pnputil.exe` parsing (~50–110 ms) and skipped redundant `usbip detach -a` delays when 0 ports are imported at cold boot, bringing all 6 OpenMixer audio ports up seconds after boot.
- **Instant Zero-Delay Windows Startup (`installer/setup_app.py`):**
  - Replaced Windows' throttled/alphabetical `HKCU\Run` autostart entry with an interactive zero-delay Task Scheduler logon task (`OpenMixerAutoStart`, `<Delay>PT0S</Delay>`, Priority `4`) so OpenMixer launches immediately upon Windows logon alongside Smart Diff (`v0.10 → v0.11`) upgrading only the app + `OpenMixerAudioService` (no WHQL driver reinstall or reboot required).
  - Extended `--autostart` background port recovery in `src/desktop_gui.py` to retry cleanly for up to ~3 minutes if Windows PnP is still initializing.

## v0.10 (2026-11-26)
- **Glitch-Free Audio Engine (`src/audio_engine.py`, `src/audio_bridge.py`, `main.py`):**
  - **Adaptive Continuous Drift-Free Jitter Buffers (`FastRingBuffer`):** Added a 20 ms (`960`-frame) jitter prefill cushion, click-free micro fade-in/fade-out guards, and continuous fractional-phase proportional rate tracking (mini-ASRC with `±5 ms` deadband and exact bit-transparent 1:1 copy fast path) — eliminating zero-gap underrun clicks and 64 ms hard buffer skips between USB/IP (`48001.4 Hz`), `_mix_loop`, and WASAPI hardware crystals.
  - **480-Frame (10.00 ms) Engine Quantum Alignment:** Aligned `AudioEngine`, `main.py`, and WASAPI hardware callbacks to `480` frames to match `OpenMixerAudioService`'s 10.00 ms USB/IP ISO bursts and Windows shared-mode Realtek periods 1:1 (eliminating back-to-back 0.01 ms callback bursts).
  - **Vectorized LTI `BiquadFilterPy` (7.4× Faster, Releases GIL):** Replaced per-sample Python EQ loops (`0.47 ms/band` holding the GIL) with exact block LTI `np.convolve` impulse/zero-input responses (`0.064 ms/band`).
  - **Real-Time Priority, 1 ms Windows Timer & Pre-Allocated Buffers:** Enabled `timeBeginPeriod(1)`, raised audio/bridge thread priority (`THREAD_PRIORITY_HIGHEST` / `ABOVE_NORMAL`), enlarged localhost UDP socket buffers (`256 KB`), smoothed fader transitions against zipper clicks, fixed `VbanSender` chunking for `480`-frame blocks, and eliminated per-tick NumPy heap allocations in `_mix_loop`.

## v0.9 (2026-11-26)
- **Fixed Multi-Monitor Top-Bar Drag Jump & Negative-X Position Restoration (`src/desktop_gui.py`):**
  - Corrected Tcl/Tk geometry formatting from `{x:+d}{y:+d}` (which Tcl interprets `-X` as distance from the right screen edge, causing the window to teleport/jump when grabbed or restored on left negative-X monitors) to `+{x}+{y}`, plus added a `_dragging` state guard in `_do_drag`, preserved startup position across `_register_taskbar_style`, and bound drag events across the entire non-button Top Bar (`logo` frame, `hw_info`, and `HARDWARE OUT` header).
- **Additional Bugfixes Found During Codebase Audit:**
  - Fixed `SystemMonitorWidget` hover tooltip negative-X monitor positioning (`+{tx}+{ty}`) and auto-hid the tooltip when starting a window drag (`src/widgets.py`).
  - Centered EQ6, Special FX, and VBAN modal dialogs over the active OpenMixer window & monitor instead of letting Windows spawn them off-monitor (`src/desktop_gui.py`).
  - Fixed Virtual Strip initial Treble/Mid/Bass EQ readout label colors on startup (`src/desktop_gui.py`).
  - Eliminated unnecessary 35 FPS Cassette Deck canvas redraws when idle/paused (`src/widgets.py`).
  - Hardened `openmixer_config.json` writes with atomic temp-file replacement (`os.replace`) and unified `ui_scale` lower bound (`0.85`..`1.50`) (`src/state_manager.py`).

## v0.8 (2026-11-26)
- **Fixed Live Media Playback Timer (`00:00 ↔ 00:01` / Pause-Resume Jump):**
  - Updated `src/media_controller.py` to anchor Windows SMTC `tl.position` against `tl.last_updated_time` (UTC) and `pb.playback_rate` (plus monotonic fallback when `last_updated_time` is unset) so elapsed track seconds count smoothly without resetting every poll cycle.
- **Exact Multi-Monitor Window Position Memory:**
  - Persists `(window_x, window_y)` in `openmixer_config.json` across restarts and drags, supporting multi-monitor topologies including negative-coordinate monitors (e.g. left secondary monitor `x < 0`), while keeping window scaling/resizing anchored on the active monitor.
- **Toggleable Top-Bar Mini System Monitor (`CPU · RAM · DISK · GPU · NET`):**
  - Added a compact Xubuntu-panel-style System Monitor widget in the Top Bar (`CPU`, `RAM`, combined all-disk `DISK`, `GPU`, `NET` vertical rounded bars with live hover readout) and **`Show System Monitor`** toggle in **`Menu`**, collected natively via `psutil` + `nvml.dll` with zero subprocess overhead.

## v0.7 (2026-11-26)
- **Larger Default Console UI & Live Resolution Presets Menu (`Window Size / Resolution`):**
  - Proportionally scaled all chassis panels, faders, rotary knobs, IntelliPan pads, Surround Panners, per-app volume sliders, and the Cassette Deck (`DEFAULT_UI_SCALE = 1.15` → **1480 × 768** default) for crisp readability.
  - Added a live **`Window Size / Resolution`** submenu inside **`Menu`** with presets: `Compact (1288×668 — 100%)`, `Standard (1480×768 — 115%)`, `Large (1610×835 — 125%)`, `XL / 1440p (1804×935 — 140%)`, and `Auto-Fit to Screen` — switching window size instantly without interrupting audio streams, saved cleanly to `openmixer_config.json`.
- **Smart Version-Diff Setup Updater (`OpenMixer_Setup_v0.7.exe`):**
  - Added per-component diff analysis (`analyze_update_diff` + `install_manifest.json` SHA-256 & component version comparison) comparing UI/app, WHQL `usbip-win2`, and `OpenMixerAudioService.exe` versions.
  - When updating `v0.6 → v0.7` (where drivers and virtual ports did not change and are healthy), Setup displays the exact diff table and automatically skips re-installing/restarting drivers & ports for an instant UI-only upgrade while 100% preserving `openmixer_config.json` (+ `.pre_v0.7.bak`) and `Recordings/`.
- **Archived Snapshot:** Preserved complete `v0.6` snapshot in `./backups/v0.6`.

## v0.6 (2026-11-26)
- **Built-In Native x64 Unidirectional Audio Service (`OpenMixerAudio` / `OpenMixerAudioService.exe`):** Replaced third-party `VirtualCables.exe` with OpenMixer's own native C# x64 USB Audio 2.0 service (`VID_FFFF&PID_D001..D006`) over Microsoft WHQL-signed `usbip-win2` + Windows in-box `usbaudio2.sys`.
- **Clean Single-Direction Endpoints in Windows Sound Settings ("Gépház"):**
  - **Playback / Hangszórók ONLY (Zero Microphones):** `OpenMixer Input`, `OpenMixer Aux Input`, `OpenMixer VAIO3 Input` (Apps play audio into OpenMixer; captured via low-latency `127.0.0.1:32410` UDP bridge instead of WASAPI loopback).
  - **Recording / Mikrofon ONLY (Zero Speakers):** `OpenMixer B1`, `OpenMixer B2`, `OpenMixer B3` (Mixed virtual bus outputs sent directly from `OpenMixer.exe` to Discord/OBS/games over UDP -> USB/IP ISO IN).
  - Physical hardware buses `A1–A5` remain clean hardware outputs (speakers/headphones).
- **First-Launch & Post-Boot Code-43 (`USB\VID_0000&PID_0000`) Self-Healing:**
  - Automatically detects and resets wedged `ROOT\USB\0001` USB/IP hub states via `pnputil /restart-device` inside `OpenMixer_Setup_v0.6.exe` AND inside the `OpenMixerAudio` Windows Service startup watchdog.
  - Strictly paces port attaches `1-1..1-6` **one-by-one** (`zero-copy` mode) waiting for Windows PnP confirmation after each cable, preventing the cold-boot burst enumeration failures that caused `OpenMixer Ports: 0/6`.
  - Automatically schedules multi-stage background port rescans at startup (`5s / 12s / 22s / 35s`) in `OpenMixer.exe` and migrates legacy bidirectional/Voicemeeter bindings safely while preserving `openmixer_config.json`.
- **Automated GitHub Sync & Release Pipeline (`tools/publish_release.py`):** Added GitHub repository configuration and release asset publisher for `OpenMixer.exe` and `OpenMixer_Setup_vX.Y.exe`.

## v0.5 (2026-11-26)
- **Strict Driver Integrity Verification & Clean Repair (`usbip2_ude` + `usbip2_filter`):** `OpenMixer_Setup_v0.5.exe` now verifies both `usbip2_ude` and `usbip2_filter.sys` (`sc query` + `pnputil /enum-drivers`). If `usbip2_filter.sys` is missing (which caused `0.0` silence in Windows USB audio streams), Setup cleanly uninstalls the broken USB/IP package, reinstalls WHQL `USBip-0.9.8.1-x64.exe`, and enforces a clean 1-time reboot.
- **Paced 1-by-1 6-Port Attach & Code-43 / `0x88890008` Self-Healing:** Replaced unpaced simultaneous attach with paced per-cable PnP attach + retry logic (`1-1`..`1-6`) both in `OpenMixer_Setup_v0.5.exe` and via a persistent `SYSTEM` Scheduled Task (`OpenMixerPortSync`) at Windows boot.
- **Built-In Headless 6/6 WASAPI & Audio Pass-Through Verifier (`OpenMixer.exe --verify-ports`):** Verifies all 6 playback & recording endpoints via `IAudioClient.GetMixFormat()` (`48000 Hz 2ch`) and runs a live inaudible `-36 dB` loopback audio pass-through check after setup when drivers are active.
- **Ghost Device Filtering & Multi-Stage Boot Rescan:** Filters corrupt `0 Hz` ghost WASAPI endpoints in `audio_engine.py`, shows missing-driver health diagnostics in the status bar, and retries boot-time port scans at `8s / 18s / 30s` under `--autostart`.

## v0.4 (2026-11-26)
- **Windows Auto-Start on Boot Option in `OpenMixer_Setup_v0.4.exe`:** Added a dedicated checkbox ("Indítás automatikusan a Windows bekapcsolásakor") in the installer/updater to register/unregister `OpenMixerPotato` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (`OpenMixer.exe --autostart`) and clean up the startup entry automatically via `Uninstall.bat`.
- **Boot-Time Virtual Port Rescan (`--autostart`):** When launched automatically at Windows startup, OpenMixer schedules a delayed port check (`8 s`) and cleanly re-scans if the `VirtualCables` service was still attaching the 6 OpenMixer ports during login.

## v0.3 (2026-11-25)
- **Automated Driver & 6-Port Setup Inside `OpenMixer_Setup_v0.3.exe`:** Moved 100% of WHQL `usbip-win2` driver and `VirtualCables` Windows service installation directly into `OpenMixer_Setup_v0.3.exe` (elevated via UAC), removing all in-app driver installation wizards and menus (`PORTS` button removed from the mixer console).
- **Fixed Windows Sound Settings Freeze & Reboot Guard:** Changed virtual cable latency from `12 ms` to the stable `40 ms` default, added USB 3.0 Root Hub `DN_NEED_RESTART` / `usbip2_filter` checks so the setup never starts the virtual USB audio service before the required 1-time Windows reboot completes, and prompts cleanly with an **`Újraindítás most`** button when a reboot is needed.
- **WASAPI-Only OpenMixer Port Binding & Audio Stream Hardening:** Fixed `detect_openmixer_ports()` and `resolve_device_id()` so OpenMixer virtual ports only bind via Windows WASAPI (never stale MME fallbacks), added multi-format (`Float32` / `Int32` / `Int16`, `48000 Hz`) stream open fallback, and accurate error reporting.
- **Fixed Frozen Live Media Control (`OpenMixer.exe`):** Bundled `winrt/__pyinstaller/hook-winrt.py` and full WinRT projection tables/namespaces (`_table.pywinrt`, `winrt.windows.foundation.collections`, `winrt.windows.storage.streams`, `winrt.system`) so Spotify / YouTube / Opera / Edge SMTC integration works natively inside the standalone `.exe`.

## v0.2 (2026-11-25)
- **Dedicated OpenMixer Virtual Audio Ports:** Added OpenMixer's own independent Windows Playback & Recording endpoints: `OpenMixer Input`, `OpenMixer Aux Input`, `OpenMixer VAIO3 Input`, `OpenMixer B1`, `OpenMixer B2`, `OpenMixer B3` — no Voicemeeter required!
- **Independent Bus Outputs:** Every Virtual Bus (`B1`–`B3`) auto-binds to its own dedicated `OpenMixer B1/B2/B3` virtual microphone port, while `A1`–`A5` independently target physical hardware outputs.
- **Built-in Live Media Controller in Cassette Deck:** Automatically detects active Windows media playback (Spotify, YouTube/Opera/Chrome/Edge, VLC, etc. via Windows SMTC WinRT), displays live track title, artist, progress bar, animated reels, and enables direct Skip Previous / Skip Next / Play-Pause / Stop right from the Cassette Deck!
- **Project & Installer Versioning (`v0.2`):** Unified version tracking (`src/version.py`, `VERSION`), versioned `OpenMixer_Setup_v0.2.exe`, and automatic update detection with `openmixer_config.json` and `Recordings/` preservation.

## v0.1 (2026-11-25)
- Initial standalone `OpenMixer.exe` & `setup.exe` release with clean frameless Voicemeeter Potato UI, 8×8 matrix routing, IntelliPan, Comp/Gate/Denoiser, 6-Band EQ, Special FX (Reverb/Delay), External FX, Cassette WAV Player/Recorder, VBAN, and live Windows per-app volume mixer.
