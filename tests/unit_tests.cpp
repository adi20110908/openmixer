#include "MatrixMixer.hpp"
#include "AudioRingBuffer.hpp"
#include <iostream>
#include <cassert>
#include <vector>
#include <cmath>

using namespace OpenMixer;

void TestDecibelConversion() {
    std::cout << "[TEST] Running TestDecibelConversion()..." << std::endl;
    assert(std::abs(DbToLinear(0.0f) - 1.0f) < 1e-4f);
    assert(std::abs(DbToLinear(-6.0206f) - 0.5f) < 1e-3f);
    assert(std::abs(DbToLinear(6.0206f) - 2.0f) < 1e-3f);
    assert(DbToLinear(-95.0f) == 0.0f); // Silence floor

    assert(std::abs(LinearToDb(1.0f) - 0.0f) < 1e-4f);
    assert(std::abs(LinearToDb(0.5f) - (-6.0206f)) < 1e-3f);
    assert(std::abs(LinearToDb(2.0f) - 6.0206f) < 1e-3f);
    std::cout << "  -> PASSED" << std::endl;
}

void TestSpscRingBuffer() {
    std::cout << "[TEST] Running TestSpscRingBuffer()..." << std::endl;
    SpscRingBuffer<float> rb(256); // Will round up to 256
    assert(rb.getCapacity() == 256);
    assert(rb.getAvailableRead() == 0);
    assert(rb.getAvailableWrite() == 256);

    std::vector<float> writeData(100);
    for (size_t i = 0; i < 100; ++i) writeData[i] = static_cast<float>(i + 1);

    size_t written = rb.write(writeData.data(), 100);
    assert(written == 100);
    assert(rb.getAvailableRead() == 100);
    assert(rb.getAvailableWrite() == 156);

    std::vector<float> readData(100, 0.0f);
    size_t readCount = rb.read(readData.data(), 100);
    assert(readCount == 100);
    assert(rb.getAvailableRead() == 0);
    for (size_t i = 0; i < 100; ++i) {
        assert(readData[i] == static_cast<float>(i + 1));
    }

    // Test circular wrap-around
    std::vector<float> streamA(200, 42.0f);
    std::vector<float> streamB(150, 99.0f);

    rb.write(streamA.data(), 200);
    std::vector<float> dump(100);
    rb.read(dump.data(), 100); // tail moves, wrap-around ready

    size_t writtenB = rb.write(streamB.data(), 150);
    assert(writtenB == 150);

    std::vector<float> verify(250);
    size_t readTotal = rb.read(verify.data(), 250);
    assert(readTotal == 250);
    assert(verify[0] == 42.0f);
    assert(verify[99] == 42.0f);
    assert(verify[100] == 99.0f);
    assert(verify[249] == 99.0f);
    std::cout << "  -> PASSED" << std::endl;
}

void TestBiquadFilterStability() {
    std::cout << "[TEST] Running TestBiquadFilterStability()..." << std::endl;
    Biquad bq;
    bq.update(BiquadConfig::Type::LowPass, 48000.0f, 1000.0f, 0.707f, 0.0f);

    // Feed Dirac impulse
    float out = bq.processSample(1.0f);
    assert(!std::isnan(out) && !std::isinf(out));

    // Process zeros to check decay
    for (int i = 0; i < 2000; ++i) {
        out = bq.processSample(0.0f);
        assert(!std::isnan(out) && !std::isinf(out));
    }
    // Should decay to practically zero
    assert(std::abs(out) < 1e-4f);
    std::cout << "  -> PASSED" << std::endl;
}

void TestNoiseGate() {
    std::cout << "[TEST] Running TestNoiseGate()..." << std::endl;
    NoiseGate gate;
    gate.init(48000.0f);
    gate.setTiming(0.1f, 1.0f, 10.0f); // fast release for test

    float quietL = 0.0001f; // ~ -80 dBFS
    float quietR = 0.0001f;

    // Process 2000 samples of quiet signal with -40dB threshold
    for (int i = 0; i < 2000; ++i) {
        float l = quietL;
        float r = quietR;
        gate.processStereo(l, r, -40.0f, true);
    }

    float l = quietL;
    float r = quietR;
    gate.processStereo(l, r, -40.0f, true);
    assert(l < 1e-6f); // Should be gated / attenuated
    std::cout << "  -> PASSED" << std::endl;
}

