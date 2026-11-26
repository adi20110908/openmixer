import comtypes
from pycaw.pycaw import AudioUtilities

comtypes.CoInitialize()
try:
    sessions = AudioUtilities.GetAllSessions()
    print(f"Found {len(sessions)} active Windows audio sessions:")
    for s in sessions:
        if s.Process:
            vol = s.SimpleAudioVolume.GetMasterVolume()
            mute = s.SimpleAudioVolume.GetMute()
            print(f"  PID {s.Process.pid:6d} | {s.Process.name():25s} | vol={vol:.2f} | mute={bool(mute)}")
finally:
    comtypes.CoUninitialize()
