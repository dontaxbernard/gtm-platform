#!/usr/bin/env python3
"""Thin CLI wrapper; logic lives in gtm/connectors/sending.py so it is unit-tested and type-checked."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gtm.connectors.sending import main

if __name__ == "__main__":
    sys.exit(main())
