#!/usr/bin/env python3
"""Open a case file in the Corporea viewer, on this computer only.

    python scripts/view_case.py build/case-mrhead.glb
    python scripts/view_case.py                 # viewer only; open a file from inside it

Serves ``viewer/`` and the one case file from ``127.0.0.1`` (never another interface) and
opens the default browser. A local server is needed only because browsers refuse to load
JavaScript modules from ``file://``. Nothing is uploaded anywhere: the server has exactly two
things to hand out, the viewer and the file named here. Stop it with Ctrl+C.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import threading
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER = REPO_ROOT / "viewer"
CASE_ROUTE = "/case.glb"


class _Handler(http.server.SimpleHTTPRequestHandler):
    case_file: Path | None = None

    def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
        if self.path.split("?")[0] == CASE_ROUTE and self.case_file is not None:
            data = self.case_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "model/gltf-binary")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("case", type=Path, nargs="?", help="a .glb case file")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    handler = functools.partial(_Handler, directory=str(VIEWER))
    case_file = args.case.resolve() if args.case else None
    if case_file is not None and not case_file.is_file():
        parser.error(f"{args.case} is not a file")
    _Handler.case_file = case_file
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    url = f"http://127.0.0.1:{args.port}/" + (
        f"?case={CASE_ROUTE.lstrip('/')}" if args.case else ""
    )
    print(f"Corporea viewer at {url}  (this computer only; Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
