#include "MatrixMixer.hpp"
#include <cmath>
#include <cstring>

namespace OpenMixer {

MatrixMixer::MatrixMixer(size_t maxBlockSize, float sampleRate)
    : m_sampleRate(sampleRate), m_maxBlockSize(maxBlockSize) {
    m_stripScratchL.assign(maxBlockSize, 0.0f);
    m_stripScratchR.assign(maxBlockSize, 0.0f);

    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        m_busAccumL[b].assign(maxBlockSize, 0.0f);
        m_busAccumR[b].assign(maxBlockSize, 0.0f);
    }

    setSampleRate(sampleRate);
}

void MatrixMixer::setSampleRate(float sampleRate) {
    m_sampleRate = sampleRate;

    for (size_t s = 0; s < TOTAL_STRIPS; ++s) {
        m_gates[s].init(sampleRate);
        m_stripEqs[s].init(sampleRate);
        m_compressors[s].init(sampleRate);
        m_stripBallistics[s].init(sampleRate);
    }

    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        m_busLimiters[b].init(sampleRate);
        m_busBallistics[b].init(sampleRate);
    }

    reset();
}

void MatrixMixer::reset() {
    for (size_t s = 0; s < TOTAL_STRIPS; ++s) {
        m_stripEqs[s].reset();
        m_stripBallistics[s].reset();
        m_stripTelemetries[s].reset();
    }

    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        m_busBallistics[b].reset();
        m_busTelemetries[b].reset();
    }
}

