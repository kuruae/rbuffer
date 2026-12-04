#pragma once

#include <boost/lockfree/spsc_queue.hpp>
#include <cstddef>
#include <utility>

template <typename T, size_t Capacity>
class BoostSpsc {
private:
    boost::lockfree::spsc_queue<T, boost::lockfree::capacity<Capacity>> queue_;

public:
    [[nodiscard]] inline bool push(T&& item) { return queue_.push(std::move(item)); }

    inline bool pop(T& item) { return queue_.pop(item); }

    [[nodiscard]] size_t size_approx() const noexcept { return queue_.read_available(); }
};
