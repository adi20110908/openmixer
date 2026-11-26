"""
OpenMixer Macro & Hotkey Controller
Allows triggering mixer actions (Mute Mic, Toggle Discord route, etc.) via local WebSocket API.
Can be triggered from command line, Stream Deck, or background hotkey daemon.
"""

import sys
import json
import asyncio
import websockets

API_URI = "ws://localhost:8255"

async def send_mixer_action(action_dict: dict):
    try:
        async with websockets.connect(API_URI) as ws:
            # Consume init state
            await ws.recv()
            await ws.send(json.dumps(action_dict))
            print(f"[Macro] Sent action: {action_dict}")
    except Exception as e:
        print(f"[Macro] Error connecting to OpenMixer on {API_URI}: {e}")

def mute_strip(strip_id: int, mute: bool):
    cmd = {"action": "SET_STRIP_MUTE", "strip_id": strip_id, "mute": mute}
    asyncio.run(send_mixer_action(cmd))

def toggle_route(strip_id: int, bus_id: int, enabled: bool):
    cmd = {"action": "SET_ROUTING", "strip_id": strip_id, "bus_id": bus_id, "enabled": enabled}
    asyncio.run(send_mixer_action(cmd))

def set_gain(strip_id: int, gain_db: float):
    cmd = {"action": "SET_STRIP_GAIN", "strip_id": strip_id, "gain_db": gain_db}
    asyncio.run(send_mixer_action(cmd))

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python src/macros.py mute <strip_id> <0|1>")
        print("  python src/macros.py route <strip_id> <bus_id> <0|1>")
        print("  python src/macros.py gain <strip_id> <gain_db>")
        sys.exit(0)

    cmd_type = sys.argv[1].lower()
    if cmd_type == "mute" and len(sys.argv) >= 4:
        mute_strip(int(sys.argv[2]), bool(int(sys.argv[3])))
    elif cmd_type == "route" and len(sys.argv) >= 5:
        toggle_route(int(sys.argv[2]), int(sys.argv[3]), bool(int(sys.argv[4])))
    elif cmd_type == "gain" and len(sys.argv) >= 4:
        set_gain(int(sys.argv[2]), float(sys.argv[3]))
