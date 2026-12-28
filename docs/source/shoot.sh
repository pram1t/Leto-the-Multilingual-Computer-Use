#!/bin/bash
# Saves the pictures next to this folder:  bash shoot.sh
cd "$(dirname "$0")"; here="$(pwd -W)"
shot() { timeout 40 "C:/Program Files/Google/Chrome/Application/chrome.exe" --headless=new --user-data-dir="$(cygpath -m "$(mktemp -d)")" --hide-scrollbars --force-device-scale-factor=2 --window-size=1600,$2 --virtual-time-budget=9000 --screenshot="$here/../$1.png" "file:///$here/pictures.html#$1" 2>/dev/null; }
shot cage 900 & shot hero 640 & wait; ls -l ../*.png
