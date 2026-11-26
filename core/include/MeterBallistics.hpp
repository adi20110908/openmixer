#pragma once

#include "AudioTypes.hpp"
#include <cmath>
#include <algorithm>

namespace OpenMixer {

/**
 * @brief Studio-grade Ballistics for Audio Metering (Peak, RMS, and Clip Hold)
 */
class MeterBallistics {
public:
    void init(float sampleRate) noexcept {
        m_sampleRate = sampleRate;
        // Standard PPM decay: ~20dB decay per 1.5 seconds (~300ms time constant)
        m_decayCoeff = std::exp(-1.0f / (sampleRate * 0.300f));
        m_clipHoldSamples = static_cast<size_t>(sampleRate * 1.5f); // Hold clip LED for 1.5s
        reset();
    }

    void reset() noexcept {
        m_currentPeakL = 0.0f;
        m_currentPeakR = 0.0f;
        m_currentRmsL = 0.0f;
        m_currentRmsR = 0.0f;
        m_clipCounterL = 0;
        m_clipCounterR = 0;
    }

    /**
     * @brief Process an audio buffer and update atomic telemetry for GUI rendering
     */
    void processBlock(const float* channelL, const float* channelR, size_t numSamples, MeterTelemetry& outTelemetry) noexcept {
        if (!channelL || !channelR || numSamples == 0) return;

        float blockMaxL = 0.0f;
        float blockMaxR = 0.0f;
        float sumSquaresL = 0.0f;
        float sumSquaresR = 0.0f;

        for (size_t i = 0; i < numSamples; ++i) {
            float absL = std::abs(channelL[i]);
            float absR = std::abs(channelR[i]);

            blockMaxL = std::max(blockMaxL, absL);
            blockMaxR = std::max(blockMaxR, absR);

            sumSquaresL += absL * absL;
            sumSquaresR += absR * absR;
        }

        // Clip detection (>= 0 dBFS / 1.0 linear)
        if (blockMaxL >= 0.999f) {
            m_clipCounterL = m_clipHoldSamples;
        } else if (m_clipCounterL > numSamples) {
            m_clipCounterL -= numSamples;
        } else {
            m_clipCounterL = 0;
        }

        if (blockMaxR >= 0.999f) {
            m_clipCounterR = m_clipHoldSamples;
        } else if (m_clipCounterR > numSamples) {
            m_clipCounterR -= numSamples;
        } else {
            m_clipCounterR = 0;
        }

        // Instant attack, exponential decay for Peak
        if (blockMaxL >= m_currentPeakL) {
            m_currentPeakL = blockMaxL;
        } else {
            // Apply decay over the block duration
            float blockDecay = std::pow(m_decayCoeff, static_cast<float>(numSamples));
            m_currentPeakL *= blockDecay;
        }

        if (blockMaxR >= m_currentPeakR) {
            m_currentPeakR = blockMaxR;
        } else {
            float blockDecay = std::pow(m_decayCoeff, static_cast<float>(numSamples));
            m_currentPeakR *= blockDecay;
        }

        // RMS calculation over this block
        float blockRmsL = std::sqrt(sumSquaresL / static_cast<float>(numSamples));
        float blockRmsR = std::sqrt(sumSquaresR / static_cast<float>(numSamples));

        // Smooth RMS
        m_currentRmsL = blockRmsL + 0.85f * (m_currentRmsL - blockRmsL);
        m_currentRmsR = blockRmsR + 0.85f * (m_currentRmsR - blockRmsR);

        // Publish to atomic telemetry (Wait-free, zero locks)
        outTelemetry.peakL.store(m_currentPeakL, std::memory_order_relaxed);
        outTelemetry.peakR.store(m_currentPeakR, std::memory_order_relaxed);
        outTelemetry.rmsL.store(m_currentRmsL, std::memory_order_relaxed);
        outTelemetry.rmsR.store(m_currentRmsR, std::memory_order_relaxed);
        outTelemetry.clippedL.store(m_clipCounterL > 0, std::memory_order_relaxed);
        outTelemetry.clippedR.store(m_clipCounterR > 0, std::memory_order_relaxed);
    }

private:
    float  m_sampleRate{48000.0f};
    float  m_decayCoeff{0.0f};
    size_t m_clipHoldSamples{0};
    size_t m_clipCounterL{0};
    size_t m_clipCounterR{0};
    float  m_currentPeakL{0.0f};
    float  m_currentPeakR{0.0f};
    float  m_currentRmsL{0.0f};
    float  m_currentRmsR{0.0f};
};

} // namespace OpenMixer
