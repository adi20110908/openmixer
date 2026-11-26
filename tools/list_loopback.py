import pyaudiowpatch as pa

p = pa.PyAudio()
print("=== WASAPI LOOPBACK DEVICES (Capture any playback endpoint!) ===")
for d in p.get_loopback_device_info_generator():
    print(f"[{d['index']}] {d['name']} (in:{d['maxInputChannels']}ch, sr:{int(d['defaultSampleRate'])}Hz)")
p.terminate()
