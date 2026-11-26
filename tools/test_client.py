import asyncio
import json
import websockets

async def test_client():
    uri = "ws://localhost:8255"
    print(f"Connecting to {uri}...")
    async with websockets.connect(uri) as ws:
        # 1. Receive initial state
        init_raw = await ws.recv()
        init_msg = json.loads(init_raw)
        assert init_msg["type"] == "INIT_STATE", f"Expected INIT_STATE, got {init_msg['type']}"
        print(f"Received INIT_STATE successfully!")
        print(f"  Strips count: {len(init_msg['state']['strips'])}")
        print(f"  Buses count : {len(init_msg['state']['buses'])}")
        print(f"  Inputs found: {len(init_msg['devices']['inputs'])}")
        print(f"  Outputs found: {len(init_msg['devices']['outputs'])}")

        # 2. Receive meter telemetry frames
        meter_raw = await ws.recv()
        meter_msg = json.loads(meter_raw)
        assert meter_msg["type"] == "METER_FRAME"
        print(f"Received METER_FRAME: {len(meter_msg['telemetry']['strips'])} strip meters, {len(meter_msg['telemetry']['buses'])} bus meters")

        # 3. Test sending command: Set Strip 0 Gain to -3.5 dB
        print("Testing SET_STRIP_GAIN command...")
        await ws.send(json.dumps({
            "action": "SET_STRIP_GAIN",
            "strip_id": 0,
            "gain_db": -3.5
        }))

        # Wait for state update
        while True:
            resp_raw = await ws.recv()
            resp = json.loads(resp_raw)
            if resp["type"] == "STATE_UPDATE":
                assert resp["state"]["strips"][0]["gain_db"] == -3.5
                print("SET_STRIP_GAIN verified: Strip 0 Gain is now -3.5 dB!")
                break

        # 4. Test sending command: Toggle Route Strip 0 to Bus 5 (B1)
        print("Testing SET_ROUTING command...")
        await ws.send(json.dumps({
            "action": "SET_ROUTING",
            "strip_id": 0,
            "bus_id": 5,
            "enabled": True
        }))

        while True:
            resp_raw = await ws.recv()
            resp = json.loads(resp_raw)
            if resp["type"] == "STATE_UPDATE":
                assert resp["state"]["strips"][0]["routing"][5] is True
                print("SET_ROUTING verified: Strip 0 -> Bus 5 is routed!")
                break

    print("\n>>> ALL WEBSOCKET & API TESTS PASSED! <<<")

if __name__ == "__main__":
    asyncio.run(test_client())
