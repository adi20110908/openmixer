import sounddevice as sd

host_apis = sd.query_hostapis()
wdm_id = next((i for i, api in enumerate(host_apis) if "WDM-KS" in api["name"]), None)
print(f"=== WDM-KS DEVICES (Kernel Streaming for ultra-low latency) ===")
if wdm_id is not None:
    for i, dev in enumerate(sd.query_devices()):
        if dev["hostapi"] == wdm_id:
            in_ch = dev["max_input_channels"]
            out_ch = dev["max_output_channels"]
            print(f"Device [{i}]: {dev['name']} (in:{in_ch}, out:{out_ch})")
