"""Run utileefy without installing it: ``python cli.py image convert ...``."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from utileefy.cli import main  # noqa: E402

raise SystemExit(main())
