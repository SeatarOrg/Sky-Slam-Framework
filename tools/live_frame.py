"""One versioned shared-memory slot common to capture, HLoc and YOLO."""
import struct

SIZE = 1280 * 720 * 3
# Odd version while writing, capture time and foreground path in the past
# 100 ms. A negative value means unavailable, distinct from stationary.
HEADER = struct.Struct('<Qdd')
