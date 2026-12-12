# OpenMixer Potato — Linux x86_64 Edition (Ubuntu & Fedora)

A native Linux port of **OpenMixer Potato**, engineered for **PipeWire** and **PulseAudio** on **Ubuntu (22.04 / 24.04+)** and **Fedora (39 / 40 / 41+)**.

## Key Features on Linux
- **6 Dedicated Unidirectional Virtual Audio Cables (Zero Root Needed):**
  - **Speakers / Playback Only (`Audio/Sink`):** `OpenMixer Input` (`GAMES`), `OpenMixer Aux Input` (`AUX`), `OpenMixer VAIO3 Input` (`Stream`).
  - **Microphones / Capture Only (`Audio/Source/Virtual` on PipeWire / `module-remap-source` on PulseAudio):** `OpenMixer B1`, `OpenMixer B2`, `OpenMixer B3`.
  - Optional persistent PipeWire drop-in (`~/.config/pipewire/pipewire.conf.d/99-openmixer-potato.conf`) and XDG Login Autostart (`~/.config/autostart/openmixer-potato.desktop`) toggleable right from **Menu**.
- **Native Low-Latency Linux Audio I/O:** Direct `libpulse-simple.so.0` + `pw-cat` streaming at 48 kHz / 10 ms (`480` frames), adaptive drift-free `FastRingBuffer`, vectorized LTI EQ, Denoiser, Noise Gate, Compressor, IntelliPan, Reverb, Ping-Pong Delay, Cassette WAV Player/Recorder, and VBAN UDP.
- **Live MPRIS2 Media Controller:** Controls Spotify, Firefox, Chrome, Opera, VLC, etc. via `playerctl` or built-in `gdbus` MPRIS2.
- **Per-App Volume Mixer:** Adjusts individual app streams routed into `OpenMixer Input / Aux / VAIO3` live via `pactl`.
- **Top-Bar Mini System Monitor:** Toggleable `CPU | RAM | DISK | GPU (NVIDIA/AMD/Intel) | NET` widget.

---

## Installation

### Ubuntu / Debian (`.deb`)
```bash
sudo apt install ./openmixer-potato_0.13_all.deb
openmixer-potato
```

### Fedora / RHEL / openSUSE (`.rpm`)
```bash
sudo dnf install ./openmixer-potato-0.13-1.noarch.rpm
openmixer-potato
```

### Portable Any-Distro AppImage (`.AppImage`)
```bash
chmod +x OpenMixer-Potato-0.13-x86_64.AppImage
./OpenMixer-Potato-0.13-x86_64.AppImage
```

---

## CLI Utilities
- `openmixer-potato --self-test` — Runs headless DSP, parser, and core verification.
- `openmixer-potato --setup-ports` — Creates all 6 OpenMixer PipeWire/PulseAudio virtual cables.
- `openmixer-potato --remove-ports` — Unloads all OpenMixer virtual modules.
- `openmixer-potato --verify-ports` — Prints active PipeWire/PulseAudio cable diagnostics.
