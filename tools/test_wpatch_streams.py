import time
import numpy as np
import pyaudiowpatch as pa

p = pa.PyAudio()

wasapi_info = p.get_host_api_info_by_type(pa.paWASAPI)
wasapi_idx = wasapi_info["index"]
print("WASAPI Host API index:", wasapi_idx)
print("Default WASAPI Input :", wasapi_info["defaultInputDevice"], p.get_device_info_by_index(wasapi_info["defaultInputDevice"])["name"])
print("Default WASAPI Output:", wasapi_info["defaultOutputDevice"], p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])["name"])

# Find physical mic, loopback, and speakers
mic_dev = None
lb_dev = None
spk_dev = None

for i in range(p.get_device_count()):
    d = p.get_device_info_by_index(i)
    if d["hostApi"] != wasapi_idx:
        continue
    name = d["name"]
    if d.get("isLoopbackDevice", False) and "VoiceMeeter Input" in name and lb_dev is None:
        lb_dev = d
    elif not d.get("isLoopbackDevice", False) and d["maxInputChannels"] > 0 and "1080P CAMERA" in name and mic_dev is None:
        mic_dev = d
    elif d["maxOutputChannels"] > 0 and "Realtek" in name and "Hangszórók" in name and spk_dev is None:
        spk_dev = d

print("Testing Mic     :", mic_dev["index"], mic_dev["name"] if mic_dev else None)
print("Testing Loopback:", lb_dev["index"], lb_dev["name"] if lb_dev else None)
print("Testing Output  :", spk_dev["index"], spk_dev["name"] if spk_dev else None)

counts = {"mic": 0, "lb": 0, "out": 0}

def make_in_cb(key):
    def cb(in_data, frame_count, time_info, status):
        counts[key] += 1
        return (None, pa.paContinue)
    return cb

def out_cb(in_data, frame_count, time_info, status):
    counts["out"] += 1
    silence = np.zeros((frame_count, 2), dtype=np.float32).tobytes()
    return (silence, pa.paContinue)

streams = []
try:
    if mic_dev:
        s1 = p.open(format=pa.paFloat32, channels=min(2, mic_dev["maxInputChannels"]),
                    rate=int(mic_dev["defaultSampleRate"]), input=True,
                    input_device_index=mic_dev["index"], frames_per_buffer=256,
                    stream_callback=make_in_cb("mic"))
        s1.start_stream()
        streams.append(s1)
    if lb_dev:
        s2 = p.open(format=pa.paFloat32, channels=min(2, lb_dev["maxInputChannels"]),
                    rate=int(lb_dev["defaultSampleRate"]), input=True,
                    input_device_index=lb_dev["index"], frames_per_buffer=256,
                    stream_callback=make_in_cb("lb"))
        s2.start_stream()
        streams.append(s2)
    if spk_dev:
        s3 = p.open(format=pa.paFloat32, channels=min(2, spk_dev["maxOutputChannels"]),
                    rate=int(spk_dev["defaultSampleRate"]), output=True,
                    output_device_index=spk_dev["index"], frames_per_buffer=256,
                    stream_callback=out_cb)
        s3.start_stream()
        streams.append(s3)

    time.sleep(0.5)
    print("Callback counts after 0.5s:", counts)
finally:
    for s in streams:
        s.stop_stream()
        s.close()
    p.terminate()
print("WASAPI + Loopback multi-stream test: PASSED!")
