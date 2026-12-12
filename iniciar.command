#!/bin/zsh
set -e
cd -- "${0:A:h}"
python3 server.py --open-browser
