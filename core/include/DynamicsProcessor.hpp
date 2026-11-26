#pragma once

#include "AudioTypes.hpp"
#include <cmath>
#include <algorithm>

namespace OpenMixer {

/**
 * @brief Professional Noise Gate with Attack, Hold, and Release Envelope Follower
 */
class NoiseGate {
public:
    void init(float sampleRate) noexcept {
        m_sampleRate = sampleRate;
        setTiming(1.0f, 40.0f, 100.0f); // 1ms attack, 40ms hold, 100ms release
        m_envelope = 0.0f;
        m_holdCounter = 0;
        m_currentGain = 1.0f;
    }

    void setTiming(float attackMs, float holdMs, float releaseMs) noexcept {
        m_attackCoeff = std::exp(-1.0f / (m_sampleRate * (attackMs * 0.001f)));
        m_releaseCoeff = std::exp(-1.0f / (m_sampleRate * (releaseMs * 0.001f)));
        m_holdSamples = static_cast<size_t>(m_sampleRate * (holdMs * 0.001f));
    }

    inline void processStereo(float& left, float& right, float thresholdDb, bool enabled) noexcept {
        if (!enabled) {
            m_currentGain = 1.0f;
            return;
        }

        // Detect peak absolute amplitude
        float inputLevel = std::max(std::abs(left), std::abs(right));
        float levelDb = LinearToDb(inputLevel);

        float targetGain = 1.0f;
        if (levelDb < thresholdDb) {
            if (m_holdCounter > 0) {
                --m_holdCounter;
                targetGain = 1.0f; // Hold open
            } else {
                targetGain = 0.0f; // Gate closed (attenuated)
            }
        } else {
            m_holdCounter = m_holdSamples; // Reset hold counter
            targetGain = 1.0f;             // Gate open
        }

        // Smooth gain transition
        if (targetGain > m_currentGain) {
            m_currentGain = targetGain + m_attackCoeff * (m_currentGain - targetGain);
        } else {
            m_currentGain = targetGain + m_releaseCoeff * (m_currentGain - targetGain);
        }

        left *= m_currentGain;
        right *= m_currentGain;
    }

    float getCurrentGainReductionDb() const noexcept {
        return LinearToDb(m_currentGain);
    }

private:
    float  m_sampleRate{48000.0f};
    float  m_attackCoeff{0.0f};
    float  m_releaseCoeff{0.0f};
    size_t m_holdSamples{0};
    size_t m_holdCounter{0};
    float  m_envelope{0.0f};
    float  m_currentGain{1.0f};
};

/**
 * @brief Dynamic Vocal Compressor with Soft Knee
 */
class Compressor {
public:
    void init(float sampleRate) noexcept {
        m_sampleRate = sampleRate;
        setTiming(10.0f, 120.0f); // 10ms attack, 120ms release
        m_envelopeDb = -90.0f;
    }

    void setTiming(float attackMs, float releaseMs) noexcept {
        m_attackCoeff = std::exp(-1.0f / (m_sampleRate * (attackMs * 0.001f)));
        m_releaseCoeff = std::exp(-1.0f / (m_sampleRate * (releaseMs * 0.001f)));
    }

    inline void processStereo(float& left, float& right, float thresholdDb, float ratio, bool enabled) noexcept {
        if (!enabled || ratio <= 1.0f) return;

        float peakLinear = std::max(std::abs(left), std::abs(right));
        float peakDb = LinearToDb(peakLinear);

        // Smooth envelope follower in decibels
        if (peakDb > m_envelopeDb) {
            m_envelopeDb = peakDb + m_attackCoeff * (m_envelopeDb - peakDb);
        } else {
            m_envelopeDb = peakDb + m_releaseCoeff * (m_envelopeDb - peakDb);
        }

        // Soft-knee compression calculation (knee width = 5 dB)
        constexpr float kneeWidth = 5.0f;
        float gainReductionDb = 0.0f;

        float overDb = m_envelopeDb - thresholdDb;
        if (overDb > (kneeWidth * 0.5f)) {
            // Above knee: full compression
            gainReductionDb = -overDb * (1.0f - 1.0f / ratio);
        } else if (overDb > -(kneeWidth * 0.5f)) {
            // Inside soft knee: quadratic interpolation
            float x = overDb + kneeWidth * 0.5f;
            gainReductionDb = -(1.0f - 1.0f / ratio) * (x * x) / (2.0f * kneeWidth);
        }

        float linearGain = DbToLinear(gainReductionDb);
        left *= linearGain;
        right *= linearGain;
    }

private:
    float m_sampleRate{48000.0f};
    float m_attackCoeff{0.0f};
    float m_releaseCoeff{0.0f};
    float m_envelopeDb{-90.0f};
};

/**
 * @brief Master Bus Brickwall Peak Limiter
 * 
 * Prevents DAC digital clipping on master summed outputs (A1-A5, B1-B3).
 */
class PeakLimiter {
public:
    void init(float sampleRate) noexcept {
        m_sampleRate = sampleRate;
        m_releaseCoeff = std::exp(-1.0f / (m_sampleRate * 0.050f)); // 50ms smooth release
        m_currentGain = 1.0f;
    }

    inline void processStereo(float& left, float& right, float ceilingDb, bool enabled) noexcept {
        if (!enabled) return;

        float ceilingLinear = DbToLinear(ceilingDb);
        float peak = std::max(std::abs(left), std::abs(right));

        float targetGain = 1.0f;
        if (peak > ceilingLinear && peak > 1e-6f) {
            targetGain = ceilingLinear / peak;
        }

        // Instant attack, smooth release
        if (targetGain < m_currentGain) {
            m_currentGain = targetGain; // Instant attack to prevent clipping sample
        } else {
            m_currentGain = targetGain + m_releaseCoeff * (m_currentGain - targetGain);
        }

        left *= m_currentGain;
        right *= m_currentGain;

        // Hard safety clamp to prevent floating-point anomalies
        left = std::clamp(left, -ceilingLinear, ceilingLinear);
        right = std::clamp(right, -ceilingLinear, ceilingLinear);
    }

private:
    float m_sampleRate{48000.0f};
    float m_releaseCoeff{0.0f};
    float m_currentGain{1.0f};
};

} // namespace OpenMixer
