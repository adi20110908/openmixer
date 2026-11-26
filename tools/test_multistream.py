"""
Verification of simultaneous multi-device streams in sounddevice
"""
import sounddevice as sd
import numpy as np
import time

print("Testing simultaneous device opening...")
devices = sd.query_devices()

# Test opening default input and default output
in_dev = sd.default.device[0]
out_dev = sd.default.device[1]

print(f"Testing input device [{in_dev}]: {devices[in_dev]['name']}")
print(f"Testing output device [{out_dev}]: {devices[out_dev]['name']}")

try:
    in_stream = sd.InputStream(device=in_dev, channels=2, samplerate=48000, blocksize=256)
    out_stream = sd.OutputStream(device=out_dev, channels=2, samplerate=48000, blocksize=256)
    in_stream.start()
    out_stream.start()
    print("Both streams started successfully!")
    time.sleep(0.5)
    in_stream.stop()
    out_stream.stop()
    in_stream.close()
    out_stream.close()
    print("Multi-stream verification: SUCCESS!")
except Exception as e:
    print(f"Multi-stream error: {e}")
