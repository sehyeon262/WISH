"""Run once per AI source tree. Only the local fake transcription server receives bytes."""
import argparse
import io
import json
import logging
import math
import os
import statistics
import struct
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def tone():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        stream.writeframes(b"".join(
            struct.pack("<h", int(1000 * math.sin(2 * math.pi * 440 * i / 16000)))
            for i in range(4000)
        ))
    return buf.getvalue()


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/audio/transcriptions":
            return self.send_error(404)
        mode = self.server.mode
        length = int(self.headers["Content-Length"])
        self.rfile.read(length)
        self.server.calls.append(length)
        payload = b'{"text":"fixture"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            # Each gap is shorter than the per-read timeout. The complete reply takes 640 ms.
            if mode == "trickle":
                for value in payload[:8]:
                    self.wfile.write(bytes([value]))
                    self.wfile.flush()
                    time.sleep(0.08)
                payload = payload[8:]
            self.wfile.write(payload)
        except OSError:
            pass  # A deadline can close the connection before the last chunk.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai", type=Path, required=True, help="target ai/ directory")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.ai.resolve()
    sys.path.insert(0, str(root))
    os.environ.update(GMS_KEY="local-only", NO_PROXY="*", no_proxy="*",
                      GMS_OPENAI_BASE_URL="http://127.0.0.1:1/v1", WHISPER_PROMPT="test")
    logging.disable(logging.CRITICAL)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1 import dialogue
    from app.services.dialogue import stt_service as stt

    if not all(Path(m.__file__).resolve().is_relative_to(root) for m in (dialogue, stt)):
        raise RuntimeError("Wrong source directory")
    app = FastAPI()
    app.include_router(dialogue.router, prefix="/api/v1")
    records = []
    sound = tone()
    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as server, TestClient(app) as client:
        stt.GMS_OPENAI_BASE_URL = f"http://127.0.0.1:{server.server_port}/v1"
        server.calls = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def probe(mode, data):
            server.mode = mode
            previous = len(server.calls)
            # Compress the 30s policy for the slow upstream experiment only.
            stt.WHISPER_TIMEOUT = 0.3 if mode == "trickle" else 30
            started = time.perf_counter()
            response = client.post("/api/v1/dialogue/transcribe",
                                   files={"file": ("probe.wav", data, "audio/wav")})
            elapsed = (time.perf_counter() - started) * 1000
            body = response.json()
            return dict(case=mode, bytes=len(data), status=response.status_code,
                        fallback=body.get("is_fallback"), text=body.get("text"),
                        calls=len(server.calls) - previous,
                        sent_bytes=sum(server.calls[previous:]), ms=round(elapsed, 2))

        try:
            if probe("warmup", sound)["text"] != "fixture":
                raise RuntimeError("The local server was not reached")
            for mode, data in [("tone", sound), ("empty", b""), ("limit", b"x" * 5242880),
                               ("oversize", b"x" * 5242881)]:
                records.append(probe(mode, data))
            for _ in range(7):
                records.append(probe("trickle", sound))
        finally:
            server.shutdown()
            thread.join()
    slow = [row for row in records if row["case"] == "trickle"]
    report = dict(timeout_ms=300, chunk_gap_ms=80, gaps=8,
                  slow_median_ms=statistics.median(row["ms"] for row in slow),
                  slow_fallbacks=sum(row["fallback"] is True for row in slow),
                  records=records)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(report["slow_median_ms"], report["slow_fallbacks"],
          [(row["case"], row["status"], row["calls"]) for row in records[:4]])


if __name__ == "__main__":
    main()
