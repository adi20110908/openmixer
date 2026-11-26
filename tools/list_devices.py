import sounddevice as sd

host_apis = sd.query_hostapis()
print("=== AVAILABLE AUDIO HOST APIS ===")
for i, api in enumerate(host_apis):
    print(f"[{i}] {api['name']} (Devices: {len(api['devices'])})")

print("\n=== WASAPI DEVICES ===")
wasapi_id = next((i for i, api in enumerate(host_apis) if "WASAPI" in api["name"]), None)
if wasapi_id is not None:
    for i, dev in enumerate(sd.query_devices()):
        if dev["hostapi"] == wasapi_id:
            in_ch = dev["max_input_channels"]
            out_ch = dev["max_output_channels"]
            io_str = []
            if in_ch > 0: io_str.append(f"IN: {in_ch}ch")
            if out_ch > 0: io_str.append(f"OUT: {out_ch}ch")
            print(f"Device [{i}]: {dev['name']} ({', '.join(io_str)}) - Default SR: {dev['default_samplerate']}Hz")
