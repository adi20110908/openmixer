# OpenMixer Potato x64 (v0.13)
### Free, Open-Source Virtual Audio Mixer Console

OpenMixer Potato is a standalone, single-file native Windows desktop virtual audio mixer (`OpenMixer.exe`) — completely free, open-source, independent from Voicemeeter, with zero paywalls, zero nag screens, and zero session timeouts.

---

## What's New in v0.13

1. **Fixed Locked App Volume / `AUDCLNT_E_DEVICE_IN_USE` & Zombie USB/IP PDOs:**
   - Automatically detects and flushes zombie USB/IP PDOs on `ROOT\USB\0001` after `usbip detach -a`, disables Windows **Exclusive Mode** on all 6 OpenMixer virtual audio endpoints in `OpenMixerAudioService.exe`, prevents `msft_topo` topology attachment races with cleaner attach/detach settle delays, refreshes `Audiosrv` cleanly on service upgrades (`OpenMixer_Setup_v0.13.exe`), and prevents accidental volume drags when clicking app titles in `MiniAppRow`.

## What's New in v0.12

1. **Reliable Cold-Boot & Manual-Start 6/6 Port Recovery:**
   - Replaced slow PowerShell PnP checks (`timeout` at boot) with fast native `pnputil.exe` (`~110 ms`), cleared false `"Indítsd újra a gépet"` lockups when `usbip2_filter` is already `RUNNING`, added continuous background port auto-healing on both automatic and manual launches, and added clean single-instance takeover in `OpenMixer.exe`.
   - Hardened `OpenMixerAudioService.exe` cold-boot readiness (`Audiosrv` check, `9.0 s` PnP settle window, `5 s` fast recovery watchdog).

## What's New in v0.11

1. **Instant Post-Reboot Driver & 6-Port Availability (`OpenMixerAudio` `start= auto` + Fast `pnputil`):**
   - Fixed the ~144-second `delayed-auto` boot delay so `OpenMixerAudio` starts immediately at Windows boot (`start= auto`, `depend= Tcpip`) using fast native `pnputil.exe` (~100 ms) instead of slow PowerShell loops, keeping all 6 OpenMixer ports active permanently across restarts.
2. **Immediate Logon Auto-Start (`OpenMixerAutoStart` Task, Zero Delay):**
   - Replaced delayed `HKCU\Run` startup with an interactive zero-delay (`PT0S`, AboveNormal Priority `4`) Windows logon task (`OpenMixerAutoStart`) in `OpenMixer_Setup_v0.11.exe`.

## What's New in v0.10

1. **Glitch-Free, Drift-Free Real-Time Audio Engine:**
   - **Adaptive Continuous Jitter Buffers (`FastRingBuffer`):** Added a `960`-frame (`20 ms`) prefill cushion and continuous proportional fractional-phase clock-drift tracking (mini-ASRC) so hardware, USB/IP, and mixer clocks stay sample-accurate with zero clicks or hard skips.
   - **10 ms (`480`-Frame) Hardware Alignment + Vectorized LTI EQ:** Aligned `AudioEngine` and WASAPI callbacks (`480` frames) 1:1 with `OpenMixerAudioService` USB/IP bursts and Windows shared-mode audio periods, replaced pure-Python sample EQ loops with 7.4× faster GIL-free vectorized LTI `BiquadFilterPy`, enabled 1 ms Windows multimedia timer + real-time thread priority, smoothed fader transitions, and enlarged `256 KB` UDP bridge buffers.

## What's New in v0.9

1. **Fixed Window Drag Jump & Negative-Coordinate Multi-Monitor Positioning:**
   - Fixed the Tcl/Tk `+{x}+{y}` geometry bug so dragging the Top Bar tracks the cursor 1:1 with zero jumping on both primary and left-hand (`x < 0`) monitors, restored exact saved positions across taskbar registration, made the full Top Bar background draggable, and centered FX/EQ/VBAN dialogs over the active monitor.