void MatrixMixer::processBlock(const float* const* inputsL,
                               const float* const* inputsR,
                               float** outputsL,
                               float** outputsR,
                               size_t numSamples) noexcept {
    if (numSamples == 0 || numSamples > m_maxBlockSize) return;

    // 1. Zero out all bus accumulation buffers
    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        std::memset(m_busAccumL[b].data(), 0, numSamples * sizeof(float));
        std::memset(m_busAccumR[b].data(), 0, numSamples * sizeof(float));
    }

    // 2. Check if ANY strip has solo active
    bool anySolo = false;
    for (size_t s = 0; s < TOTAL_STRIPS; ++s) {
        if (m_stripConfigs[s].solo.load(std::memory_order_relaxed)) {
            anySolo = true;
            break;
        }
    }

    // 3. Process each strip
    for (size_t s = 0; s < TOTAL_STRIPS; ++s) {
        const auto& config = m_stripConfigs[s];

        const float* inL = (inputsL && inputsL[s]) ? inputsL[s] : nullptr;
        const float* inR = (inputsR && inputsR[s]) ? inputsR[s] : nullptr;

        // If no input connected, clear strip scratch and meters
        if (!inL && !inR) {
            m_stripTelemetries[s].peakL.store(0.0f, std::memory_order_relaxed);
            m_stripTelemetries[s].peakR.store(0.0f, std::memory_order_relaxed);
            m_stripTelemetries[s].rmsL.store(0.0f, std::memory_order_relaxed);
            m_stripTelemetries[s].rmsR.store(0.0f, std::memory_order_relaxed);
            continue;
        }

        // Copy input to scratch buffers (or zero if single channel mono)
        for (size_t i = 0; i < numSamples; ++i) {
            m_stripScratchL[i] = inL ? inL[i] : (inR ? inR[i] : 0.0f);
            m_stripScratchR[i] = inR ? inR[i] : (inL ? inL[i] : 0.0f);
        }

        // Sync EQ parameters
        for (int band = 0; band < 3; ++band) {
            m_stripEqs[s].updateBand(band, config.eqBands[band]);
        }

        bool gateOn = config.gateEnabled.load(std::memory_order_relaxed);
        float gateThresh = config.gateThresholdDb.load(std::memory_order_relaxed);

        bool compOn = config.compEnabled.load(std::memory_order_relaxed);
        float compThresh = config.compThresholdDb.load(std::memory_order_relaxed);
        float compRatio = config.compRatio.load(std::memory_order_relaxed);

        // DSP Chain: Noise Gate -> 3-Band EQ -> Compressor
        for (size_t i = 0; i < numSamples; ++i) {
            float& sL = m_stripScratchL[i];
            float& sR = m_stripScratchR[i];

            // 1. Noise Gate
            m_gates[s].processStereo(sL, sR, gateThresh, gateOn);

            // 2. 3-Band Parametric EQ
            m_stripEqs[s].processStereo(sL, sR);

            // 3. Compressor
            m_compressors[s].processStereo(sL, sR, compThresh, compRatio, compOn);
        }

        // Panning and Gain
        float gain = config.gainLinear.load(std::memory_order_relaxed);
        float pan = std::clamp(config.pan.load(std::memory_order_relaxed), -1.0f, +1.0f);

        // Constant Power Panning (-3dB center)
        // angle: 0 (L) to pi/2 (R). Center is pi/4.
        float angle = (pan + 1.0f) * 0.25f * 3.14159265358979323846f;
        float panGainL = std::cos(angle) * 1.41421356f * gain; // 1.4142 = sqrt(2) for 0dB center boost
        float panGainR = std::sin(angle) * 1.41421356f * gain;

        for (size_t i = 0; i < numSamples; ++i) {
            m_stripScratchL[i] *= panGainL;
            m_stripScratchR[i] *= panGainR;
        }

        // Update Strip Meter Telemetry (Shows pre-fader/post-DSP input levels on the UI)
        m_stripBallistics[s].processBlock(m_stripScratchL.data(),
                                          m_stripScratchR.data(),
                                          numSamples,
                                          m_stripTelemetries[s]);

        // Evaluate Solo and Mute
        bool isMuted = config.mute.load(std::memory_order_relaxed);
        bool isSolo = config.solo.load(std::memory_order_relaxed);

        // If muted, or if another strip is soloed and this one is not, skip bus summing
        if (isMuted || (anySolo && !isSolo)) {
            continue;
        }

        // Matrix routing to output buses
        for (size_t b = 0; b < TOTAL_BUSES; ++b) {
            if (config.busRouting[b].load(std::memory_order_relaxed)) {
                float* accumL = m_busAccumL[b].data();
                float* accumR = m_busAccumR[b].data();
                const float* strL = m_stripScratchL.data();
                const float* strR = m_stripScratchR.data();

                for (size_t i = 0; i < numSamples; ++i) {
                    accumL[i] += strL[i];
                    accumR[i] += strR[i];
                }
            }
        }
    }

    // 4. Process each output bus (Master Gain, Mute, Limiter, Metering)
    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        const auto& busCfg = m_busConfigs[b];
        float* busL = m_busAccumL[b].data();
        float* busR = m_busAccumR[b].data();

        bool isBusMuted = busCfg.mute.load(std::memory_order_relaxed);
        float busGain = busCfg.gainLinear.load(std::memory_order_relaxed);
        bool limiterOn = busCfg.limiterEnabled.load(std::memory_order_relaxed);
        float limiterCeiling = busCfg.limiterCeilingDb.load(std::memory_order_relaxed);

        if (isBusMuted) {
            std::memset(busL, 0, numSamples * sizeof(float));
            std::memset(busR, 0, numSamples * sizeof(float));
        } else {
            // Apply Master Bus Gain & Limiter
            for (size_t i = 0; i < numSamples; ++i) {
                busL[i] *= busGain;
                busR[i] *= busGain;
                m_busLimiters[b].processStereo(busL[i], busR[i], limiterCeiling, limiterOn);
            }
        }

        // Update Bus Meter Telemetry
        m_busBallistics[b].processBlock(busL, busR, numSamples, m_busTelemetries[b]);

        // Output to destination buffers if provided
        if (outputsL && outputsL[b]) {
            std::memcpy(outputsL[b], busL, numSamples * sizeof(float));
        }
        if (outputsR && outputsR[b]) {
            std::memcpy(outputsR[b], busR, numSamples * sizeof(float));
        }
    }
}

} // namespace OpenMixer
