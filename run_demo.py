"""Shortcut for `python -m secureledger demo`. Use --help to see the options."""

import sys

from secureledger.__main__ import main

if __name__ == "__main__":
    main(["demo", *sys.argv[1:]])