2. **UI & Stability Refinements:**
   - Fixed `SystemMonitorWidget` tooltip placement on negative-X monitors (and hides on drag), eliminated idle Cassette Deck redraws, fixed Virtual Strip EQ label startup colors, and made `openmixer_config.json` writes crash-safe/atomic.

## What's New in v0.8

1. **Smooth Live Media Timer (SMTC Timeline Anchoring):**
   - Fixed the Windows SMTC position snapshot bug so Spotify, Opera, Chrome, Edge, and VLC elapsed playback timers count smoothly every second through the Cassette Deck.
2. **Multi-Monitor Window Position Memory:**
   - Remembers both window coordinates (`window_x`, `window_y`) and which display the console was placed on (including negative-coordinate secondary monitors) across restarts and resolution switches.
3. **Toggleable Top-Bar System Monitor (`CPU · RAM · DISK · GPU · NET`):**
   - Compact Xubuntu-style vertical bar monitor inline in the Top Bar showing CPU, RAM, combined all-disk I/O (`DISK`), NVIDIA GPU utilization (`GPU`), and combined network throughput (`NET`), toggleable from **`Menu → Show System Monitor`**.

## What's New in v0.7

1. **Larger Default UI & Resolution Presets Menu:**
   - Default console size increased to **`1480 × 768` (`115%`)** with larger knobs, faders, meters, Cassette Deck, and fonts.
   - Switch live anytime from **`Menu → Window Size / Resolution`**: `100% (1288×668)`, `115% (1480×768)`, `125% (1610×835)`, `140% (1804×935)`, or `Auto-Fit to Screen` — persisted in `openmixer_config.json`.
2. **Smart Version-Diff Updater (`OpenMixer_Setup_v0.7.exe`):**
   - Setup inspects installed vs. bundled component versions/hashes (`install_manifest.json` + SHA-256) and skips unchanged WHQL drivers and `OpenMixerAudio` ports automatically on app-only updates.

## What's New in v0.6

1. **Clean Single-Direction Endpoints in Windows Sound Settings ("Gépház"):**
   - **Playback / Hangszórók ONLY:** `OpenMixer Input`, `OpenMixer Aux Input`, `OpenMixer VAIO3 Input` (no duplicate microphone clutter).
   - **Recording / Mikrofon ONLY:** `OpenMixer B1`, `OpenMixer B2`, `OpenMixer B3` (no duplicate speaker clutter).
   - Physical outputs (`A1–A5`) drive your physical headphones and speakers directly.
2. **Built-In Native `OpenMixerAudio` Service & First-Boot Reliability:**
   - Replaced `VirtualCables.exe` with OpenMixer's own native x64 UAC 2.0 USB/IP audio service (`OpenMixerAudioService.exe`) + direct `127.0.0.1:32410` UDP PCM bridge.
   - Automatically recovers wedged `ROOT\USB\0001` `USB\VID_0000&PID_0000` (Code 43) ports and attaches all 6 cables cleanly **one-by-one** (`zero-copy` mode) so `OpenMixer Ports: 6/6` works on first launch.

## What's New in v0.5

1. **Strict Driver Health Repair + Paced 6/6 Virtual Port Self-Healing (`OpenMixer_Setup_v0.5.exe`):**
   - Setup verifies both `usbip2_ude` and `usbip2_filter` kernel drivers; if either is missing or broken, it performs a clean uninstall and reinstall of WHQL `USBip-0.9.8.1-x64.exe`.
   - Registers the `OpenMixerPortSync` Windows boot task (`SYSTEM`, 15 s after startup) and paced per-cable attach (`1-1`..`1-6`) to eliminate Code 43 (`VID_0000&PID_0000`) and silent-stream dropouts.
   - Includes built-in headless 6/6 WASAPI `GetMixFormat` + live audio pass-through verification (`OpenMixer.exe --verify-ports`).

## What's New in v0.4

