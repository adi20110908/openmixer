"""Central version & component version definitions for OpenMixer Potato & Smart Diff Installer."""

APP_NAME = "OpenMixer Potato"
APP_VERSION = "0.12"
APP_VERSION_TAG = f"v{APP_VERSION}"
APP_VERSION_TUPLE = (0, 12, 0, 0)
SETUP_EXE_NAME = f"OpenMixer_Setup_{APP_VERSION_TAG}.exe"

# Component versions used by OpenMixer_Setup_vX.Y.exe to diff updates and skip unchanged driver/port installs
UI_APP_VERSION = "0.12"
AUDIO_SERVICE_VERSION = "0.12"
USBIP_DRIVER_VERSION = "0.9.8.1"