void TestMatrixRoutingAndSumming() {
    std::cout << "[TEST] Running TestMatrixRoutingAndSumming()..." << std::endl;
    const size_t blockSize = 128;
    MatrixMixer mixer(blockSize, 48000.0f);

    // Setup input buffers
    std::vector<float> strip0L(blockSize, 0.3f);
    std::vector<float> strip0R(blockSize, 0.3f);
    std::vector<float> strip1L(blockSize, 0.4f);
    std::vector<float> strip1R(blockSize, 0.4f);

    const float* inL[TOTAL_STRIPS] = { nullptr };
    const float* inR[TOTAL_STRIPS] = { nullptr };
    inL[0] = strip0L.data();
    inR[0] = strip0R.data();
    inL[1] = strip1L.data();
    inR[1] = strip1R.data();

    std::vector<float> outBufL[TOTAL_BUSES];
    std::vector<float> outBufR[TOTAL_BUSES];
    float* outL[TOTAL_BUSES] = { nullptr };
    float* outR[TOTAL_BUSES] = { nullptr };

    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        outBufL[b].assign(blockSize, 0.0f);
        outBufR[b].assign(blockSize, 0.0f);
        outL[b] = outBufL[b].data();
        outR[b] = outBufR[b].data();
    }

    // 1. Route Strip 0 -> Bus 0 (A1) and Bus 5 (B1)
    mixer.getStripConfig(0).busRouting[0].store(true);
    mixer.getStripConfig(0).busRouting[5].store(true);

    // 2. Route Strip 1 -> Bus 0 (A1)
    mixer.getStripConfig(1).busRouting[0].store(true);

    mixer.processBlock(inL, inR, outL, outR, blockSize);

    // Bus 0 should contain sum of Strip 0 and Strip 1: ~0.3 + 0.4 = 0.7
    for (size_t i = 0; i < blockSize; ++i) {
        assert(std::abs(outBufL[0][i] - 0.7f) < 0.05f);
        assert(std::abs(outBufR[0][i] - 0.7f) < 0.05f);
    }

    // Bus 5 (B1) should contain only Strip 0: ~0.3
    for (size_t i = 0; i < blockSize; ++i) {
        assert(std::abs(outBufL[5][i] - 0.3f) < 0.05f);
        assert(std::abs(outBufR[5][i] - 0.3f) < 0.05f);
    }

    // Bus 1 (A2) should be silence
    for (size_t i = 0; i < blockSize; ++i) {
        assert(outBufL[1][i] == 0.0f);
        assert(outBufR[1][i] == 0.0f);
    }

    // 3. Test Mute on Strip 0
    mixer.getStripConfig(0).mute.store(true);
    mixer.processBlock(inL, inR, outL, outR, blockSize);

    // Bus 0 now has only Strip 1: ~0.4
    for (size_t i = 0; i < blockSize; ++i) {
        assert(std::abs(outBufL[0][i] - 0.4f) < 0.05f);
    }
    // Bus 5 is now silence
    for (size_t i = 0; i < blockSize; ++i) {
        assert(outBufL[5][i] == 0.0f);
    }

    // 4. Test Solo: Unmute Strip 0, Solo Strip 0
    mixer.getStripConfig(0).mute.store(false);
    mixer.getStripConfig(0).solo.store(true); // Strip 0 is soloed, Strip 1 is NOT
    mixer.processBlock(inL, inR, outL, outR, blockSize);

    // Bus 0 now has only Strip 0: ~0.3 (Strip 1 is silenced by solo)
    for (size_t i = 0; i < blockSize; ++i) {
        assert(std::abs(outBufL[0][i] - 0.3f) < 0.05f);
    }

    std::cout << "  -> PASSED" << std::endl;
}

void TestMasterBusLimiter() {
    std::cout << "[TEST] Running TestMasterBusLimiter()..." << std::endl;
    const size_t blockSize = 128;
    MatrixMixer mixer(blockSize, 48000.0f);

    // Overload input: 1.0f on Strip 0 and 1.0f on Strip 1 (Sum = 2.0f, +6dBFS!)
    std::vector<float> loudL(blockSize, 1.0f);
    std::vector<float> loudR(blockSize, 1.0f);

    const float* inL[TOTAL_STRIPS] = { nullptr };
    const float* inR[TOTAL_STRIPS] = { nullptr };
    inL[0] = loudL.data();
    inR[0] = loudR.data();
    inL[1] = loudL.data();
    inR[1] = loudR.data();

    mixer.getStripConfig(0).busRouting[0].store(true);
    mixer.getStripConfig(1).busRouting[0].store(true);

    std::vector<float> outBufL[TOTAL_BUSES];
    std::vector<float> outBufR[TOTAL_BUSES];
    float* outL[TOTAL_BUSES] = { nullptr };
    float* outR[TOTAL_BUSES] = { nullptr };

    for (size_t b = 0; b < TOTAL_BUSES; ++b) {
        outBufL[b].assign(blockSize, 0.0f);
        outBufR[b].assign(blockSize, 0.0f);
        outL[b] = outBufL[b].data();
        outR[b] = outBufR[b].data();
    }

    mixer.processBlock(inL, inR, outL, outR, blockSize);

    // Peak Limiter default ceiling is -0.1 dBFS (~0.9885 linear)
    float maxSeen = 0.0f;
    for (size_t i = 0; i < blockSize; ++i) {
        maxSeen = std::max(maxSeen, std::abs(outBufL[0][i]));
    }
    assert(maxSeen <= 1.0f); // Never exceeds 0dBFS
    assert(maxSeen > 0.95f); // Limiter preserves maximum allowed loudness
    std::cout << "  -> PASSED (Max output sample clamped to: " << maxSeen << ")" << std::endl;
}

int main() {
    std::cout << "=== OpenMixer Core Audio Engine Test Suite ===" << std::endl;
    try {
        TestDecibelConversion();
        TestSpscRingBuffer();
        TestBiquadFilterStability();
        TestNoiseGate();
        TestMatrixRoutingAndSumming();
        TestMasterBusLimiter();
        std::cout << "\n>>> ALL TESTS PASSED SUCCESSFULLY! <<<" << std::endl;
    } catch (const std::exception& ex) {
        std::cerr << "EXCEPTION: " << ex.what() << std::endl;
        return 1;
    }
    return 0;
}
