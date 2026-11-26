import pyaudiowpatch as pa

p = pa.PyAudio()
wasapi_idx = None
for i in range(p.get_host_api_count()):
    info = p.get_host_api_info_by_index(i)
    print(f"HostAPI [{i}]: {info['name']} (devices: {info['deviceCount']})")
    if "WASAPI" in info["name"]:
        wasapi_idx = i

print("\n=== WASAPI INPUTS (incl. Loopback) ===")
for i in range(p.get_device_count()):
    d = p.get_device_info_by_index(i)
    if d["hostApi"] == wasapi_idx and d["maxInputChannels"] > 0:
        lb = " [LOOPBACK]" if d.get("isLoopbackDevice", False) else ""
        print(f"  [{i:2d}] {d['name']}{lb} | ch={d['maxInputChannels']} sr={int(d['defaultSampleRate'])}")

print("\n=== WASAPI OUTPUTS ===")
for i in range(p.get_device_count()):
    d = p.get_device_info_by_index(i)
    if d["hostApi"] == wasapi_idx and d["maxOutputChannels"] > 0:
        print(f"  [{i:2d}] {d['name']} | ch={d['maxOutputChannels']} sr={int(d['defaultSampleRate'])}")

p.terminate()
