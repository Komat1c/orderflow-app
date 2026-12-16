"""python -m orderflow.search.reporting --merge-audit TARGET OTHER"""

from __future__ import annotations

import argparse
from pathlib import Path

from orderflow.search.reporting import merge_audit


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--merge-audit", nargs=2, type=Path, metavar=("TARGET", "OTHER"), required=True)
    a = p.parse_args()
    merge_audit(a.merge_audit[0], a.merge_audit[1])


if __name__ == "__main__":
    main()
