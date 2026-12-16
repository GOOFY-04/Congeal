"""Optional order-independent diagnostics for synchronized CPU-visible buffers."""
import hashlib


WIDTHS = (4, 8, 12, 16, 20, 24, 28, 32, 48, 64)
LIMIT = 4 << 20


def record_widths(size):
    """At least two complete records. No interpretation of padding or data types."""
    return [n for n in WIDTHS if 2*n <= size <= LIMIT and size % n == 0]


def record_digests(data):
    """Hash bytes sorted in equal-sized records. Keep multiplicity, including zeros."""
    result = {}
    for width in record_widths(len(data)):
        # Only retain one ordering at a time. With the smallest width the
        # largest allowed input contains 1,048,576 short byte strings.
        chunks = sorted(data[i:i+width] for i in range(0, len(data), width))
        digest = hashlib.sha256()
        for start in range(0, len(chunks), 16384):
            digest.update(b''.join(chunks[start:start+16384]))
        result[str(width)] = digest.hexdigest()
        del chunks
    return result
