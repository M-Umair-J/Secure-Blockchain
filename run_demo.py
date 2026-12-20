"""Shortcut for `python -m secure_blockchain demo`. Use --help to see the options."""

import sys

from secure_blockchain.__main__ import main

if __name__ == "__main__":
    main(["demo", *sys.argv[1:]])
