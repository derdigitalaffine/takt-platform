"""Restart a crashed graphical player, without passing credentials on the command line."""
import subprocess
import sys
import time
from pathlib import Path


def main():
    script = Path(__file__).with_name("player.py")
    while True:
        status = subprocess.call([sys.executable, str(script), *sys.argv[1:]], cwd=script.parent)
        if status in (0, 2, 3):
            return status
        time.sleep(10)


if __name__ == "__main__":
    raise SystemExit(main())
