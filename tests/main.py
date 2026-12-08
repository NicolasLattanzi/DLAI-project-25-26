import os
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent


def main(args=None):
    sys.path.insert(0, str(ROOT / "src"))
    os.chdir(ROOT)
    cli_args = list(args) if args else [str(TESTS_DIR), "-v", "--tb=short"]
    return pytest.main(cli_args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
