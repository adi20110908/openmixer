"""
OpenMixer Control & Telemetry Server (WebSocket + HTTP)
Streams 60 FPS audio meters and accepts real-time JSON-RPC mixer commands.
"""

import asyncio
import json
import os
import sounddevice as sd
import websockets
from http.server import SimpleHTTPRequestHandler
import socketserver
import threading
from typing import Set, Optional, Dict, Any
from state_manager import StateManager
from audio_engine import AudioEngine

HTTP_PORT = 8254
WS_PORT   = 8255

class OpenMixerServer:
    def __init__(self, state_mgr: StateManager, engine: AudioEngine, web_dir: str):
        self.state_mgr = state_mgr
        self.engine = engine
        self.web_dir = web_dir
        self.clients: Set[websockets.WebSocketServerProtocol] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    def start(self):
        # Start HTTP server for serving the UI files
        http_thread = threading.Thread(target=self._run_http_server, name="OpenMixer-HTTP", daemon=True)
        http_thread.start()

        # Start WebSocket server for live telemetry and commands
        ws_thread = threading.Thread(target=self._run_ws_server, name="OpenMixer-WS", daemon=True)
        ws_thread.start()
        print(f"[Server] Web Dashboard: http://localhost:{HTTP_PORT}")
        print(f"[Server] WebSocket API: ws://localhost:{WS_PORT}")

    def _run_http_server(self):
        os.chdir(self.web_dir)
        handler = SimpleHTTPRequestHandler
        # Allow immediate socket reuse
        socketserver.TCPServer.allow_reuse_address = True
        try:
            with socketserver.TCPServer(("0.0.0.0", HTTP_PORT), handler) as httpd:
                httpd.serve_forever()
        except Exception as e:
            print(f"[Server] HTTP Server error: {e}")

    def _run_ws_server(self):
        try:
            asyncio.run(self._async_ws_main())
        except Exception as e:
            print(f"[Server] WebSocket server error: {e}")

    async def _async_ws_main(self):
        async with websockets.serve(self._ws_handler, "0.0.0.0", WS_PORT):
            await self._telemetry_broadcast_loop()

    async def _ws_handler(self, websocket):
        self.clients.add(websocket)
        try:
            # Send initial state and device list upon connection
            devices_info = self._get_device_list()
            initial_msg = {
                "type": "INIT_STATE",
                "state": self.state_mgr.to_dict(),
                "devices": devices_info
            }
            await websocket.send(json.dumps(initial_msg))

            async for message in websocket:
                try:
                    cmd = json.loads(message)
                    await self._handle_command(cmd, websocket)
                except Exception as ex:
                    print(f"[Server] Error handling command: {ex}")
        finally:
            self.clients.remove(websocket)

    def _get_device_list(self):
        devices = sd.query_devices()
        in_devs = []
        out_devs = []
        for idx, d in enumerate(devices):
            if d['max_input_channels'] > 0:
                in_devs.append({"id": idx, "name": d['name'], "channels": d['max_input_channels']})
            if d['max_output_channels'] > 0:
                out_devs.append({"id": idx, "name": d['name'], "channels": d['max_output_channels']})
        return {"inputs": in_devs, "outputs": out_devs}

    async def _handle_command(self, cmd: dict, sender):
        action = cmd.get("action")

        if action == "SET_STRIP_GAIN":
            strip_id = cmd["strip_id"]
            gain_db = float(cmd["gain_db"])
            self.state_mgr.strips[strip_id].gain_db = gain_db
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_STRIP_PAN":
            strip_id = cmd["strip_id"]
            pan = float(cmd["pan"])
            self.state_mgr.strips[strip_id].pan = pan
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_STRIP_MUTE":
            strip_id = cmd["strip_id"]
            mute = bool(cmd["mute"])
            self.state_mgr.strips[strip_id].mute = mute
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_STRIP_SOLO":
            strip_id = cmd["strip_id"]
            solo = bool(cmd["solo"])
            self.state_mgr.strips[strip_id].solo = solo
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_ROUTING":
            strip_id = cmd["strip_id"]
            bus_id = cmd["bus_id"]
            enabled = bool(cmd["enabled"])
            self.state_mgr.strips[strip_id].routing[bus_id] = enabled
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_BUS_GAIN":
            bus_id = cmd["bus_id"]
            gain_db = float(cmd["gain_db"])
            self.state_mgr.buses[bus_id].gain_db = gain_db
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_BUS_MUTE":
            bus_id = cmd["bus_id"]
            mute = bool(cmd["mute"])
            self.state_mgr.buses[bus_id].mute = mute
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "SET_STRIP_DSP":
            strip_id = cmd["strip_id"]
            s = self.state_mgr.strips[strip_id]
            if "gate_enabled" in cmd: s.gate_enabled = bool(cmd["gate_enabled"])
            if "gate_threshold_db" in cmd: s.gate_threshold_db = float(cmd["gate_threshold_db"])
            if "comp_enabled" in cmd: s.comp_enabled = bool(cmd["comp_enabled"])
            if "comp_threshold_db" in cmd: s.comp_threshold_db = float(cmd["comp_threshold_db"])
            if "comp_ratio" in cmd: s.comp_ratio = float(cmd["comp_ratio"])
            if "eq_mid_gain_db" in cmd: s.eq_mid_gain_db = float(cmd["eq_mid_gain_db"])
            self.state_mgr.save_to_disk()
            await self._broadcast_state_update()

        elif action == "ASSIGN_STRIP_DEVICE":
            strip_id = cmd["strip_id"]
            dev_id = cmd.get("device_id")
            self.engine.update_strip_device(strip_id, dev_id)
            await self._broadcast_state_update()

        elif action == "ASSIGN_BUS_DEVICE":
            bus_id = cmd["bus_id"]
            dev_id = cmd.get("device_id")
            self.engine.update_bus_device(bus_id, dev_id)
            await self._broadcast_state_update()

    async def _broadcast_state_update(self):
        if not self.clients:
            return
        msg = json.dumps({
            "type": "STATE_UPDATE",
            "state": self.state_mgr.to_dict()
        })
        for c in list(self.clients):
            try:
                await c.send(msg)
            except Exception:
                pass

    async def _telemetry_broadcast_loop(self):
        """Broadcasts real-time VU meter data at 60 FPS (~16.6ms)"""
        while True:
            if self.clients:
                telemetry = self.engine.get_telemetry()
                msg = json.dumps({
                    "type": "METER_FRAME",
                    "telemetry": telemetry
                })
                for c in list(self.clients):
                    try:
                        await c.send(msg)
                    except Exception:
                        pass
            await asyncio.sleep(0.0166)
