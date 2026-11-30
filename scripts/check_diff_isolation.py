#!/usr/bin/env python3
"""Thin CLI wrapper; logic lives in gtm/brain/maintenance.py so it is unit-tested and type-checked."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gtm.brain.maintenance import isolation_main

if __name__ == "__main__":
    sys.exit(isolation_main())
