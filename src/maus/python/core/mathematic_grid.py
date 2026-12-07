"""
MATHEMATICAL_GRID and Grid-based navigation system
"""

from __future__ import annotations

from maus.domain.geometry import (
    ScreenSpec,
    map_timestamp_to_timeline,
    normalized_to_grid,
    normalized_to_pixel,
    pixel_to_normalized,
)

GRID = {
    'origin': (2, 1, 0),  # user/ directory position
    'neighbors': {
        'north': ('../modules/', 2, 2, 0),  # More advanced
        'south': ('../support/', 2, 0, 0),  # Support layer
        'east': ('../reference/', 3, 1, 0),  # Technical docs
        'west': ('../', 1, 1, 0),  # Parent
        'up': ('../architecture/', 2, 1, 1),  # System level
        'down': None,  # Leaf node
    },
    'distance_matrix': [
        [0, 1, 1, 2, 2, 3, 3, 3, 3],  # From Getting-Started
        [1, 0, 1, 2, 2, 3, 3, 3, 3],  # From Installation
        [1, 1, 0, 1, 2, 2, 3, 3, 3],  # From Recording
        # ... continues for all files
    ],
    'shortest_paths': {
        'Getting-Started->Advanced-Editing': [
            'Getting-Started',
            'Recording',
            'Editing',
            'Advanced-Editing',
        ],
        'Installation->Playback': [
            'Installation',
            'Recording',
            'Playback',
        ],
    },
}


__all__ = [
    'GRID',
    'ScreenSpec',
    'map_timestamp_to_timeline',
    'normalized_to_grid',
    'normalized_to_pixel',
    'pixel_to_normalized',
]
