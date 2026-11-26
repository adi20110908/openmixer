import sounddevice as sd

devices = sd.query_devices()
print(f"Total audio devices: {len(devices)}")

def find_best_device(keyword, is_input=True):
    matches = []
    for i, d in enumerate(devices):
        ch = d["max_input_channels"] if is_input else d["max_output_channels"]
        if ch > 0 and keyword.lower() in d["name"].lower():
            # Prefer WASAPI or WDM-KS
            host_api = sd.query_hostapis()[d["hostapi"]]["name"]
            matches.append((i, d["name"], host_api))
    return matches

print("\n--- Playback Endpoints (for Virtual Strips) ---")
for kw in ["VoiceMeeter Input", "VoiceMeeter Aux Input", "VoiceMeeter VAIO3 Input", "CABLE Input"]:
    res = find_best_device(kw, is_input=False)
    print(f"'{kw}': {res}")

print("\n--- Recording Endpoints (for Virtual Output Buses B1-B3) ---")
for kw in ["VoiceMeeter Output", "VoiceMeeter Aux Output", "VoiceMeeter VAIO3 Output", "CABLE Output"]:
    res = find_best_device(kw, is_input=True)
    print(f"'{kw}': {res}")

print("\n--- Physical Microphones ---")
print(find_best_device("Mikrofon", is_input=True))

print("\n--- Physical Speakers ---")
print(find_best_device("Hangszórók", is_input=False))
