"""Serve a folder over HTTP with Range support, like a debrid host would.

GET /__stats returns the total number of bytes sent so far.

python tests/serve_media.py [FOLDER] [--port 8099] [--rate-mbps 0]
--rate-mbps limits the bandwidth, to see how much a mode really reads.
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import re
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class RangeHandler(SimpleHTTPRequestHandler):
    rate_bps = 0
    served = 0

    def send_head(self):
        if self.path == "/__stats":
            body = str(RangeHandler.served).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            self.send_error(404)
            return None
        size = path.stat().st_size
        start, end = 0, size - 1
        match = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match:
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                start = size - int(match.group(2))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "video/x-matroska")
        # Test tool only: lets the web player fetch subtitles from here.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        handle = open(path, "rb")
        handle.seek(start)
        self._remaining = end - start + 1
        return handle

    def copyfile(self, source, outputfile):
        chunk = 64 * 1024
        while self._remaining > 0:
            data = source.read(min(chunk, self._remaining))
            if not data:
                break
            try:
                outputfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                break
            self._remaining -= len(data)
            RangeHandler.served += len(data)
            if self.rate_bps:
                time.sleep(len(data) / self.rate_bps)

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args} | total served {RangeHandler.served / 1e6:.1f} MB", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", nargs="?", default=str(Path(__file__).resolve().parent.parent / "data" / "test-media"))
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--rate-mbps", type=float, default=0)
    args = parser.parse_args()
    RangeHandler.rate_bps = args.rate_mbps * 1e6 / 8
    server = ThreadingHTTPServer(("127.0.0.1", args.port), partial(RangeHandler, directory=os.path.abspath(args.folder)))
    print(f"serving {args.folder} on http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
