import comtypes
from comtypes import CLSCTX_ALL
from pycaw.pycaw import AudioUtilities, IAudioSessionManager2, IAudioSessionControl2, ISimpleAudioVolume
from pycaw.constants import EDataFlow, DEVICE_STATE
import psutil

comtypes.CoInitialize()
try:
    devices = AudioUtilities.GetAllDevices(
        data_flow=EDataFlow.eRender.value,
        device_state=DEVICE_STATE.ACTIVE.value
    )
    for dev in devices:
        if not any(k in (dev.FriendlyName or "") for k in ("VoiceMeeter", "Realtek", "CABLE")):
            continue
        try:
            imm = AudioUtilities.GetDeviceEnumerator().GetDevice(dev.id)
            mgr_iface = imm.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None)
            mgr = mgr_iface.QueryInterface(IAudioSessionManager2)
            enum = mgr.GetSessionEnumerator()
            count = enum.GetCount()
            apps = []
            for i in range(count):
                ctl = enum.GetSession(i)
                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                pid = ctl2.GetProcessId()
                if pid > 0:
                    try:
                        pname = psutil.Process(pid).name()
                    except Exception:
                        pname = f"PID {pid}"
                    vol_ctl = ctl.QueryInterface(ISimpleAudioVolume)
                    apps.append(f"{pname} ({vol_ctl.GetMasterVolume():.2f}, M={bool(vol_ctl.GetMute())})")
            print(f"[{dev.FriendlyName}] -> {apps}")
        except Exception as e:
            print(f"[{dev.FriendlyName}] error: {e}")
finally:
    comtypes.CoUninitialize()
