#!/usr/bin/env python3
"""Thin CLI wrapper; logic lives in gtm/digest/sales_playbook.py so it is unit-tested and type-checked."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gtm.digest.sales_playbook import main

if __name__ == "__main__":
    sys.exit(main())
