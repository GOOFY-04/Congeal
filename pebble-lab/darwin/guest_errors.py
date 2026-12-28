"""Guest control flow shared with the launcher."""


class PresentLimit(Exception):
    """The requested number of completed application drawables was observed."""


class PreviewClosed(Exception):
    """The user closed an opt-in CAMetalLayer preview before guest exit."""


class EventLoopReady(NotImplementedError):
    """NSApplication is running. Dispatch further callbacks outside emu_start."""
