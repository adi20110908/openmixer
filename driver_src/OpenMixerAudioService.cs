// OpenMixer Potato v0.6 - Native x64 Unidirectional UAC 2.0 USB/IP Service
// Exports 6 dedicated single-direction USB Audio Class 2.0 endpoints via WHQL usbip-win2:
//   1-1  OpenMixer Input       (PID D001, Playback / Speaker ONLY -> Feeds Strip 6 GAMES)
//   1-2  OpenMixer Aux Input   (PID D002, Playback / Speaker ONLY -> Feeds Strip 7 AUX)
//   1-3  OpenMixer VAIO3 Input (PID D003, Playback / Speaker ONLY -> Feeds Strip 8 Stream)
//   1-4  OpenMixer B1          (PID D004, Recording / Mic ONLY   <- Fed by Bus B1)
//   1-5  OpenMixer B2          (PID D005, Recording / Mic ONLY   <- Fed by Bus B2)
//   1-6  OpenMixer B3          (PID D006, Recording / Mic ONLY   <- Fed by Bus B3)
// Bridges 48 kHz stereo PCM directly with OpenMixer.exe over zero-socket Shared Memory (Global\OpenMixerAudioShm_v1).

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace OpenMixerAudio
{
    internal static class NativeMethods
    {
        public static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);
        public const uint PAGE_READWRITE = 0x04;
        public const uint FILE_MAP_ALL_ACCESS = 0x000F001F;
        public const uint CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002;
        public const uint TIMER_ALL_ACCESS = 0x001F0003;
        public const uint WAIT_OBJECT_0 = 0x00000000;

        [StructLayout(LayoutKind.Sequential)]
        public struct SECURITY_ATTRIBUTES
        {
            public int nLength;
            public IntPtr lpSecurityDescriptor;
            public int bInheritHandle;
        }

        [DllImport("winmm.dll", EntryPoint = "timeBeginPeriod")]
        public static extern uint TimeBeginPeriod(uint uPeriod);

        [DllImport("winmm.dll", EntryPoint = "timeEndPeriod")]
        public static extern uint TimeEndPeriod(uint uPeriod);

        [DllImport("avrt.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr AvSetMmThreadCharacteristicsW(string taskName, out uint taskIndex);

        [DllImport("avrt.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool AvSetMmThreadPriority(IntPtr avrtHandle, int priority);

        [DllImport("avrt.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool AvRevertMmThreadCharacteristics(IntPtr avrtHandle);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr CreateWaitableTimerExW(IntPtr lpTimerAttributes, string lpTimerName, uint dwFlags, uint dwDesiredAccess);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool SetWaitableTimer(IntPtr hTimer, ref long pDueTime, int lPeriod, IntPtr pfnCompletionRoutine, IntPtr lpArgToCompletionRoutine, [MarshalAs(UnmanagedType.Bool)] bool fResume);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr CreateFileMappingW(IntPtr hFile, ref SECURITY_ATTRIBUTES lpFileMappingAttributes, uint flProtect, uint dwMaximumSizeHigh, uint dwMaximumSizeLow, string lpName);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr CreateFileMappingW(IntPtr hFile, IntPtr lpFileMappingAttributes, uint flProtect, uint dwMaximumSizeHigh, uint dwMaximumSizeLow, string lpName);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr MapViewOfFile(IntPtr hFileMappingObject, uint dwDesiredAccess, uint dwFileOffsetHigh, uint dwFileOffsetLow, UIntPtr dwNumberOfBytesToMap);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool UnmapViewOfFile(IntPtr lpBaseAddress);

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool CloseHandle(IntPtr hObject);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr LocalFree(IntPtr hMem);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool ConvertStringSecurityDescriptorToSecurityDescriptorW(string stringSecurityDescriptor, uint stringSDRevision, out IntPtr securityDescriptor, out uint securityDescriptorSize);

        private static readonly DateTime UnixEpoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
        public static long UtcNowMs()
        {
            return (long)(DateTime.UtcNow - UnixEpoch).TotalMilliseconds;
        }
    }

    internal sealed class ProAudioGuard : IDisposable
    {
        private IntPtr _avrtHandle = IntPtr.Zero;

        public ProAudioGuard()
        {
            try
            {
                uint taskIdx = 0;
                IntPtr h = NativeMethods.AvSetMmThreadCharacteristicsW("Pro Audio", out taskIdx);
                if (h != IntPtr.Zero)
                {
                    _avrtHandle = h;
                    NativeMethods.AvSetMmThreadPriority(h, 2); // AVRT_PRIORITY_CRITICAL
                }
            }
            catch { }
        }

        public void Dispose()
        {
            IntPtr h = _avrtHandle;
            _avrtHandle = IntPtr.Zero;
            if (h != IntPtr.Zero)
            {
                try { NativeMethods.AvRevertMmThreadCharacteristics(h); } catch { }
            }
        }
    }

    internal static class Be
    {
        public static ushort U16(byte[] b, int o) { return (ushort)((b[o] << 8) | b[o + 1]); }
        public static uint U32(byte[] b, int o)
        {
            return ((uint)b[o] << 24) | ((uint)b[o + 1] << 16) | ((uint)b[o + 2] << 8) | b[o + 3];
        }
        public static int I32(byte[] b, int o) { return unchecked((int)U32(b, o)); }

        public static void PutU16(byte[] b, int o, ushort v)
        {
            b[o] = (byte)(v >> 8);
            b[o + 1] = (byte)(v & 0xFF);
        }
        public static void PutU32(byte[] b, int o, uint v)
        {
            b[o] = (byte)(v >> 24);
            b[o + 1] = (byte)((v >> 16) & 0xFF);
            b[o + 2] = (byte)((v >> 8) & 0xFF);
            b[o + 3] = (byte)(v & 0xFF);
        }
        public static void PutI32(byte[] b, int o, int v) { PutU32(b, o, unchecked((uint)v)); }
    }

    internal sealed class AudioRingBuffer
    {
        private readonly float[] _buf; // interleaved stereo L,R
        private readonly int _capFrames;
        private int _readPos;
        private int _writePos;
        private int _count;
        private readonly object _lock = new object();

        public AudioRingBuffer(int capacityFrames = 16384)
        {
            _capFrames = capacityFrames;
            _buf = new float[capacityFrames * 2];
        }

        public void Clear()
        {
            lock (_lock)
            {
                _readPos = 0;
                _writePos = 0;
                _count = 0;
            }
        }

        public void Write(float[] stereoInterleaved, int frameOffset, int frames)
        {
            if (frames <= 0) return;
            lock (_lock)
            {
                // Cap buffered audio to ~120 ms (5760 frames) so mic latency stays tight
                int maxAllowed = 5760;
                if (frames >= maxAllowed)
                {
                    frameOffset += (frames - 1920);
                    frames = 1920;
                    _readPos = 0;
                    _writePos = 0;
                    _count = 0;
                }
                else if (_count + frames > maxAllowed)
                {
                    int drop = (_count + frames) - 2400; // snap back to 50ms
                    if (drop > _count) drop = _count;
                    _readPos = (_readPos + drop) % _capFrames;
                    _count -= drop;
                }

                for (int i = 0; i < frames; i++)
                {
                    int w = _writePos * 2;
                    int s = (frameOffset + i) * 2;
                    _buf[w] = stereoInterleaved[s];
                    _buf[w + 1] = stereoInterleaved[s + 1];
                    _writePos = (_writePos + 1) % _capFrames;
                }
                _count += frames;
            }
        }

        public int Read(float[] dstInterleaved, int frames)
        {
            lock (_lock)
            {
                int toRead = Math.Min(frames, _count);
                for (int i = 0; i < toRead; i++)
                {
                    int r = _readPos * 2;
                    int d = i * 2;
                    dstInterleaved[d] = _buf[r];
                    dstInterleaved[d + 1] = _buf[r + 1];
                    _readPos = (_readPos + 1) % _capFrames;
                }
                for (int i = toRead; i < frames; i++)
                {
                    int d = i * 2;
                    dstInterleaved[d] = 0f;
                    dstInterleaved[d + 1] = 0f;
                }
                _count -= toRead;
                return toRead;
            }
        }
    }

    internal sealed class CableSpec
    {
        public int Id;
        public ushort Pid;
        public string BusId;
        public string Name;
        public string Serial;
        public bool IsSpeaker; // true = Speaker-only (Playback IN to mixer), false = Mic-only (Recording OUT from mixer)
        public AudioRingBuffer MicRing = new AudioRingBuffer(16384);
        public volatile bool Mute = false;
        public volatile int VolumeQ8 = 0; // 1/256 dB signed (0 = 0 dB)
        public volatile uint SampleRate = 48000;
        public volatile bool Attached = false;
        public float[] SpeakerConvertScratch = new float[2048 * 2];
    }

    internal static class Uac2Descriptors
    {
        public static byte[] BuildDeviceDescriptor(ushort pid)
        {
            return new byte[]
            {
                18, 0x01,       // bLength, DEVICE
                0x00, 0x02,     // bcdUSB 2.00
                0xEF, 0x02, 0x01, // Misc / IAD
                64,             // bMaxPacketSize0
                0xFF, 0xFF,     // idVendor = 0xFFFF
                (byte)(pid & 0xFF), (byte)(pid >> 8), // idProduct
                0x01, 0x00,     // bcdDevice 1.00
                0x01,           // iManufacturer
                0x02,           // iProduct
                0x03,           // iSerialNumber
                0x01            // bNumConfigurations
            };
        }

        // Exact 145-byte (0x0091) UAC 2.0 unidirectional Config Descriptor:
        //   2 interfaces: Interface 0 (Audio Control, 64B AC block) + Interface 1 (Audio Streaming Alt0/Alt1)
        public static byte[] BuildConfigDescriptor(bool isSpeaker)
        {
            byte cat = isSpeaker ? (byte)0x01 : (byte)0x04; // 0x01 Desktop Speaker, 0x04 Microphone
            byte inTermId = isSpeaker ? (byte)0x01 : (byte)0x04;
            byte inTermTypeLo = isSpeaker ? (byte)0x01 : (byte)0x01; // 0x0101 USB Streaming vs 0x0201 Mic
            byte inTermTypeHi = isSpeaker ? (byte)0x01 : (byte)0x02;
            byte fuId = isSpeaker ? (byte)0x02 : (byte)0x05;
            byte outTermId = isSpeaker ? (byte)0x03 : (byte)0x06;
            byte outTermTypeLo = isSpeaker ? (byte)0x01 : (byte)0x01; // 0x0301 Speaker vs 0x0101 USB Streaming
            byte outTermTypeHi = isSpeaker ? (byte)0x03 : (byte)0x01;
            byte termLink = isSpeaker ? inTermId : outTermId;
            byte epAddr = isSpeaker ? (byte)0x01 : (byte)0x82;

            byte[] cfg = new byte[]
            {
                // Configuration Descriptor (9)
                9, 0x02, 0x91, 0x00, 2, 1, 0, 0x80, 50,
                // Interface Association Descriptor (8): Interfaces 0..1
                8, 0x0B, 0, 2, 0x01, 0x00, 0x20, 0,

                // Interface 0: Audio Control (9)
                9, 0x04, 0, 0, 0, 0x01, 0x01, 0x20, 0,
                // Class-Specific AC Interface Header (9): UAC 2.0, wTotalLength = 64 (0x0040)
                9, 0x24, 0x01, 0x00, 0x02, cat, 0x40, 0x00, 0x00,
                // Clock Source Descriptor (8): ID=9, Internal Programmable Clock, bmControls=0x05 (Freq RW)
                8, 0x24, 0x0A, 0x09, 0x05, 0x05, 0x00, 0x00,
                // Input Terminal Descriptor (17)
                17, 0x24, 0x02, inTermId, inTermTypeLo, inTermTypeHi, 0x00, 0x09, 2, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
                // Feature Unit Descriptor (18): Master (Mute RW + Vol RW = 0x0F), Ch1=0, Ch2=0
                18, 0x24, 0x06, fuId, inTermId, 0x0F, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
                // Output Terminal Descriptor (12)
                12, 0x24, 0x03, outTermId, outTermTypeLo, outTermTypeHi, 0x00, fuId, 0x09, 0x00, 0x00, 0x00,

                // Interface 1 Alt 0: Audio Streaming zero-bandwidth (9)
                9, 0x04, 1, 0, 0, 0x01, 0x02, 0x20, 0,
                // Interface 1 Alt 1: Audio Streaming active (9)
                9, 0x04, 1, 1, 1, 0x01, 0x02, 0x20, 0,
                // Class-Specific AS General Descriptor (16)
                16, 0x24, 0x01, termLink, 0x00, 0x01, 0x01, 0x00, 0x00, 0x00, 2, 0x03, 0x00, 0x00, 0x00, 0x00,
                // Type I Format Type Descriptor (6): 3 bytes/slot (24-bit)
                6, 0x24, 0x02, 0x01, 0x03, 24,
                // Standard Audio Data Endpoint (7): Isochronous Synchronous, wMaxPacketSize = 288 (0x0120), bInterval=1
                7, 0x05, epAddr, 0x0D, 0x20, 0x01, 0x01,
                // Class-Specific Audio Data Endpoint (8)
                8, 0x25, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00,
            };
            return cfg;
        }

        public static byte[] BuildStringDescriptor(string text)
        {
            byte[] utf16 = Encoding.Unicode.GetBytes(text);
            byte[] desc = new byte[2 + utf16.Length];
            desc[0] = (byte)desc.Length;
            desc[1] = 0x03;
            Buffer.BlockCopy(utf16, 0, desc, 2, utf16.Length);
            return desc;
        }

        public static byte[] BuildStringZero()
        {
            return new byte[] { 4, 0x03, 0x09, 0x04 };
        }
    }

    internal sealed class Logger
    {
        private static readonly object _lock = new object();
        private static string _logPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "OpenMixer", "OpenMixerAudio.log"
        );
        public static bool ConsoleMirror = false;

        public static void Init(bool toConsole)
        {
            ConsoleMirror = toConsole;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_logPath));
                if (File.Exists(_logPath) && new FileInfo(_logPath).Length > 1024 * 1024)
                {
                    File.WriteAllText(_logPath, string.Empty);
                }
            }
            catch { }
        }

        public static void Info(string msg)
        {
            string line = string.Format("{0:yyyy-MM-dd HH:mm:ss.fff}  {1}", DateTime.Now, msg);
            if (ConsoleMirror) Console.WriteLine(line);
            lock (_lock)
            {
                try { File.AppendAllText(_logPath, line + Environment.NewLine, Encoding.UTF8); } catch { }
            }
        }
    }

    internal sealed class SharedMemoryAudioBridge
    {
        public const uint SHM_MAGIC = 0x31584D4F; // "OMX1"
        public const uint SHM_VERSION = 1;
        public const int RING_CAP_FRAMES = 32768;
        public const int CHANNELS = 2;
        public const int SLOT_COUNT = 6;
        public const int HEADER_BYTES = 64;
        public const int SLOT_HDR_BYTES = 32;
        public const int SLOT_HDRS_OFFSET = 64;
        public const int RINGS_OFFSET = 256;
        public const int RING_BYTES = RING_CAP_FRAMES * CHANNELS * 4; // 262144 bytes
        public const int TOTAL_BYTES = RINGS_OFFSET + SLOT_COUNT * RING_BYTES; // 1573120 bytes
        public const string GLOBAL_NAME = "Global\\OpenMixerAudioShm_v1";
        public const string LOCAL_NAME = "Local\\OpenMixerAudioShm_v1";

        private readonly CableSpec[] _cables;
        private readonly string _customName;
        private IntPtr _hMap = IntPtr.Zero;
        private IntPtr _pView = IntPtr.Zero;
        private volatile bool _running;
        private Thread _hbThread;
        private readonly object[] _slotLocks = new object[SLOT_COUNT];

        public SharedMemoryAudioBridge(CableSpec[] cables, string customName = null)
        {
            _cables = cables;
            _customName = customName;
            for (int i = 0; i < SLOT_COUNT; i++) _slotLocks[i] = new object();
        }

        private static int SlotHdrOffset(int slotIdx) { return SLOT_HDRS_OFFSET + slotIdx * SLOT_HDR_BYTES; }
        private static int SlotRingOffset(int slotIdx) { return RINGS_OFFSET + slotIdx * RING_BYTES; }

        public void Start()
        {
            if (_running) return;
            _running = true;

            IntPtr sdPtr = IntPtr.Zero;
            IntPtr hMap = IntPtr.Zero;
            string chosenName = null;
            try
            {
                uint sdSize = 0;
                bool hasSd = NativeMethods.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    "D:(A;;GA;;;WD)S:(ML;;NW;;;LW)", 1, out sdPtr, out sdSize);

                string[] names = !string.IsNullOrEmpty(_customName)
                    ? new[] { _customName }
                    : new[] { GLOBAL_NAME, LOCAL_NAME };

                foreach (string name in names)
                {
                    if (hasSd && sdPtr != IntPtr.Zero)
                    {
                        var sa = new NativeMethods.SECURITY_ATTRIBUTES
                        {
                            nLength = Marshal.SizeOf(typeof(NativeMethods.SECURITY_ATTRIBUTES)),
                            lpSecurityDescriptor = sdPtr,
                            bInheritHandle = 0
                        };
                        hMap = NativeMethods.CreateFileMappingW(
                            NativeMethods.INVALID_HANDLE_VALUE, ref sa,
                            NativeMethods.PAGE_READWRITE, 0, (uint)TOTAL_BYTES, name);
                    }
                    else
                    {
                        hMap = NativeMethods.CreateFileMappingW(
                            NativeMethods.INVALID_HANDLE_VALUE, IntPtr.Zero,
                            NativeMethods.PAGE_READWRITE, 0, (uint)TOTAL_BYTES, name);
                    }
                    if (hMap != IntPtr.Zero)
                    {
                        chosenName = name;
                        break;
                    }
                }
            }
            finally
            {
                if (sdPtr != IntPtr.Zero) NativeMethods.LocalFree(sdPtr);
            }

            if (hMap == IntPtr.Zero)
            {
                Logger.Info("SharedMemory CreateFileMappingW failed err=" + Marshal.GetLastWin32Error());
                _running = false;
                return;
            }

            IntPtr pView = NativeMethods.MapViewOfFile(hMap, NativeMethods.FILE_MAP_ALL_ACCESS, 0, 0, (UIntPtr)TOTAL_BYTES);
            if (pView == IntPtr.Zero)
            {
                Logger.Info("SharedMemory MapViewOfFile failed err=" + Marshal.GetLastWin32Error());
                NativeMethods.CloseHandle(hMap);
                _running = false;
                return;
            }

            _hMap = hMap;
            _pView = pView;

            // Zero-initialize header + slot headers (preserve rings as clean zero)
            byte[] zeros = new byte[RINGS_OFFSET];
            Marshal.Copy(zeros, 0, _pView, RINGS_OFFSET);

            Marshal.WriteInt32(_pView, 0, unchecked((int)SHM_MAGIC));
            Marshal.WriteInt32(_pView, 4, (int)SHM_VERSION);
            Marshal.WriteInt32(_pView, 8, RING_CAP_FRAMES);
            Marshal.WriteInt32(_pView, 12, CHANNELS);
            Marshal.WriteInt32(_pView, 16, ComputeAttachedMask());
            Marshal.WriteInt32(_pView, 20, 0);
            Marshal.WriteInt64(_pView, 24, NativeMethods.UtcNowMs());
            Marshal.WriteInt64(_pView, 32, 0L);
            Thread.MemoryBarrier();

            _hbThread = new Thread(HeartbeatLoop) { IsBackground = true, Name = "OMX-SHM-HB", Priority = ThreadPriority.BelowNormal };
            _hbThread.Start();
            Logger.Info("SharedMemory audio bridge active: " + chosenName + " (zero sockets, " + TOTAL_BYTES + " bytes)");
        }

        private int ComputeAttachedMask()
        {
            int mask = 0;
            if (_cables != null)
            {
                for (int i = 0; i < _cables.Length && i < SLOT_COUNT; i++)
                {
                    if (_cables[i].Attached) mask |= (1 << i);
                }
            }
            return mask;
        }

        private void HeartbeatLoop()
        {
            while (_running)
            {
                IntPtr p = _pView;
                if (p != IntPtr.Zero)
                {
                    Marshal.WriteInt32(p, 16, ComputeAttachedMask());
                    Marshal.WriteInt64(p, 24, NativeMethods.UtcNowMs());
                }
                for (int i = 0; i < 5 && _running; i++) Thread.Sleep(100);
            }
        }

        public void Stop()
        {
            _running = false;
            try { if (_hbThread != null) _hbThread.Join(600); } catch { }
            _hbThread = null;
            IntPtr p = _pView;
            _pView = IntPtr.Zero;
            if (p != IntPtr.Zero)
            {
                try { Marshal.WriteInt64(p, 24, 0L); } catch { }
                try { NativeMethods.UnmapViewOfFile(p); } catch { }
            }
            IntPtr h = _hMap;
            _hMap = IntPtr.Zero;
            if (h != IntPtr.Zero)
            {
                try { NativeMethods.CloseHandle(h); } catch { }
            }
        }

        // Write Speaker-Input audio (portId 1..3) -> SHM slot 0..2
        public void PublishInputAudio(int portId, float[] stereoInterleaved, int frames)
        {
            if (!_running || frames <= 0 || portId < 1 || portId > 6) return;
            IntPtr p = _pView;
            if (p == IntPtr.Zero) return;

            int slot = portId - 1;
            int hdrOff = SlotHdrOffset(slot);
            int ringBase = SlotRingOffset(slot);

            lock (_slotLocks[slot])
            {
                long w = Marshal.ReadInt64(p, hdrOff);
                long r = Marshal.ReadInt64(p, hdrOff + 8);
                long avail = w - r;
                if (avail < 0 || avail > 6144)
                {
                    // Reader stalled or absent; keep writer moving without huge backlog
                    if (avail > 6144 && (avail - frames) > 6144)
                    {
                        // Avoid corrupting unread active region; only snap read pointer if client appears dead
                        long cliHb = Marshal.ReadInt64(p, 32);
                        if (cliHb == 0 || Math.Abs(NativeMethods.UtcNowMs() - cliHb) > 2500)
                        {
                            Marshal.WriteInt64(p, hdrOff + 8, w);
                        }
                    }
                }

                if (frames > RING_CAP_FRAMES)
                {
                    int skip = frames - 1920;
                    frames = 1920;
                    WriteRingFrames(p, ringBase, w, stereoInterleaved, skip * 2, frames);
                    w += frames;
                }
                else
                {
                    WriteRingFrames(p, ringBase, w, stereoInterleaved, 0, frames);
                    w += frames;
                }

                Thread.MemoryBarrier();
                Marshal.WriteInt64(p, hdrOff, w);
                Marshal.WriteInt32(p, hdrOff + 16, 1);
            }
        }

        private static void WriteRingFrames(IntPtr pView, int ringBase, long writeFrame, float[] src, int floatOffset, int frames)
        {
            int idx = (int)(writeFrame & (RING_CAP_FRAMES - 1));
            int first = Math.Min(frames, RING_CAP_FRAMES - idx);
            int second = frames - first;
            Marshal.Copy(src, floatOffset, IntPtr.Add(pView, ringBase + idx * 8), first * 2);
            if (second > 0)
            {
                Marshal.Copy(src, floatOffset + first * 2, IntPtr.Add(pView, ringBase), second * 2);
            }
        }

        // Read Bus-Output audio (portId 4..6) <- SHM slot 3..5
        public int ReadBusAudio(int portId, float[] dstInterleaved, int framesNeeded)
        {
            if (!_running || framesNeeded <= 0 || portId < 1 || portId > 6)
            {
                Array.Clear(dstInterleaved, 0, Math.Max(0, framesNeeded * 2));
                return 0;
            }
            IntPtr p = _pView;
            if (p == IntPtr.Zero)
            {
                Array.Clear(dstInterleaved, 0, framesNeeded * 2);
                return 0;
            }

            int slot = portId - 1;
            int hdrOff = SlotHdrOffset(slot);
            int ringBase = SlotRingOffset(slot);

            lock (_slotLocks[slot])
            {
                long w = Marshal.ReadInt64(p, hdrOff);
                long r = Marshal.ReadInt64(p, hdrOff + 8);
                long avail = w - r;
                if (avail < 0 || avail > RING_CAP_FRAMES - 128)
                {
                    r = Math.Max(0, w - 1440);
                    avail = w - r;
                    Marshal.WriteInt64(p, hdrOff + 8, r);
                }
                else if (avail > 4800)
                {
                    // Keep mic latency tight (~30 ms)
                    r = w - 1440;
                    avail = w - r;
                    Marshal.WriteInt64(p, hdrOff + 8, r);
                }

                int take = (int)Math.Min(framesNeeded, Math.Max(0, avail));
                if (take > 0)
                {
                    Thread.MemoryBarrier();
                    int idx = (int)(r & (RING_CAP_FRAMES - 1));
                    int first = Math.Min(take, RING_CAP_FRAMES - idx);
                    int second = take - first;
                    Marshal.Copy(IntPtr.Add(p, ringBase + idx * 8), dstInterleaved, 0, first * 2);
                    if (second > 0)
                    {
                        Marshal.Copy(IntPtr.Add(p, ringBase), dstInterleaved, first * 2, second * 2);
                    }
                    r += take;
                    Thread.MemoryBarrier();
                    Marshal.WriteInt64(p, hdrOff + 8, r);
                }
                if (take < framesNeeded)
                {
                    Array.Clear(dstInterleaved, take * 2, (framesNeeded - take) * 2);
                }
                return take;
            }
        }
    }

    internal sealed class UsbipServer
    {
        private readonly CableSpec[] _cables;
        private readonly SharedMemoryAudioBridge _bridge;
        private TcpListener _listener;
        private Thread _acceptThread;
        private volatile bool _running;

        public UsbipServer(CableSpec[] cables, SharedMemoryAudioBridge bridge)
        {
            _cables = cables;
            _bridge = bridge;
        }

        public void Start()
        {
            if (_running) return;
            _running = true;
            _listener = new TcpListener(IPAddress.Loopback, 3240);
            _listener.Start();
            _acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "OMX-USBIP-Accept" };
            _acceptThread.Start();
            Logger.Info("USB/IP server listening on 127.0.0.1:3240 with 6 unidirectional UAC 2.0 cables");
        }

        public void Stop()
        {
            _running = false;
            try { if (_listener != null) _listener.Stop(); } catch { }
            try { if (_acceptThread != null) _acceptThread.Join(500); } catch { }
        }

        private void AcceptLoop()
        {
            while (_running)
            {
                try
                {
                    TcpClient client = _listener.AcceptTcpClient();
                    client.NoDelay = true;
                    Thread t = new Thread(() => HandleClient(client)) { IsBackground = true, Priority = ThreadPriority.Highest };
                    t.Start();
                }
                catch
                {
                    if (!_running) break;
                }
            }
        }

        private static bool ReadExact(NetworkStream ns, byte[] buf, int offset, int count)
        {
            int read = 0;
            while (read < count)
            {
                int n = ns.Read(buf, offset + read, count - read);
                if (n <= 0) return false;
                read += n;
            }
            return true;
        }

        private static void WriteUsbDeviceInfo(byte[] buf, int off, CableSpec c, bool includeInterfaces)
        {
            Array.Clear(buf, off, includeInterfaces ? 320 : 312);
            byte[] pathBytes = Encoding.ASCII.GetBytes("/sys/devices/platform/openmixer/" + c.BusId);
            Buffer.BlockCopy(pathBytes, 0, buf, off, Math.Min(255, pathBytes.Length));
            byte[] busBytes = Encoding.ASCII.GetBytes(c.BusId);
            Buffer.BlockCopy(busBytes, 0, buf, off + 256, Math.Min(31, busBytes.Length));
            Be.PutU32(buf, off + 288, 1);                  // busnum
            Be.PutU32(buf, off + 292, (uint)c.Id);         // devnum
            Be.PutU32(buf, off + 296, 2);                  // USB_SPEED_FULL (12 Mbps)
            Be.PutU16(buf, off + 300, 0xFFFF);             // idVendor
            Be.PutU16(buf, off + 302, c.Pid);              // idProduct
            Be.PutU16(buf, off + 304, 0x0001);             // bcdDevice
            buf[off + 306] = 0xEF;                         // bDeviceClass
            buf[off + 307] = 0x02;                         // bDeviceSubClass
            buf[off + 308] = 0x01;                         // bDeviceProtocol
            buf[off + 309] = 1;                            // bConfigurationValue
            buf[off + 310] = 1;                            // bNumConfigurations
            buf[off + 311] = 2;                            // bNumInterfaces (AC + AS)
            if (includeInterfaces)
            {
                buf[off + 312] = 0x01; buf[off + 313] = 0x01; buf[off + 314] = 0x20; buf[off + 315] = 0x00;
                buf[off + 316] = 0x01; buf[off + 317] = 0x02; buf[off + 318] = 0x20; buf[off + 319] = 0x00;
            }
        }

        private void HandleClient(TcpClient client)
        {
            CableSpec attachedCable = null;
            try
            {
                using (client)
                using (NetworkStream ns = client.GetStream())
                {
                    byte[] opHdr = new byte[8];
                    if (!ReadExact(ns, opHdr, 0, 8)) return;
                    ushort code = Be.U16(opHdr, 2);

                    if (code == 0x8005) // OP_REQ_DEVLIST
                    {
                        byte[] rep = new byte[12 + _cables.Length * 320];
                        Be.PutU16(rep, 0, 0x0111);
                        Be.PutU16(rep, 2, 0x0005);
                        Be.PutU32(rep, 4, 0);
                        Be.PutU32(rep, 8, (uint)_cables.Length);
                        for (int i = 0; i < _cables.Length; i++)
                        {
                            WriteUsbDeviceInfo(rep, 12 + i * 320, _cables[i], true);
                        }
                        ns.Write(rep, 0, rep.Length);
                        return;
                    }
                    else if (code == 0x8003) // OP_REQ_IMPORT
                    {
                        byte[] busBytes = new byte[32];
                        if (!ReadExact(ns, busBytes, 0, 32)) return;
                        string busId = Encoding.ASCII.GetString(busBytes).TrimEnd('\0');
                        foreach (var c in _cables)
                        {
                            if (c.BusId == busId) { attachedCable = c; break; }
                        }
                        if (attachedCable == null)
                        {
                            byte[] fail = new byte[8];
                            Be.PutU16(fail, 0, 0x0111);
                            Be.PutU16(fail, 2, 0x0003);
                            Be.PutU32(fail, 4, 1);
                            ns.Write(fail, 0, fail.Length);
                            return;
                        }

                        byte[] rep = new byte[8 + 312];
                        Be.PutU16(rep, 0, 0x0111);
                        Be.PutU16(rep, 2, 0x0003);
                        Be.PutU32(rep, 4, 0);
                        WriteUsbDeviceInfo(rep, 8, attachedCable, false);
                        ns.Write(rep, 0, rep.Length);

                        attachedCable.Attached = true;
                        attachedCable.MicRing.Clear();
                        Logger.Info(string.Format("USB/IP imported {0} ({1}, {2})",
                            attachedCable.BusId, attachedCable.Name,
                            attachedCable.IsSpeaker ? "Speaker-ONLY" : "Mic-ONLY"));

                        RunUrbLoop(ns, attachedCable);
                    }
                }
            }
            catch (Exception ex)
            {
                if (_running && attachedCable != null)
                {
                    Logger.Info(string.Format("USB/IP session ended for {0}: {1}", attachedCable.BusId, ex.Message));
                }
            }
            finally
            {
                if (attachedCable != null)
                {
                    attachedCable.Attached = false;
                    attachedCable.MicRing.Clear();
                    Logger.Info("USB/IP session closed for " + attachedCable.BusId);
                }
            }
        }

        private sealed class IsoJob
        {
            public uint Seqnum;
            public int Direction; // 0=OUT, 1=IN
            public int Ep;
            public int NumPackets;
            public byte[] OutPayload;
            public byte[] IsoDescBytes;
        }

        private void RunUrbLoop(NetworkStream ns, CableSpec cable)
        {
            byte[] hdr = new byte[48];
            byte[] devDesc = Uac2Descriptors.BuildDeviceDescriptor(cable.Pid);
            byte[] cfgDesc = Uac2Descriptors.BuildConfigDescriptor(cable.IsSpeaker);
            byte[] str0 = Uac2Descriptors.BuildStringZero();
            byte[] str1 = Uac2Descriptors.BuildStringDescriptor("OpenMixer");
            byte[] str2 = Uac2Descriptors.BuildStringDescriptor(cable.Name);
            byte[] str3 = Uac2Descriptors.BuildStringDescriptor(cable.Serial);

            byte altSetting = 0;
            byte configVal = 1;
            object sendLock = new object();
            BlockingCollection<IsoJob> isoQueue = new BlockingCollection<IsoJob>(64);
            ConcurrentDictionary<uint, byte> unlinked = new ConcurrentDictionary<uint, byte>();
            int loopAlive = 1;

            Thread isoThread = new Thread(() =>
            {
                Stopwatch sw = Stopwatch.StartNew();
                long nextTick = sw.ElapsedTicks;
                long ticksPerMs = Stopwatch.Frequency / 1000;
                float[] micTmp = new float[2048 * 2];
                byte[] repScratch = new byte[65536];
                IntPtr hTimer = IntPtr.Zero;

                try
                {
                    hTimer = NativeMethods.CreateWaitableTimerExW(
                        IntPtr.Zero, null,
                        NativeMethods.CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                        NativeMethods.TIMER_ALL_ACCESS);
                    if (hTimer == IntPtr.Zero)
                    {
                        hTimer = NativeMethods.CreateWaitableTimerExW(
                            IntPtr.Zero, null, 0, NativeMethods.TIMER_ALL_ACCESS);
                    }
                }
                catch { hTimer = IntPtr.Zero; }

                using (new ProAudioGuard())
                {
                    try
                    {
                        foreach (var job in isoQueue.GetConsumingEnumerable())
                        {
                            if (!_running || Thread.VolatileRead(ref loopAlive) == 0) break;
                            byte dummy;
                            if (unlinked.TryRemove(job.Seqnum, out dummy)) continue;

                            long waitTicks = job.NumPackets * ticksPerMs;
                            long target = nextTick + waitTicks;
                            long now = sw.ElapsedTicks;
                            if (target < now - 40 * ticksPerMs)
                            {
                                // Reset phase if Windows paused/started streaming
                                nextTick = now;
                                target = now + waitTicks;
                            }
                            if (now < target && Thread.VolatileRead(ref loopAlive) != 0 && _running)
                            {
                                long remTicks = target - now;
                                if (hTimer != IntPtr.Zero)
                                {
                                    long due100ns = -(remTicks * 10000000L / Stopwatch.Frequency);
                                    if (due100ns < -500L) // > 0.05 ms
                                    {
                                        NativeMethods.SetWaitableTimer(hTimer, ref due100ns, 0, IntPtr.Zero, IntPtr.Zero, false);
                                        NativeMethods.WaitForSingleObject(hTimer, 50);
                                    }
                                }
                                else
                                {
                                    long remMs = remTicks / ticksPerMs;
                                    if (remMs >= 2) Thread.Sleep((int)(remMs - 1));
                                }
                            }
                            nextTick = target;

                            if (Thread.VolatileRead(ref loopAlive) == 0 || !_running) break;
                            if (unlinked.TryRemove(job.Seqnum, out dummy)) continue;

                            if (job.Direction == 0) // Speaker OUT -> OpenMixer Input
                            {
                                ProcessIsoOutAndReply(ns, sendLock, cable, job, ref repScratch);
                            }
                            else // Mic IN <- OpenMixer Bus B1/B2/B3
                            {
                                ProcessIsoInAndReply(ns, sendLock, cable, job, ref micTmp, ref repScratch);
                            }
                        }
                    }
                    catch { }
                    finally
                    {
                        if (hTimer != IntPtr.Zero)
                        {
                            try { NativeMethods.CloseHandle(hTimer); } catch { }
                        }
                    }
                }
            }) { IsBackground = true, Priority = ThreadPriority.Highest, Name = "OMX-ISO-" + cable.BusId };
            isoThread.Start();

            try
            {
                while (_running && Thread.VolatileRead(ref loopAlive) != 0)
                {
                    if (!ReadExact(ns, hdr, 0, 48)) break;
                    uint cmd = Be.U32(hdr, 0);
                    uint seqnum = Be.U32(hdr, 4);

                    if (cmd == 2) // USBIP_CMD_UNLINK
                    {
                        uint targetSeq = Be.U32(hdr, 20);
                        unlinked[targetSeq] = 1;
                        byte[] rep = new byte[48];
                        Be.PutU32(rep, 0, 4);      // USBIP_RET_UNLINK
                        Be.PutU32(rep, 4, seqnum);
                        Be.PutI32(rep, 20, 0);
                        lock (sendLock) { ns.Write(rep, 0, 48); }
                        continue;
                    }
                    if (cmd != 1) continue; // Only USBIP_CMD_SUBMIT

                    int dir = Be.I32(hdr, 12);
                    int ep = Be.I32(hdr, 16);
                    int bufLen = Be.I32(hdr, 24);
                    int numPkts = Be.I32(hdr, 32);

                    byte[] outData = null;
                    if (dir == 0 && bufLen > 0)
                    {
                        outData = new byte[bufLen];
                        if (!ReadExact(ns, outData, 0, bufLen)) break;
                    }

                    bool isIso = (ep != 0) && (numPkts > 0) && (numPkts < 0x10000);
                    byte[] isoDesc = null;
                    if (isIso)
                    {
                        isoDesc = new byte[numPkts * 16];
                        if (!ReadExact(ns, isoDesc, 0, isoDesc.Length)) break;
                    }

                    if (ep == 0)
                    {
                        byte[] payload;
                        int status = HandleControl(
                            hdr, 40, outData, devDesc, cfgDesc, str0, str1, str2, str3,
                            cable, ref configVal, ref altSetting, out payload
                        );
                        int actualLen = (dir == 1 && status == 0 && payload != null)
                            ? Math.Min(bufLen, payload.Length)
                            : ((dir == 0 && status == 0 && outData != null) ? outData.Length : 0);

                        byte[] rep = new byte[48 + (dir == 1 ? actualLen : 0)];
                        Be.PutU32(rep, 0, 3); // USBIP_RET_SUBMIT
                        Be.PutU32(rep, 4, seqnum);
                        Be.PutI32(rep, 20, status);
                        Be.PutI32(rep, 24, actualLen);
                        if (dir == 1 && actualLen > 0 && payload != null)
                        {
                            Buffer.BlockCopy(payload, 0, rep, 48, actualLen);
                        }
                        lock (sendLock) { ns.Write(rep, 0, rep.Length); }
                    }
                    else if (isIso)
                    {
                        isoQueue.Add(new IsoJob
                        {
                            Seqnum = seqnum,
                            Direction = dir,
                            Ep = ep,
                            NumPackets = numPkts,
                            OutPayload = outData,
                            IsoDescBytes = isoDesc
                        });
                    }
                    else
                    {
                        byte[] rep = new byte[48];
                        Be.PutU32(rep, 0, 3);
                        Be.PutU32(rep, 4, seqnum);
                        Be.PutI32(rep, 20, -32);
                        lock (sendLock) { ns.Write(rep, 0, 48); }
                    }
                }
            }
            finally
            {
                Interlocked.Exchange(ref loopAlive, 0);
                isoQueue.CompleteAdding();
                try { isoThread.Join(500); } catch { }
            }
        }

        private void ProcessIsoOutAndReply(NetworkStream ns, object sendLock, CableSpec cable, IsoJob job, ref byte[] repScratch)
        {
            int n = job.NumPackets;
            byte[] iso = job.IsoDescBytes;
            int totalBytes = 0;

            float gain = cable.Mute ? 0f : (cable.VolumeQ8 == 0 ? 1f : (float)Math.Pow(10.0, (cable.VolumeQ8 / 256.0) / 20.0));
            int totalFrames = 0;
            byte[] raw = job.OutPayload;

            for (int p = 0; p < n; p++)
            {
                int o = p * 16;
                int pktOff = Be.I32(iso, o);
                int pktLen = Be.I32(iso, o + 4);
                int frames = (raw != null && pktOff >= 0 && pktOff + pktLen <= raw.Length) ? (pktLen / 6) : 0;
                totalFrames += frames;
                totalBytes += pktLen;
                Be.PutI32(iso, o + 8, pktLen); // actual_length
                Be.PutI32(iso, o + 12, 0);     // status = 0
            }

            if (raw != null && totalFrames > 0)
            {
                if (cable.SpeakerConvertScratch.Length < totalFrames * 2)
                {
                    cable.SpeakerConvertScratch = new float[totalFrames * 2];
                }
                float[] fbuf = cable.SpeakerConvertScratch;
                int fi = 0;
                const float inv24 = 1f / 8388608f;

                for (int p = 0; p < n; p++)
                {
                    int o = p * 16;
                    int pktOff = Be.I32(iso, o);
                    int pktLen = Be.I32(iso, o + 4);
                    if (pktOff < 0 || pktOff + pktLen > raw.Length) continue;
                    int frames = pktLen / 6;
                    int idx = pktOff;
                    for (int i = 0; i < frames; i++)
                    {
                        int l = raw[idx] | (raw[idx + 1] << 8) | ((sbyte)raw[idx + 2] << 16);
                        int r = raw[idx + 3] | (raw[idx + 4] << 8) | ((sbyte)raw[idx + 5] << 16);
                        fbuf[fi++] = l * inv24 * gain;
                        fbuf[fi++] = r * inv24 * gain;
                        idx += 6;
                    }
                }
                if (fi > 0)
                {
                    _bridge.PublishInputAudio(cable.Id, fbuf, fi / 2);
                }
            }

            int repLen = 48 + iso.Length;
            if (repScratch.Length < repLen) repScratch = new byte[repLen * 2];
            Array.Clear(repScratch, 0, 48);
            Be.PutU32(repScratch, 0, 3);
            Be.PutU32(repScratch, 4, job.Seqnum);
            Be.PutI32(repScratch, 20, 0);
            Be.PutI32(repScratch, 24, totalBytes);
            Be.PutI32(repScratch, 32, n);
            Buffer.BlockCopy(iso, 0, repScratch, 48, iso.Length);
            lock (sendLock) { ns.Write(repScratch, 0, repLen); }
        }

        private void ProcessIsoInAndReply(NetworkStream ns, object sendLock, CableSpec cable, IsoJob job, ref float[] micTmp, ref byte[] repScratch)
        {
            int n = job.NumPackets;
            byte[] iso = job.IsoDescBytes;
            int framesNeeded = n * 48; // 48 kHz = 48 stereo frames per 1 ms packet
            int payloadBytes = framesNeeded * 6;
            if (micTmp.Length < framesNeeded * 2) micTmp = new float[framesNeeded * 2];

            _bridge.ReadBusAudio(cable.Id, micTmp, framesNeeded);
            float gain = cable.Mute ? 0f : (cable.VolumeQ8 == 0 ? 1f : (float)Math.Pow(10.0, (cable.VolumeQ8 / 256.0) / 20.0));

            int repLen = 48 + payloadBytes + iso.Length;
            if (repScratch.Length < repLen) repScratch = new byte[repLen * 2];
            Array.Clear(repScratch, 0, 48);
            Be.PutU32(repScratch, 0, 3);
            Be.PutU32(repScratch, 4, job.Seqnum);
            Be.PutI32(repScratch, 20, 0);
            Be.PutI32(repScratch, 24, payloadBytes);
            Be.PutI32(repScratch, 32, n);

            int pOff = 48;
            int fi = 0;
            for (int i = 0; i < framesNeeded; i++)
            {
                float fl = micTmp[fi++] * gain;
                float fr = micTmp[fi++] * gain;
                if (fl > 1f) fl = 1f; else if (fl < -1f) fl = -1f;
                if (fr > 1f) fr = 1f; else if (fr < -1f) fr = -1f;
                int il = (int)(fl * 8388607f);
                int ir = (int)(fr * 8388607f);
                repScratch[pOff++] = (byte)(il & 0xFF);
                repScratch[pOff++] = (byte)((il >> 8) & 0xFF);
                repScratch[pOff++] = (byte)((il >> 16) & 0xFF);
                repScratch[pOff++] = (byte)(ir & 0xFF);
                repScratch[pOff++] = (byte)((ir >> 8) & 0xFF);
                repScratch[pOff++] = (byte)((ir >> 16) & 0xFF);
            }

            for (int p = 0; p < n; p++)
            {
                int o = p * 16;
                Be.PutI32(iso, o, p * 288); // contiguous packed IN buffer
                // keep host's requested length intact (offset o+4)
                Be.PutI32(iso, o + 8, 288);
                Be.PutI32(iso, o + 12, 0);
            }
            Buffer.BlockCopy(iso, 0, repScratch, 48 + payloadBytes, iso.Length);
            lock (sendLock) { ns.Write(repScratch, 0, repLen); }
        }

        private static int HandleControl(
            byte[] setupBuf, int sOff, byte[] outData,
            byte[] devDesc, byte[] cfgDesc, byte[] str0, byte[] str1, byte[] str2, byte[] str3,
            CableSpec cable, ref byte configVal, ref byte altSetting, out byte[] payload)
        {
            payload = null;
            byte bmReqType = setupBuf[sOff];
            byte bRequest = setupBuf[sOff + 1];
            ushort wValue = (ushort)(setupBuf[sOff + 2] | (setupBuf[sOff + 3] << 8));
            ushort wIndex = (ushort)(setupBuf[sOff + 4] | (setupBuf[sOff + 5] << 8));
            ushort wLength = (ushort)(setupBuf[sOff + 6] | (setupBuf[sOff + 7] << 8));

            int reqKind = (bmReqType >> 5) & 0x03; // 0=Std, 1=Class
            if (reqKind == 0) // Standard USB Request
            {
                switch (bRequest)
                {
                    case 0x00: // GET_STATUS
                        payload = new byte[] { 0x00, 0x00 };
                        return 0;
                    case 0x01: // CLEAR_FEATURE
                    case 0x03: // SET_FEATURE
                        return 0;
                    case 0x05: // SET_ADDRESS
                        return 0;
                    case 0x06: // GET_DESCRIPTOR
                    {
                        byte descType = (byte)(wValue >> 8);
                        byte descIdx = (byte)(wValue & 0xFF);
                        if (descType == 0x01) { payload = devDesc; return 0; }
                        if (descType == 0x02) { payload = cfgDesc; return 0; }
                        if (descType == 0x03)
                        {
                            if (descIdx == 0) { payload = str0; return 0; }
                            if (descIdx == 1) { payload = str1; return 0; }
                            if (descIdx == 2) { payload = str2; return 0; }
                            if (descIdx == 3) { payload = str3; return 0; }
                        }
                        return -32; // -EPIPE for BOS (0x0F) / Device Qualifier (0x06)
                    }
                    case 0x08: // GET_CONFIGURATION
                        payload = new byte[] { configVal };
                        return 0;
                    case 0x09: // SET_CONFIGURATION
                        configVal = (byte)(wValue & 0xFF);
                        return 0;
                    case 0x0A: // GET_INTERFACE
                        payload = new byte[] { (wIndex == 1) ? altSetting : (byte)0 };
                        return 0;
                    case 0x0B: // SET_INTERFACE
                        if ((wIndex & 0xFF) == 1) altSetting = (byte)(wValue & 0xFF);
                        return 0;
                }
                return -32;
            }
            else if (reqKind == 1) // UAC 2.0 Audio Class Request
            {
                byte entityId = (byte)(wIndex >> 8);
                byte ctrlSel = (byte)(wValue >> 8);
                bool isGet = (bmReqType & 0x80) != 0;

                if (entityId == 0x09) // Clock Source
                {
                    if (ctrlSel == 0x01) // CS_SAM_FREQ_CONTROL
                    {
                        if (isGet && bRequest == 0x01) // CUR (4 bytes LE)
                        {
                            uint sr = cable.SampleRate;
                            payload = new byte[] { (byte)(sr & 0xFF), (byte)((sr >> 8) & 0xFF), (byte)((sr >> 16) & 0xFF), (byte)(sr >> 24) };
                            return 0;
                        }
                        if (isGet && bRequest == 0x02) // RANGE (Layout 3: wNumSubRanges=1, min=48000, max=48000, res=0)
                        {
                            payload = new byte[]
                            {
                                0x01, 0x00,
                                0x80, 0xBB, 0x00, 0x00, // 48000
                                0x80, 0xBB, 0x00, 0x00, // 48000
                                0x00, 0x00, 0x00, 0x00  // 0
                            };
                            return 0;
                        }
                        if (!isGet && bRequest == 0x01 && outData != null && outData.Length >= 4)
                        {
                            uint reqSr = (uint)(outData[0] | (outData[1] << 8) | (outData[2] << 16) | (outData[3] << 24));
                            if (reqSr == 48000) cable.SampleRate = reqSr;
                            return 0;
                        }
                    }
                    else if (ctrlSel == 0x02 && isGet && bRequest == 0x01) // CS_CLOCK_VALID_CONTROL
                    {
                        payload = new byte[] { 0x01 };
                        return 0;
                    }
                }
                else if (entityId == 0x02 || entityId == 0x05) // Feature Unit
                {
                    if (ctrlSel == 0x01) // FU_MUTE_CONTROL
                    {
                        if (isGet && bRequest == 0x01) { payload = new byte[] { (byte)(cable.Mute ? 1 : 0) }; return 0; }
                        if (!isGet && bRequest == 0x01 && outData != null && outData.Length >= 1) { cable.Mute = (outData[0] != 0); return 0; }
                    }
                    else if (ctrlSel == 0x02) // FU_VOLUME_CONTROL
                    {
                        if (isGet && bRequest == 0x01)
                        {
                            short v = (short)cable.VolumeQ8;
                            payload = new byte[] { (byte)(v & 0xFF), (byte)((v >> 8) & 0xFF) };
                            return 0;
                        }
                        if (isGet && bRequest == 0x02) // RANGE: [-60 dB (-15360), 0 dB (0), 1 dB step (256)]
                        {
                            short vmin = -15360;
                            short vmax = 0;
                            ushort vres = 256;
                            payload = new byte[]
                            {
                                0x01, 0x00,
                                (byte)(vmin & 0xFF), (byte)((vmin >> 8) & 0xFF),
                                (byte)(vmax & 0xFF), (byte)((vmax >> 8) & 0xFF),
                                (byte)(vres & 0xFF), (byte)((vres >> 8) & 0xFF)
                            };
                            return 0;
                        }
                        if (!isGet && bRequest == 0x01 && outData != null && outData.Length >= 2)
                        {
                            short v = (short)(outData[0] | (outData[1] << 8));
                            cable.VolumeQ8 = v;
                            return 0;
                        }
                    }
                }
                return -32;
            }
            return -32;
        }
    }

    internal static class AttachManager
    {
        public const string UsbipExe = @"C:\Program Files\USBip\usbip.exe";

        private static int RunCmd(string exe, string args, out string stdout, int timeoutMs = 15000)
        {
            stdout = "";
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = exe,
                    Arguments = args,
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true
                };
                using (var p = Process.Start(psi))
                {
                    string o = p.StandardOutput.ReadToEnd();
                    string e = p.StandardError.ReadToEnd();
                    p.WaitForExit(timeoutMs);
                    stdout = (o + "\n" + e).Trim();
                    return p.ExitCode;
                }
            }
            catch (Exception ex)
            {
                stdout = ex.Message;
                return -1;
            }
        }

        public static bool IsFilterRunning()
        {
            string o;
            int rc = RunCmd("sc.exe", "query usbip2_filter", out o, 5000);
            return rc == 0 && o.IndexOf("RUNNING", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        public static bool IsAudiosrvRunning()
        {
            string o;
            int rc = RunCmd("sc.exe", "query Audiosrv", out o, 5000);
            return rc == 0 && o.IndexOf("RUNNING", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        public static void WaitForBootReadiness(Func<bool> shouldContinue)
        {
            Stopwatch sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < 12000 && shouldContinue())
            {
                if (IsFilterRunning() && IsAudiosrvRunning()) break;
                Thread.Sleep(400);
            }
        }

        public static bool HasWedgedRootHubDevices()
        {
            string o;
            RunCmd("pnputil.exe", "/enum-devices /connected /problem", out o, 8000);
            if (string.IsNullOrWhiteSpace(o)) return false;
            string low = o.ToUpperInvariant();
            return low.Contains("VID_0000") || low.Contains("VID_FFFF&PID_D00") || low.Contains("ROOT\\USB\\0001");
        }

        public static HashSet<string> ParseOkPidsFromPnputil(string pnputilOutput)
        {
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (string.IsNullOrWhiteSpace(pnputilOutput)) return set;

            string[] blocks = Regex.Split(pnputilOutput, @"\r?\n\s*\r?\n");
            foreach (string blk in blocks)
            {
                Match m = Regex.Match(blk, @"VID_FFFF&PID_(D00[1-6])\b", RegexOptions.IgnoreCase);
                if (!m.Success) continue;
                if (blk.IndexOf("Problem Code:", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                if (Regex.IsMatch(blk, @"Status:\s*(Problem|Disconnected|Stopped)", RegexOptions.IgnoreCase)) continue;
                set.Add(m.Groups[1].Value.ToUpperInvariant());
            }
            return set;
        }

        public static HashSet<string> GetOkPids()
        {
            string o;
            RunCmd("pnputil.exe", "/enum-devices /connected /class MEDIA", out o, 8000);
            return ParseOkPidsFromPnputil(o);
        }

        public static bool HasAnyImportedUsbipPorts()
        {
            if (!File.Exists(UsbipExe)) return false;
            string o;
            RunCmd(UsbipExe, "port", out o, 5000);
            if (string.IsNullOrWhiteSpace(o)) return false;
            return Regex.IsMatch(o, @"(?m)^Port\s+\d+\s*:");
        }

        public static int DisableExclusiveModeOnOpenMixerEndpoints()
        {
            int updated = 0;
            string[] flows = new[]
            {
                @"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render",
                @"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
            };
            const string FriendlyKey = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6";
            const string ExclAllowKey = "{b3f8fa53-0004-438e-9003-51a46e139bfc},3";
            const string ExclPrioKey = "{b3f8fa53-0004-438e-9003-51a46e139bfc},4";

            foreach (string flowPath in flows)
            {
                try
                {
                    using (RegistryKey flowKey = Registry.LocalMachine.OpenSubKey(flowPath, false))
                    {
                        if (flowKey == null) continue;
                        string[] subNames = flowKey.GetSubKeyNames();
                        foreach (string sub in subNames)
                        {
                            try
                            {
                                using (RegistryKey epKey = flowKey.OpenSubKey(sub, false))
                                {
                                    if (epKey == null) continue;
                                    using (RegistryKey propKey = epKey.OpenSubKey("Properties", true))
                                    {
                                        if (propKey == null) continue;
                                        object friendlyObj = propKey.GetValue(FriendlyKey, "");
                                        string friendly = (friendlyObj != null) ? friendlyObj.ToString() : "";
                                        if (friendly.IndexOf("OpenMixer", StringComparison.OrdinalIgnoreCase) < 0) continue;

                                        object v3 = propKey.GetValue(ExclAllowKey, null);
                                        object v4 = propKey.GetValue(ExclPrioKey, null);
                                        bool need3 = (v3 == null) || (!(v3 is int)) || ((int)v3 != 0);
                                        bool need4 = (v4 == null) || (!(v4 is int)) || ((int)v4 != 0);
                                        if (need3 || need4)
                                        {
                                            if (need3) propKey.SetValue(ExclAllowKey, 0, RegistryValueKind.DWord);
                                            if (need4) propKey.SetValue(ExclPrioKey, 0, RegistryValueKind.DWord);
                                            updated++;
                                        }
                                    }
                                }
                            }
                            catch { }
                        }
                    }
                }
                catch { }
            }
            if (updated > 0)
            {
                Logger.Info(string.Format("Disabled Exclusive Mode on {0} OpenMixer audio endpoint(s).", updated));
            }
            return updated;
        }

        public static void HealAllPortsPaced(CableSpec[] cables, Func<bool> shouldContinue, string receiveMode)
        {
            if (!File.Exists(UsbipExe))
            {
                Logger.Info("usbip.exe not found; skipping auto-attach");
                return;
            }
            if (!IsFilterRunning())
            {
                Logger.Info("usbip2_filter is NOT running yet (reboot pending); skipping auto-attach");
                return;
            }

            string o;
            if (HasWedgedRootHubDevices())
            {
                Logger.Info("Detected wedged VID_0000/Code-43 children on ROOT\\USB\\0001 -> resetting USB/IP host controller...");
                RunCmd(UsbipExe, "detach -a", out o, 8000);
                Thread.Sleep(400);
                RunCmd("pnputil.exe", "/restart-device \"ROOT\\USB\\0001\"", out o, 15000);
                Logger.Info("pnputil /restart-device ROOT\\USB\\0001: " + o.Replace("\r", " ").Replace("\n", " "));
                Thread.Sleep(2500);
            }

            var currentOk = GetOkPids();
            bool anyImported = HasAnyImportedUsbipPorts();
            if (currentOk.Count == cables.Length && anyImported && !HasWedgedRootHubDevices())
            {
                DisableExclusiveModeOnOpenMixerEndpoints();
                Logger.Info("All 6/6 OpenMixer unidirectional ports already healthy.");
                return;
            }

            if (anyImported)
            {
                RunCmd(UsbipExe, "detach -a", out o, 8000);
                Thread.Sleep(1200);
            }

            var leftoverPids = GetOkPids();
            if (leftoverPids.Count > 0)
            {
                Logger.Info("Detected " + leftoverPids.Count + " zombie OpenMixer PDO(s) still present after detach -> restarting ROOT\\USB\\0001...");
                RunCmd("pnputil.exe", "/restart-device \"ROOT\\USB\\0001\"", out o, 15000);
                Logger.Info("pnputil /restart-device ROOT\\USB\\0001: " + o.Replace("\r", " ").Replace("\n", " "));
                Thread.Sleep(2500);
            }

            foreach (var c in cables)
            {
                if (!shouldContinue()) return;
                string pidTag = string.Format("D00{0}", c.Id);
                bool ok = false;
                for (int attempt = 1; attempt <= 3 && !ok && shouldContinue(); attempt++)
                {
                    string modeFlag = (receiveMode == "low-latency") ? " --receive-mode low-latency" : " --receive-mode zero-copy";
                    RunCmd(UsbipExe, string.Format("--tcp-port 3240 attach -r 127.0.0.1 -b {0}{1}", c.BusId, modeFlag), out o, 10000);
                    Stopwatch waitSw = Stopwatch.StartNew();
                    while (waitSw.ElapsedMilliseconds < 9000 && shouldContinue())
                    {
                        var okNow = GetOkPids();
                        if (okNow.Contains(pidTag))
                        {
                            Thread.Sleep(350);
                            ok = true;
                            break;
                        }
                        Thread.Sleep(180);
                    }
                    if (!ok)
                    {
                        Logger.Info(string.Format("Attempt {0} failed for {1} ({2}), detaching stale port...", attempt, c.BusId, pidTag));
                        string portOut;
                        RunCmd(UsbipExe, "port", out portOut, 5000);
                        string pnum = FindPortForBus(portOut, c.BusId);
                        if (pnum != null) RunCmd(UsbipExe, "detach -p " + pnum, out o, 5000);
                        Thread.Sleep(800);
                    }
                }
                Logger.Info(string.Format("Paced attach {0} ({1}): OK={2}", c.BusId, c.Name, ok));
                Thread.Sleep(250);
            }
            Thread.Sleep(400);
            DisableExclusiveModeOnOpenMixerEndpoints();
        }

        private static string FindPortForBus(string usbipPortOutput, string busId)
        {
            string curPort = null;
            foreach (var line in usbipPortOutput.Split(new[] { '\r', '\n' }))
            {
                string t = line.Trim();
                if (t.StartsWith("Port ", StringComparison.OrdinalIgnoreCase))
                {
                    int colon = t.IndexOf(':');
                    if (colon > 5) curPort = t.Substring(5, colon - 5).Trim();
                }
                else if (t.Contains("127.0.0.1:3240/" + busId) && curPort != null)
                {
                    return curPort;
                }
            }
            return null;
        }
    }

    internal sealed class OpenMixerEngineRuntime
    {
        public readonly CableSpec[] Cables = new[]
        {
            new CableSpec { Id = 1, Pid = 0xD001, BusId = "1-1", Name = "OpenMixer Input",       Serial = "OMIX-SPK1", IsSpeaker = true  },
            new CableSpec { Id = 2, Pid = 0xD002, BusId = "1-2", Name = "OpenMixer Aux Input",   Serial = "OMIX-SPK2", IsSpeaker = true  },
            new CableSpec { Id = 3, Pid = 0xD003, BusId = "1-3", Name = "OpenMixer VAIO3 Input", Serial = "OMIX-SPK3", IsSpeaker = true  },
            new CableSpec { Id = 4, Pid = 0xD004, BusId = "1-4", Name = "OpenMixer B1",          Serial = "OMIX-MIC1", IsSpeaker = false },
            new CableSpec { Id = 5, Pid = 0xD005, BusId = "1-5", Name = "OpenMixer B2",          Serial = "OMIX-MIC2", IsSpeaker = false },
            new CableSpec { Id = 6, Pid = 0xD006, BusId = "1-6", Name = "OpenMixer B3",          Serial = "OMIX-MIC3", IsSpeaker = false },
        };

        private SharedMemoryAudioBridge _bridge;
        private UsbipServer _usbip;
        private Thread _attachWatchdog;
        private volatile bool _running;
        public string ReceiveMode = "zero-copy";

        public void Start(bool consoleMode, bool autoAttach)
        {
            _running = true;
            Logger.Init(consoleMode);
            NativeMethods.TimeBeginPeriod(1);
            try { Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.High; } catch { }

            _bridge = new SharedMemoryAudioBridge(Cables);
            _bridge.Start();

            _usbip = new UsbipServer(Cables, _bridge);
            _usbip.Start();

            if (autoAttach)
            {
                _attachWatchdog = new Thread(() =>
                {
                    AttachManager.WaitForBootReadiness(() => _running);
                    if (!_running) return;
                    AttachManager.HealAllPortsPaced(Cables, () => _running, ReceiveMode);
                    while (_running)
                    {
                        bool needFastHeal = false;
                        try
                        {
                            if (AttachManager.IsFilterRunning())
                            {
                                var okPre = AttachManager.GetOkPids();
                                needFastHeal = (okPre.Count < Cables.Length || AttachManager.HasWedgedRootHubDevices());
                            }
                        }
                        catch { }
                        int sleepMs = needFastHeal ? 5000 : 60000;
                        for (int s = 0; s < sleepMs / 500 && _running; s++) Thread.Sleep(500);
                        if (!_running) break;
                        try
                        {
                            if (AttachManager.IsFilterRunning())
                            {
                                var ok = AttachManager.GetOkPids();
                                if (ok.Count < Cables.Length || AttachManager.HasWedgedRootHubDevices())
                                {
                                    Logger.Info(string.Format("Watchdog detected {0}/6 OK ports -> healing...", ok.Count));
                                    AttachManager.HealAllPortsPaced(Cables, () => _running, ReceiveMode);
                                }
                            }
                        }
                        catch (Exception ex) { Logger.Info("Watchdog error: " + ex.Message); }
                    }
                }) { IsBackground = true, Name = "OMX-AttachWatchdog" };
                _attachWatchdog.Start();
            }
        }

        public void Stop()
        {
            _running = false;
            try
            {
                if (File.Exists(AttachManager.UsbipExe))
                {
                    var psi = new ProcessStartInfo(AttachManager.UsbipExe, "detach -a")
                    {
                        CreateNoWindow = true,
                        UseShellExecute = false
                    };
                    using (var p = Process.Start(psi)) { p.WaitForExit(4000); }
                }
            }
            catch { }
            try { if (_usbip != null) _usbip.Stop(); } catch { }
            try { if (_bridge != null) _bridge.Stop(); } catch { }
            try { NativeMethods.TimeEndPeriod(1); } catch { }
            Logger.Info("OpenMixerAudio stopped cleanly.");
        }
    }

    internal sealed class OpenMixerWinService : ServiceBase
    {
        private readonly OpenMixerEngineRuntime _rt = new OpenMixerEngineRuntime();
        public OpenMixerWinService() { ServiceName = "OpenMixerAudio"; CanStop = true; CanShutdown = true; }
        protected override void OnStart(string[] args) { _rt.Start(false, true); }
        protected override void OnStop() { _rt.Stop(); }
        protected override void OnShutdown() { _rt.Stop(); }
    }

    internal static class Program
    {
        private static int Exec(string exe, string args)
        {
            var psi = new ProcessStartInfo(exe, args)
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                CreateNoWindow = true
            };
            using (var p = Process.Start(psi))
            {
                string so = p.StandardOutput.ReadToEnd();
                string se = p.StandardError.ReadToEnd();
                p.WaitForExit(30000);
                if (!string.IsNullOrWhiteSpace(so)) Console.WriteLine(so.Trim());
                if (!string.IsNullOrWhiteSpace(se)) Console.Error.WriteLine(se.Trim());
                return p.ExitCode;
            }
        }

        private static int RunSelfTest()
        {
            byte[] devSpk = Uac2Descriptors.BuildDeviceDescriptor(0xD001);
            byte[] cfgSpk = Uac2Descriptors.BuildConfigDescriptor(true);
            byte[] cfgMic = Uac2Descriptors.BuildConfigDescriptor(false);
            if (devSpk.Length != 18) { Console.Error.WriteLine("FAIL dev len"); return 2; }
            if (cfgSpk.Length != 145 || cfgSpk[2] != 0x91 || cfgSpk[4] != 2) { Console.Error.WriteLine("FAIL spk cfg len=" + cfgSpk.Length); return 3; }
            if (cfgMic.Length != 145 || cfgMic[2] != 0x91 || cfgMic[4] != 2) { Console.Error.WriteLine("FAIL mic cfg len=" + cfgMic.Length); return 4; }
            if (cfgSpk[31] != 0x01 || cfgSpk[32] != 0x40 || cfgSpk[33] != 0x00) { Console.Error.WriteLine("FAIL spk AC header"); return 5; }
            if (cfgMic[31] != 0x04 || cfgMic[32] != 0x40 || cfgMic[33] != 0x00) { Console.Error.WriteLine("FAIL mic AC header"); return 6; }

            var rb = new AudioRingBuffer(1024);
            float[] src = new float[96];
            for (int i = 0; i < 48; i++) { src[i * 2] = 0.25f; src[i * 2 + 1] = -0.25f; }
            rb.Write(src, 0, 48);
            float[] dst = new float[96];
            int got = rb.Read(dst, 48);
            if (got != 48 || Math.Abs(dst[0] - 0.25f) > 1e-5f || Math.Abs(dst[1] + 0.25f) > 1e-5f)
            {
                Console.Error.WriteLine("FAIL ring buffer");
                return 7;
            }

            string samplePnputil =
                "Instance ID:                USB\\VID_FFFF&PID_D001&MI_00\\3&d8de695&0&0000\r\n" +
                "Device Description:         OpenMixer Input\r\n" +
                "Status:                     Started\r\n\r\n" +
                "Instance ID:                USB\\VID_FFFF&PID_D002&MI_00\\3&287cd4f7&0&0000\r\n" +
                "Device Description:         OpenMixer Aux Input\r\n" +
                "Status:                     Problem\r\n" +
                "Problem Code:               43 (0x2B)\r\n\r\n" +
                "Instance ID:                USB\\VID_FFFF&PID_D004&MI_00\\3&2f0323d3&0&0000\r\n" +
                "Device Description:         OpenMixer B1\r\n" +
                "Status:                     Started\r\n";
            var parsed = AttachManager.ParseOkPidsFromPnputil(samplePnputil);
            if (!parsed.Contains("D001") || parsed.Contains("D002") || !parsed.Contains("D004") || parsed.Count != 2)
            {
                Console.Error.WriteLine("FAIL pnputil parser");
                return 8;
            }

            var testBridge = new SharedMemoryAudioBridge(null, "Local\\OpenMixerAudioShm_SelfTest_v1");
            testBridge.Start();
            try
            {
                float[] shmSrc = new float[96];
                for (int i = 0; i < 48; i++) { shmSrc[i * 2] = 0.5f; shmSrc[i * 2 + 1] = -0.5f; }
                testBridge.PublishInputAudio(4, shmSrc, 48);
                float[] shmDst = new float[96];
                int shmGot = testBridge.ReadBusAudio(4, shmDst, 48);
                if (shmGot != 48 || Math.Abs(shmDst[0] - 0.5f) > 1e-5f || Math.Abs(shmDst[1] + 0.5f) > 1e-5f)
                {
                    Console.Error.WriteLine("FAIL shm bridge roundtrip");
                    return 9;
                }
            }
            finally
            {
                testBridge.Stop();
            }

            Console.WriteLine("SELF_TEST_OK: 6 unidirectional UAC2 descriptors (145B Speaker-only / 145B Mic-only), SharedMemoryAudioBridge, AudioRingBuffer & pnputil parser verified.");
            return 0;
        }

        private static int InstallService()
        {
            string exePath = Process.GetCurrentProcess().MainModule.FileName;
            Exec("sc.exe", "stop VirtualCables");
            Exec("sc.exe", "config VirtualCables start= disabled");
            Exec("sc.exe", "delete VirtualCables");
            Exec("schtasks.exe", "/Delete /TN \"OpenMixerPortSync\" /F");

            Exec("sc.exe", "stop OpenMixerAudio");
            Thread.Sleep(800);
            Exec("sc.exe", "delete OpenMixerAudio");
            Thread.Sleep(600);

            int rc = Exec("sc.exe", string.Format("create OpenMixerAudio binPath= \"\\\"{0}\\\" --service\" start= auto DisplayName= \"OpenMixer Virtual Audio Ports\"", exePath));
            if (rc != 0) return rc;
            Exec("sc.exe", "config OpenMixerAudio depend= Tcpip");
            Exec("sc.exe", "description OpenMixerAudio \"OpenMixer Potato dedicated single-direction USB Audio 2.0 virtual ports (Playback-only Inputs & Mic-only B1-B3).\"");
            Exec("sc.exe", "failure OpenMixerAudio reset= 60 actions= restart/3000/restart/5000/restart/10000");
            Console.WriteLine("OpenMixerAudio service installed cleanly.");
            return 0;
        }

        private static int UninstallService()
        {
            if (File.Exists(AttachManager.UsbipExe)) Exec(AttachManager.UsbipExe, "detach -a");
            Exec("sc.exe", "stop OpenMixerAudio");
            Thread.Sleep(600);
            Exec("sc.exe", "delete OpenMixerAudio");
            return 0;
        }

        public static int Main(string[] args)
        {
            var argSet = new HashSet<string>(args, StringComparer.OrdinalIgnoreCase);
            if (argSet.Contains("--self-test")) return RunSelfTest();
            if (argSet.Contains("--install-service")) return InstallService();
            if (argSet.Contains("--uninstall-service")) return UninstallService();

            if (argSet.Contains("--service"))
            {
                ServiceBase.Run(new OpenMixerWinService());
                return 0;
            }

            // Console mode (default for direct invocation / live UAC-free testing)
            var rt = new OpenMixerEngineRuntime();
            if (argSet.Contains("--low-latency")) rt.ReceiveMode = "low-latency";
            bool autoAttach = argSet.Contains("--auto-attach");
            rt.Start(true, autoAttach);
            Console.WriteLine("OpenMixerAudioService running in console mode (Press Ctrl+C or Enter to stop)...");
            var quit = new ManualResetEvent(false);
            Console.CancelKeyPress += (s, e) => { e.Cancel = true; quit.Set(); };
            if (Console.IsInputRedirected)
            {
                while (!quit.WaitOne(500)) { }
            }
            else
            {
                Console.ReadLine();
            }
            rt.Stop();
            return 0;
        }
    }
}
