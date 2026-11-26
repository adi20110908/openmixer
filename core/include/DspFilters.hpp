#pragma once

#include "AudioTypes.hpp"
#include <cmath>

namespace OpenMixer {

/**
 * @brief Direct Form II Transposed Biquad Filter
 * 
 * Supports LowPass, HighPass, Peaking, LowShelf, HighShelf.
 * Numerically stable, denormal-safe, and zero allocations.
 */
class Biquad {
public:
    Biquad() noexcept {
        reset();
    }

    void reset() noexcept {
        m_z1 = 0.0f;
        m_z2 = 0.0f;
    }

    /**
     * @brief Recalculate coefficients based on Robert Bristow-Johnson cookbook
     */
    void update(BiquadConfig::Type type, float sampleRate, float frequency, float q, float gainDb) noexcept {
        if (type == BiquadConfig::Type::Disabled || frequency <= 10.0f || sampleRate <= 1000.0f) {
            setPassThrough();
            return;
        }

        // Clamp parameters to physically valid ranges
        frequency = std::clamp(frequency, 20.0f, sampleRate * 0.495f);
        q = std::clamp(q, 0.1f, 15.0f);
        gainDb = std::clamp(gainDb, -24.0f, +24.0f);

        const float omega = 2.0f * 3.14159265358979323846f * (frequency / sampleRate);
        const float sinOmega = std::sin(omega);
        const float cosOmega = std::cos(omega);
        const float alpha = sinOmega / (2.0f * q);
        const float A = std::pow(10.0f, gainDb * 0.025f); // 10^(gainDb / 40)
        const float twoSqrtAAlpha = 2.0f * std::sqrt(A) * alpha;

        float b0 = 1.0f, b1 = 0.0f, b2 = 0.0f;
        float a0 = 1.0f, a1 = 0.0f, a2 = 0.0f;

        switch (type) {
            case BiquadConfig::Type::Peaking:
                b0 = 1.0f + alpha * A;
                b1 = -2.0f * cosOmega;
                b2 = 1.0f - alpha * A;
                a0 = 1.0f + alpha / A;
                a1 = -2.0f * cosOmega;
                a2 = 1.0f - alpha / A;
                break;

            case BiquadConfig::Type::LowPass:
                b0 = (1.0f - cosOmega) * 0.5f;
                b1 = 1.0f - cosOmega;
                b2 = (1.0f - cosOmega) * 0.5f;
                a0 = 1.0f + alpha;
                a1 = -2.0f * cosOmega;
                a2 = 1.0f - alpha;
                break;

            case BiquadConfig::Type::HighPass:
                b0 = (1.0f + cosOmega) * 0.5f;
                b1 = -(1.0f + cosOmega);
                b2 = (1.0f + cosOmega) * 0.5f;
                a0 = 1.0f + alpha;
                a1 = -2.0f * cosOmega;
                a2 = 1.0f - alpha;
                break;

            case BiquadConfig::Type::LowShelf:
                b0 = A * ((A + 1.0f) - (A - 1.0f) * cosOmega + twoSqrtAAlpha);
                b1 = 2.0f * A * ((A - 1.0f) - (A + 1.0f) * cosOmega);
                b2 = A * ((A + 1.0f) - (A - 1.0f) * cosOmega - twoSqrtAAlpha);
                a0 = (A + 1.0f) + (A - 1.0f) * cosOmega + twoSqrtAAlpha;
                a1 = -2.0f * ((A - 1.0f) + (A + 1.0f) * cosOmega);
                a2 = (A + 1.0f) + (A - 1.0f) * cosOmega - twoSqrtAAlpha;
                break;

            case BiquadConfig::Type::HighShelf:
                b0 = A * ((A + 1.0f) + (A - 1.0f) * cosOmega + twoSqrtAAlpha);
                b1 = -2.0f * A * ((A - 1.0f) + (A + 1.0f) * cosOmega);
                b2 = A * ((A + 1.0f) + (A - 1.0f) * cosOmega - twoSqrtAAlpha);
                a0 = (A + 1.0f) - (A - 1.0f) * cosOmega + twoSqrtAAlpha;
                a1 = 2.0f * ((A - 1.0f) - (A + 1.0f) * cosOmega);
                a2 = (A + 1.0f) - (A - 1.0f) * cosOmega - twoSqrtAAlpha;
                break;

            default:
                setPassThrough();
                return;
        }

        const float invA0 = 1.0f / a0;
        m_b0 = b0 * invA0;
        m_b1 = b1 * invA0;
        m_b2 = b2 * invA0;
        m_a1 = a1 * invA0;
        m_a2 = a2 * invA0;
        m_active = true;
    }

    void setPassThrough() noexcept {
        m_b0 = 1.0f;
        m_b1 = 0.0f;
        m_b2 = 0.0f;
        m_a1 = 0.0f;
        m_a2 = 0.0f;
        m_active = false;
    }

    [[nodiscard]] inline float processSample(float in) noexcept {
        if (!m_active) return in;

        // Direct Form II Transposed implementation
        float out = m_b0 * in + m_z1;
        m_z1 = m_b1 * in - m_a1 * out + m_z2;
        m_z2 = m_b2 * in - m_a2 * out;

        // Flush subnormal/denormal floats to zero to avoid CPU throttling
        if (std::abs(m_z1) < 1.0e-15f) m_z1 = 0.0f;
        if (std::abs(m_z2) < 1.0e-15f) m_z2 = 0.0f;

        return out;
    }

private:
    float m_b0{1.0f}, m_b1{0.0f}, m_b2{0.0f};
    float m_a1{0.0f}, m_a2{0.0f};
    float m_z1{0.0f}, m_z2{0.0f};
    bool  m_active{false};
};

/**
 * @brief Stereo 3-Band Parametric Equalizer
 */
class StereoEqualizer3Band {
public:
    void init(float sampleRate) noexcept {
        m_sampleRate = sampleRate;
        for (int b = 0; b < 3; ++b) {
            m_filtersL[b].reset();
            m_filtersR[b].reset();
        }
    }

    void updateBand(int bandIndex, const BiquadConfig& config) noexcept {
        if (bandIndex < 0 || bandIndex >= 3) return;
        auto type = config.type.load(std::memory_order_relaxed);
        float freq = config.frequency.load(std::memory_order_relaxed);
        float q = config.q.load(std::memory_order_relaxed);
        float gain = config.gainDb.load(std::memory_order_relaxed);

        m_filtersL[bandIndex].update(type, m_sampleRate, freq, q, gain);
        m_filtersR[bandIndex].update(type, m_sampleRate, freq, q, gain);
    }

    inline void processStereo(float& left, float& right) noexcept {
        for (int b = 0; b < 3; ++b) {
            left = m_filtersL[b].processSample(left);
            right = m_filtersR[b].processSample(right);
        }
    }

    void reset() noexcept {
        for (int b = 0; b < 3; ++b) {
            m_filtersL[b].reset();
            m_filtersR[b].reset();
        }
    }

private:
    float m_sampleRate{48000.0f};
    Biquad m_filtersL[3];
    Biquad m_filtersR[3];
};

} // namespace OpenMixer
