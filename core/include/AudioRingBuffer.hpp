#pragma once

#include <atomic>
#include <vector>
#include <cstddef>
#include <cstring>
#include <algorithm>

namespace OpenMixer {

/**
 * @brief Lock-Free Single-Producer Single-Consumer (SPSC) Ring Buffer
 * 
 * Optimized for real-time audio sample streaming between independent hardware clock domains
 * (e.g. from a WASAPI capture thread into the central mixer, or from the mixer to a playback thread).
 * 
 * Guarantees:
 * - Lock-free and wait-free
 * - Strictly zero memory allocations during read/write
 * - Cache-line aligned head and tail to prevent false sharing
 */
template <typename T>
class SpscRingBuffer {
public:
    explicit SpscRingBuffer(size_t capacity = 4096)
        : m_capacity(RoundUpPowerOfTwo(capacity)),
          m_mask(m_capacity - 1),
          m_buffer(m_capacity) {
        m_head.store(0, std::memory_order_relaxed);
        m_tail.store(0, std::memory_order_relaxed);
    }

    void reset() noexcept {
        m_head.store(0, std::memory_order_relaxed);
        m_tail.store(0, std::memory_order_relaxed);
    }

    size_t getCapacity() const noexcept {
        return m_capacity;
    }

    // Number of items available to read
    size_t getAvailableRead() const noexcept {
        size_t head = m_head.load(std::memory_order_acquire);
        size_t tail = m_tail.load(std::memory_order_relaxed);
        return head - tail;
    }

    // Free space available to write
    size_t getAvailableWrite() const noexcept {
        size_t head = m_head.load(std::memory_order_relaxed);
        size_t tail = m_tail.load(std::memory_order_acquire);
        return m_capacity - (head - tail);
    }

    /**
     * @brief Write elements into the ring buffer (Called exclusively by Producer)
     * @return Number of elements successfully written
     */
    size_t write(const T* src, size_t count) noexcept {
        if (!src || count == 0) return 0;

        size_t head = m_head.load(std::memory_order_relaxed);
        size_t tail = m_tail.load(std::memory_order_acquire);
        size_t freeSpace = m_capacity - (head - tail);
        size_t toWrite = std::min(count, freeSpace);

        if (toWrite == 0) return 0;

        size_t writeIndex = head & m_mask;
        size_t firstChunk = std::min(toWrite, m_capacity - writeIndex);
        size_t secondChunk = toWrite - firstChunk;

        std::memcpy(&m_buffer[writeIndex], src, firstChunk * sizeof(T));
        if (secondChunk > 0) {
            std::memcpy(&m_buffer[0], src + firstChunk, secondChunk * sizeof(T));
        }

        m_head.store(head + toWrite, std::memory_order_release);
        return toWrite;
    }

    /**
     * @brief Read elements from the ring buffer (Called exclusively by Consumer)
     * @return Number of elements successfully read
     */
    size_t read(T* dst, size_t count) noexcept {
        if (!dst || count == 0) return 0;

        size_t head = m_head.load(std::memory_order_acquire);
        size_t tail = m_tail.load(std::memory_order_relaxed);
        size_t available = head - tail;
        size_t toRead = std::min(count, available);

        if (toRead == 0) return 0;

        size_t readIndex = tail & m_mask;
        size_t firstChunk = std::min(toRead, m_capacity - readIndex);
        size_t secondChunk = toRead - firstChunk;

        std::memcpy(dst, &m_buffer[readIndex], firstChunk * sizeof(T));
        if (secondChunk > 0) {
            std::memcpy(dst + firstChunk, &m_buffer[0], secondChunk * sizeof(T));
        }

        m_tail.store(tail + toRead, std::memory_order_release);
        return toRead;
    }

private:
    static size_t RoundUpPowerOfTwo(size_t val) noexcept {
        if (val < 2) return 2;
        --val;
        val |= val >> 1;
        val |= val >> 2;
        val |= val >> 4;
        val |= val >> 8;
        val |= val >> 16;
#if defined(_WIN64) || defined(__x86_64__)
        val |= val >> 32;
#endif
        return val + 1;
    }

    const size_t m_capacity;
    const size_t m_mask;
    std::vector<T> m_buffer;

    // Align to 64 bytes (standard L1 cache line size) to prevent CPU cache contention / false sharing
    alignas(64) std::atomic<size_t> m_head{0};
    alignas(64) std::atomic<size_t> m_tail{0};
};

} // namespace OpenMixer
