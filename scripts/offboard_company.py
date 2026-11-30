#!/usr/bin/env python3
"""Thin CLI wrapper; logic lives in gtm/offboarding/offboard.py (company_main) so it is unit-tested and type-checked."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gtm.offboarding.offboard import company_main as main

if __name__ == "__main__":
    sys.exit(main())
