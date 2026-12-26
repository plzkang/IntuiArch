"""Equivalent to intuiarch model."""
import sys

from ..cli import main

sys.argv.insert(1, "model")
raise SystemExit(main())