1. **Windows Auto-Start on Boot Option (`OpenMixer_Setup_v0.5.exe`):**
   - You can now toggle **"Indítás automatikusan a Windows bekapcsolásakor"** directly in `OpenMixer_Setup_v0.5.exe` to automatically launch `OpenMixer.exe --autostart` when Windows starts (`HKCU\...\Run\OpenMixerPotato`).
   - When started via `--autostart`, OpenMixer automatically performs multi-stage delayed rescans (`8s / 18s / 30s`) if all 6 OpenMixer virtual ports haven't finished attaching during login.

---

## Previous Highlighted Features (v0.3)

1. **100% Automatic Driver & Virtual Port Installation via `OpenMixer_Setup_v0.5.exe`:**
   - You no longer need any in-app driver setup wizard inside the mixer console.
   - Running **`OpenMixer_Setup_v0.5.exe`** automatically installs the WHQL-signed `usbip-win2` transport driver, configures **all 6 dedicated OpenMixer virtual audio ports** (`latency_ms = 40`) as a persistent Windows service (`VirtualCables`), and preserves your `openmixer_config.json` & `Recordings/` on updates.
   - **Clean 1-Time Reboot Flow (Prevents Windows Sound Settings Freezes):** When `usbip2_filter.sys` is freshly installed onto USB 3.0 Root Hubs (`DN_NEED_RESTART`), the installer keeps the virtual USB service paused until after you reboot via the **`Újraindítás most`** button so Windows Sound Settings and all 6 OpenMixer ports initialize cleanly.

2. **Dedicated OpenMixer Virtual Audio Ports (Zero Voicemeeter Dependency):**
   - **Virtual Inputs (Windows Playback → Strips 6–8, WASAPI):** `OpenMixer Input`, `OpenMixer Aux Input`, `OpenMixer VAIO3 Input`
   - **Independent Virtual Bus Outputs (Buses B1–B3 → Windows Recording Mics for Discord / OBS / Teams, WASAPI):** `OpenMixer B1`, `OpenMixer B2`, `OpenMixer B3`
   - Physical output buses (`A1`–`A5`) and virtual output buses (`B1`–`B3`) each have completely independent WASAPI device bindings with automatic multi-format (`Float32` / `Int32` / `Int16`, `48000 Hz`) fallback.

3. **Live Media Playback & Transport Control Inside the Built-In Cassette Deck:**
   - Automatically detects active Windows media playback (**Spotify, Opera, Chrome, Edge, YouTube, VLC**, etc.) via Windows Media Control (SMTC) directly in the standalone `OpenMixer.exe`.
   - Displays the live track title, artist, source app, elapsed/total time, animated spinning reels, and progress bar right in the Cassette Deck with **Previous (`◀◀`), Next (`▶▶`), Play/Pause (`▶`/`❚❚`), Stop (`■`)** controls.
   - Click the `LIVE` / `BUS` badge on the right side of the cassette window to switch freely between **Live Media Mode** and **WAV Tape Recorder/Player Mode**.

4. **Versioned Project & Seamless Installer/Updater (`OpenMixer_Setup_v0.5.exe`):**
   - Both the project (`VERSION`, `src/version.py`, `CHANGELOG.md`) and setup executable (`OpenMixer_Setup_v0.5.exe`) are versioned and auto-increment on every release.
   - Automatically detects existing installations, backs up `openmixer_config.json` (`.pre_v0.5.bak`), and preserves user configuration and `Recordings/` 100%.

---

## Standalone Executables

Both executables at the project root are **100% self-contained** (no Python, no extra folders, no `.bat` scripts required):

- **`OpenMixer_Setup_v0.5.exe`** — Elevated standalone GUI Installer & Updater (embeds `OpenMixer.exe`, `openmixer.ico`, `VirtualCables.exe`, and WHQL `USBip-0.9.8.1-x64.exe`). Automatically verifies & installs drivers + all 6 OpenMixer virtual ports + boot sync task, optionally configures Windows auto-start on boot, upgrades existing installs while preserving `openmixer_config.json`, creates Desktop/Start Menu shortcuts, and handles reboot prompts cleanly.
- **`OpenMixer.exe`** — Standalone portable virtual audio mixer console (`v0.5`). Copy anywhere and double-click to launch.
