"""Ownership shared by the cooperative scheduler and synchronous import gate."""
from collections.abc import MutableMapping
import ctypes as ct

# Keep in sync with LOCK_SLOTS. The emulator runs one guest thread at a time.
# A cache slot is only installed after a checked release. Every slow access
# takes the address out of the cache *before* managing contention, handoffs,
# recursion, destruction or a condition variable. A collision can cost a hit
# but must never lose a live owner.
SLOTS = 4096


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

    def _active(self):
        return (self.slots[i] for i in range(0, len(self.slots), 2) if self.slots[i+1])

    def __len__(self):
        return len(self.slow) + sum(1 for _ in self._active())

    def __iter__(self):
        # Iteration may be followed by __getitem__, which promotes a slot.
        return iter([*self.slow, *self._active()])
