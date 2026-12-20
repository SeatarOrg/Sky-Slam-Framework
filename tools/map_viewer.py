"""Compatibility launcher for the HLoc-owned display window."""
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.hloc.window import load_cloud_view, main


if __name__ == '__main__':
    main()
