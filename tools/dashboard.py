#!/usr/bin/env python3
"""Local dashboard launcher.

    python3 tools/dashboard.py [--port 8770] [--no-browser] [--demo]
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from isa.config import load_dotenv  # noqa: E402
from isa.web.server import DEFAULT_PORT, serve  # noqa: E402

if __name__ == "__main__":
    p = argparse.ArgumentParser(description="India Stock Analyzer local dashboard (127.0.0.1 only)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--demo", action="store_true", help="show the made-up portfolio from `isa.py demo`")
    a = p.parse_args()
    if a.demo:
        demo = Path(__file__).resolve().parent.parent / "data" / "demo"
        if not (demo / "ledger.json").is_file():
            p.error("run `python3 tools/isa.py demo` first")
        os.environ["ISA_DATA_DIR"] = str(demo)
    load_dotenv()
    serve(a.port, open_browser=not a.no_browser)
