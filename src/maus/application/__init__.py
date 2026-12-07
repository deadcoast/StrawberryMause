"""Application operations shared by desktop and command-line interfaces."""

from .playback import PlaybackControl, PlaybackEngine, PlaybackOptions, PlaybackResult

__all__ = ['PlaybackControl', 'PlaybackEngine', 'PlaybackOptions', 'PlaybackResult']
