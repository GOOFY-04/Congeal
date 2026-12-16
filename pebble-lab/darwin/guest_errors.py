"""Guest control flow shared with the launcher."""


class EventLoopReady(NotImplementedError):
    """NSApplication is running. Dispatch further callbacks outside emu_start."""
