#pragma once
#include <atomic>
#include <cstdint>
#include <string>
#include <vector>
#include <utility>
#include <stdexcept>

namespace NS {
using UInteger = uint64_t;
using Integer = int64_t;
struct Range {
    UInteger location{}, length{};
    Range() = default;
    Range(UInteger off, UInteger len) : location(off), length(len) {}
    static Range Make(UInteger off, UInteger len) { return {off, len}; }
};
enum StringEncoding : UInteger { UTF8StringEncoding = 4 };
class Object {
    std::atomic<unsigned> count_{1};

  protected:
    virtual ~Object() = default;

  public:
    Object *retain() noexcept {
        count_.fetch_add(1, std::memory_order_relaxed);
        return this;
    }
    void release() noexcept {
        if (count_.fetch_sub(1, std::memory_order_acq_rel) == 1)
            delete this;
    }
};
class AutoreleasePool final : public Object {
    inline static thread_local AutoreleasePool *current_{};
    AutoreleasePool *prior_{};
    std::vector<Object *> pending_;
    bool installed_{};
    ~AutoreleasePool() override {
        if (!installed_)
            return;
        current_ = prior_;
        while (!pending_.empty()) {
            auto *obj = pending_.back();
            pending_.pop_back();
            obj->release();
        }
    }

  public:
    static AutoreleasePool *alloc() { return new AutoreleasePool; }
    AutoreleasePool *init() {
        if (installed_)
            throw std::logic_error("pool already active");
        prior_ = current_;
        current_ = this;
        installed_ = true;
        return this;
    }
    static void add(Object *obj) {
        if (current_)
            current_->pending_.push_back(obj);
    }
};
template <class T> T *autorelease(T *obj) {
    try {
        AutoreleasePool::add(obj);
    } catch (...) {
        obj->release();
        throw;
    }
    return obj;
}
template <class T> class SharedPtr {
    T *p_{};

  public:
    SharedPtr() = default;
    explicit SharedPtr(T *p) : p_(p) {}
    SharedPtr(const SharedPtr &r) : p_(r.p_) {
        if (p_)
            p_->retain();
    }
    SharedPtr(SharedPtr &&r) noexcept : p_(std::exchange(r.p_, nullptr)) {}
    ~SharedPtr() {
        if (p_)
            p_->release();
    }
    SharedPtr &operator=(SharedPtr r) noexcept {
        std::swap(p_, r.p_);
        return *this;
    }
    T *get() const { return p_; }
    T *operator->() const { return p_; }
    explicit operator bool() const { return p_ != nullptr; }
};
template <class T> SharedPtr<T> TransferPtr(T *obj) { return SharedPtr<T>(obj); }
template <class T> SharedPtr<T> RetainPtr(T *obj) {
    if (obj)
        obj->retain();
    return SharedPtr<T>(obj);
}
class Array final : public Object {
    std::vector<SharedPtr<Object>> items_;

  public:
    explicit Array(std::vector<SharedPtr<Object>> items) : items_(std::move(items)) {}
    UInteger count() const { return items_.size(); }
    template <class T = Object> T *object(UInteger index) const {
        return static_cast<T *>(items_.at(index).get());
    }
};
class String final : public Object {
    std::string value_;

  public:
    explicit String(std::string v) : value_(std::move(v)) {}
    static String *string(const char *s, StringEncoding e = UTF8StringEncoding) {
        if (!s || e != UTF8StringEncoding)
            throw std::invalid_argument("UTF-8 text required");
        return autorelease(new String(s));
    }
    const char *utf8String() const { return value_.c_str(); }
    UInteger lengthOfBytes(StringEncoding) const { return value_.size(); }
};
class Error final : public Object {
    SharedPtr<String> message_;

  public:
    explicit Error(const std::string &s) : message_(new String(s)) {}
    String *localizedDescription() const { return message_.get(); }
};
} // namespace NS
