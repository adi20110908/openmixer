#pragma once

#include "AudioTypes.hpp"
#include "DspFilters.hpp"
#include "DynamicsProcessor.hpp"
#include "MeterBallistics.hpp"
#include <vector>
#include <memory>

namespace OpenMixer {

/**
 * @brief Full 8x8 Digital Audio Matrix Mixer Engine (Voicemeeter Potato Architecture)
 * 
 * Features:
 * - 8 Input Strips (5 Physical + 3 Virtual)
 * - 8 Output Buses (5 Physical A1-A5 + 3 Virtual B1-B3)
 * - Matrix bus routing (Any strip -> Any combination of buses)
 * - Pre-allocated, zero-allocation real-time process loop
 * - Per-strip Noise Gate, 3-Band Parametric EQ, Vocal Compressor, Constant-Power Panning
 * - Per-bus Master Gain, Brickwall Limiter, and Ballistic Metering
 * - Real-time safe: Zero locks, zero dynamic memory allocations in processBlock()
 */
class MatrixMixer {
public:
    MatrixMixer(size_t maxBlockSize = 1024, float sampleRate = 48000.0f);
    ~MatrixMixer() = default;

    // Non-copyable, non-movable
    MatrixMixer(const MatrixMixer&) = delete;
    MatrixMixer& operator=(const MatrixMixer&) = delete;

    void setSampleRate(float sampleRate);
    void reset();

    // Accessors for UI/Control configuration and telemetry
    StripConfig& getStripConfig(size_t stripIndex) noexcept {
        return m_stripConfigs[stripIndex < TOTAL_STRIPS ? stripIndex : 0];
    }

    const StripTelemetry& getStripTelemetry(size_t stripIndex) const noexcept {
        return m_stripTelemetries[stripIndex < TOTAL_STRIPS ? stripIndex : 0];
    }

    BusConfig& getBusConfig(size_t busIndex) noexcept {
        return m_busConfigs[busIndex < TOTAL_BUSES ? busIndex : 0];
    }

    const MeterTelemetry& getBusTelemetry(size_t busIndex) const noexcept {
        return m_busTelemetries[busIndex < TOTAL_BUSES ? busIndex : 0];
    }

    /**
     * @brief Process a single audio block across all 8 strips and 8 buses.
     * 
     * STRICT REAL-TIME GUARANTEE:
     * - No malloc / new / free
     * - No locks / mutexes
     * - No I/O or system calls
     * 
     * @param inputsL  Pointers to 8 left input buffers (can be null if strip disconnected)
     * @param inputsR  Pointers to 8 right input buffers (can be null if strip disconnected)
     * @param outputsL Pointers to 8 left output buffers
     * @param outputsR Pointers to 8 right output buffers
     * @param numSamples Number of frames in this block (<= maxBlockSize)
     */
    void processBlock(const float* const* inputsL,
                      const float* const* inputsR,
                      float** outputsL,
                      float** outputsR,
                      size_t numSamples) noexcept;

private:
    float  m_sampleRate;
    size_t m_maxBlockSize;

    // Per-strip DSP components
    NoiseGate            m_gates[TOTAL_STRIPS];
    StereoEqualizer3Band m_stripEqs[TOTAL_STRIPS];
    Compressor           m_compressors[TOTAL_STRIPS];
    MeterBallistics      m_stripBallistics[TOTAL_STRIPS];

    // Per-bus DSP components
    PeakLimiter          m_busLimiters[TOTAL_BUSES];
    MeterBallistics      m_busBallistics[TOTAL_BUSES];

    // Thread-safe configuration state
    StripConfig    m_stripConfigs[TOTAL_STRIPS];
    StripTelemetry m_stripTelemetries[TOTAL_STRIPS];
    BusConfig      m_busConfigs[TOTAL_BUSES];
    MeterTelemetry m_busTelemetries[TOTAL_BUSES];

    // Pre-allocated internal scratch buffers for summing
    std::vector<float> m_busAccumL[TOTAL_BUSES];
    std::vector<float> m_busAccumR[TOTAL_BUSES];
    std::vector<float> m_stripScratchL;
    std::vector<float> m_stripScratchR;
};

} // namespace OpenMixer
