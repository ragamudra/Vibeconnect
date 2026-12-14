"""Render the social preview image (frontend/public/og-image.png, 1200x627) from frontend/social/og-card.html
with headless Chrome. Run after editing the card:  .venv/bin/python backend/scripts/render_og_image.py
"""
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "social" / "og-card.html"
OUT = ROOT / "frontend" / "public" / "og-image.png"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1200, 627


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()[:24]
    return struct.unpack(">II", data[16:24])


def main() -> None:
    if not Path(CHROME).exists():
        sys.exit("Google Chrome not found")
    profile = tempfile.mkdtemp(prefix="og-chrome-")
    try:
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={profile}",
                        f"--window-size={W},{H}", "--force-device-scale-factor=1", "--virtual-time-budget=3000",
                        f"--screenshot={OUT}", SRC.as_uri()], check=True, capture_output=True)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    size = png_size(OUT)
    if size != (W, H):
        sys.exit(f"Rendered {size}, expected {(W, H)}")
    print(f"{OUT.relative_to(ROOT)}: {W}x{H}, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
