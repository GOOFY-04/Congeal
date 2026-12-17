"""Bounds and helpers for optional Metal transfer and launch diagnostics."""
import hashlib


WIDTHS = (4, 8, 12, 16, 20, 24, 28, 32, 48, 64)
LIMIT = 4 << 20
# Separate from the per-command buffer limit. A full compute run can span
# hundreds of thousands of short launches across many submissions.
GRID_RUN_LIMIT = 1 << 19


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


# A launch shares one budget with all its children. Duplicate buffers take
# one slot and one file, regardless of PID or submission count.
CAPTURE_BYTES = 128 << 20
CAPTURE_FILES = 4096


class ReadbackCapture:
    """Private output. Keep guest bytes out of reports, errors and file names."""
    def __init__(self, path):
        from capture_directory import new_directory
        self.path = new_directory(path)
        self.saved = set()
        self.total = self.duplicates = self.oversized = self.skipped = 0

    def add(self, digest, size, snapshot):
        # Take a copy only for a new, bounded buffer. Never retain a borrowed
        # staging address beyond the synchronous call.
        if size > LIMIT:
            self.oversized += 1
            return
        if digest in self.saved:
            self.duplicates += 1
            return
        if len(self.saved) >= CAPTURE_FILES or self.total + size > CAPTURE_BYTES:
            self.skipped += 1
            return
        data = snapshot()
        if size <= 0 or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('readback changed during capture')
        with (self.path/(digest + '.readback')).open('xb') as file:
            if file.write(data) != size:
                raise OSError('short readback write')
        self.total += size
        self.saved.add(digest)

    def summary(self):
        return dict(files=len(self.saved), bytes=self.total, duplicates=self.duplicates,
                    oversized=self.oversized, skipped=self.skipped, maxBufferBytes=LIMIT,
                    maxFiles=CAPTURE_FILES, maxBytes=CAPTURE_BYTES)
