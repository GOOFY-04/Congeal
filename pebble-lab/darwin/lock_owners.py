"""Ownership shared by the cooperative scheduler and synchronous import gate."""
from collections.abc import MutableMapping
import ctypes as ct

# Keep in sync with LOCK_SLOTS. The scheduler parks all workers before
# changing tags or checking the Python maps. Only the matching owner
# word can change atomically within a shared-memory round.
# A tag is installed on a checked release or exclusive handoff. Every slow access
# takes the address out of the cache *before* managing contention, handoffs,
# recursion, destruction or a condition variable. A collision can cost a hit
# but must never lose a live owner.
SLOTS = 4096


class FoundationLock(ct.Structure):
    """Canonical NSLock state. Only the serial guest service path can update it."""
    _fields_ = [('owner', ct.c_uint64), ('waiters', ct.c_uint64)]


class LockOwners(MutableMapping):
    def __init__(self, owners):
        self.slow = dict(owners)
        self.slots = (ct.c_uint64 * (2*SLOTS))()

    @staticmethod
    def index(p):
        return 2 * (((p >> 2) ^ (p >> 14)) & (SLOTS-1))

    def _take(self, p):
        i = self.index(p)
        if p and self.slots[i] == p:
            if owner := self.slots[i+1]:
                self.slow[p] = owner
            self.slots[i] = self.slots[i+1] = 0
        return i

    def __getitem__(self, p):
        self._take(p)
        return self.slow[p]

    def __setitem__(self, p, owner):
        self._take(p)
        self.slow[p] = owner

    def __delitem__(self, p):
        i = self._take(p)
        del self.slow[p]
        if 0 < p < 1 << 64 and not self.slots[i+1]:
            self.slots[i] = p

    def assign_uncontested(self, p, owner):
        """Transfer a free mutex to its only runnable owner while all lanes are parked."""
        i = self.index(p)
        if 0 < p < 1 << 64 and not p & 3 and not self.slots[i+1] and p not in self.slow:
            self.slots[i], self.slots[i+1] = p, owner
        else:
            self[p] = owner

    def _active(self):
        return (self.slots[i] for i in range(0, len(self.slots), 2) if self.slots[i+1])

    def __len__(self):
        return len(self.slow) + sum(1 for _ in self._active())

    def __iter__(self):
        # Iteration may be followed by __getitem__, which promotes a slot.
        return iter([*self.slow, *self._active()])


class RWSlots:
    """Single-owner fast path. A lock with waiters stays in Threads.rwlocks."""
    COUNT = 16384

    def __init__(self):
        self.words = (ct.c_uint64 * (self.COUNT * 2))()

    @classmethod
    def index(cls, address):
        return 2 * (((address >> 3) ^ (address >> 17)) & (cls.COUNT - 1))

    def promote(self, address, owners):
        i = self.index(address)
        if address and self.words[i] == address:
            encoded = self.words[i+1]
            if encoded:
                assert not owners
                owners[encoded >> 1] = -1 if encoded & 1 else 1
            self.words[i] = self.words[i+1] = 0

    def publish_free(self, address):
        i = self.index(address)
        # A collision may evict an idle tag, never a live reader or writer.
        if 0 < address < (1 << 64) and not address & 3 and not self.words[i+1]:
            self.words[i] = address
