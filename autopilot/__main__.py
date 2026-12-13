import sys
from pathlib import Path

sys.path[0] = str(Path(__file__).resolve().parent.parent)  # pas le dossier autopilot/ lui-même

from autopilot.cli import main  # noqa: E402

sys.exit(main())
