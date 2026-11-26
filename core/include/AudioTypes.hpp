#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cmath>
#include <algorithm>

namespace OpenMixer {

// Voicemeeter Potato layout constants
constexpr size_t NUM_PHYSICAL_INPUTS = 5;  // Hardware inputs 1 - 5
constexpr size_t NUM_VIRTUAL_INPUTS  = 3;  // VAIO, AUX, VAIO3
constexpr size_t TOTAL_STRIPS        = NUM_PHYSICAL_INPUTS + NUM_VIRTUAL_INPUTS; // 8 Strips

constexpr size_t NUM_PHYSICAL_BUSES  = 5;  // A1 - A5 (Hardware outputs)
constexpr size_t NUM_VIRTUAL_BUSES   = 3;  // B1 - B3 (Virtual / Loopback outputs)
constexpr size_t TOTAL_BUSES         = NUM_PHYSICAL_BUSES + NUM_VIRTUAL_BUSES;   // 8 Buses

constexpr size_t NUM_CHANNELS        = 2;  // Stereo (Left, Right)
constexpr float  MIN_DBFS            = -90.0f; // Silence floor
constexpr float  MAX_GAIN_DB         = +12.0f; // Max fader boost

// Convert Decibels to Linear Amplitude: A = 10^(dB / 20)
inline float DbToLinear(float db) noexcept {
    if (db <= MIN_DBFS) return 0.0f;
    return std::pow(10.0f, db * 0.05f);
}

// Convert Linear Amplitude to Decibels: dB = 20 * log10(A)
inline float LinearToDb(float linear) noexcept {
    if (linear <= 1e-5f) return MIN_DBFS;
    return 20.0f * std::log10(linear);
}

// Telemetry structure: Real-time audio thread writes, GUI reads (Zero Locks)
struct MeterTelemetry {
    std::atomic<float> peakL{0.0f}; // Linear peak [0.0 - 1.0+]
    std::atomic<float> peakR{0.0f};
    std::atomic<float> rmsL{0.0f};  // Linear RMS
    std::atomic<float> rmsR{0.0f};
    std::atomic<bool>  clippedL{false};
    std::atomic<bool>  clippedR{false};

    void reset() noexcept {
        peakL.store(0.0f, std::memory_order_relaxed);
        peakR.store(0.0f, std::memory_order_relaxed);
        rmsL.store(0.0f, std::memory_order_relaxed);
        rmsR.store(0.0f, std::memory_order_relaxed);
        clippedL.store(false, std::memory_order_relaxed);
        clippedR.store(false, std::memory_order_relaxed);
    }
};

// Filter parameters for EQ bands
struct BiquadConfig {
    enum class Type : int {
        Disabled = 0,
        LowPass,
        HighPass,
        Peaking,
        LowShelf,
        HighShelf
    };

    std::atomic<Type>  type{Type::Disabled};
    std::atomic<float> frequency{1000.0f}; // Hz (20 - 20000)
    std::atomic<float> q{0.707f};         // Q-factor (0.1 - 10.0)
    std::atomic<float> gainDb{0.0f};       // +/- 18 dB
};

// Strip Parameters (Controlled by UI, MIDI, or OSC; read by real-time audio thread)
struct StripConfig {
    std::atomic<float> gainLinear{1.0f}; // 1.0 = 0dB
    std::atomic<float> pan{0.0f};        // -1.0 (L) to +1.0 (R)
    std::atomic<bool>  mute{false};
    std::atomic<bool>  solo{false};

    // Matrix routing: is this strip routed to bus 0..7 (A1..A5, B1..B3)?
    std::atomic<bool>  busRouting[TOTAL_BUSES];

    // Gate & Compressor toggles and thresholds
    std::atomic<bool>  gateEnabled{false};
    std::atomic<float> gateThresholdDb{-50.0f}; // dB

    std::atomic<bool>  compEnabled{false};
    std::atomic<float> compThresholdDb{-16.0f}; // dB
    std::atomic<float> compRatio{3.0f};

    // 3-band parametric strip EQ (Low Shelf, Mid Peaking, High Shelf)
    BiquadConfig eqBands[3];

    StripConfig() {
        gainLinear.store(1.0f, std::memory_order_relaxed);
        pan.store(0.0f, std::memory_order_relaxed);
        mute.store(false, std::memory_order_relaxed);
        solo.store(false, std::memory_order_relaxed);

        for (size_t b = 0; b < TOTAL_BUSES; ++b) {
            busRouting[b].store(false, std::memory_order_relaxed);
        }

        // Configure default EQ bands
        eqBands[0].type.store(BiquadConfig::Type::LowShelf, std::memory_order_relaxed);
        eqBands[0].frequency.store(100.0f, std::memory_order_relaxed);
        eqBands[0].q.store(0.707f, std::memory_order_relaxed);
        eqBands[0].gainDb.store(0.0f, std::memory_order_relaxed);

        eqBands[1].type.store(BiquadConfig::Type::Peaking, std::memory_order_relaxed);
        eqBands[1].frequency.store(1000.0f, std::memory_order_relaxed);
        eqBands[1].q.store(1.0f, std::memory_order_relaxed);
        eqBands[1].gainDb.store(0.0f, std::memory_order_relaxed);

        eqBands[2].type.store(BiquadConfig::Type::HighShelf, std::memory_order_relaxed);
        eqBands[2].frequency.store(8000.0f, std::memory_order_relaxed);
        eqBands[2].q.store(0.707f, std::memory_order_relaxed);
        eqBands[2].gainDb.store(0.0f, std::memory_order_relaxed);
    }
};

// Master Bus Parameters (A1..A5, B1..B3)
struct BusConfig {
    std::atomic<float> gainLinear{1.0f};
    std::atomic<bool>  mute{false};
    std::atomic<bool>  limiterEnabled{true};
    std::atomic<float> limiterCeilingDb{-0.1f}; // Default -0.1 dBFS to avoid inter-sample clip

    BusConfig() {
        gainLinear.store(1.0f, std::memory_order_relaxed);
        mute.store(false, std::memory_order_relaxed);
        limiterEnabled.store(true, std::memory_order_relaxed);
        limiterCeilingDb.store(-0.1f, std::memory_order_relaxed);
    }
};

} // namespace OpenMixer
