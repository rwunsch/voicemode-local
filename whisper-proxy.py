#!/usr/bin/env python3
"""
Whisper OpenAI-Compatible Proxy

Translates OpenAI's /v1/audio/transcriptions endpoint to the
onerahmet/openai-whisper-asr-webservice /asr endpoint.

VoiceMode expects:  POST /v1/audio/transcriptions  (field: "file")
Whisper service:    POST /asr                       (field: "audio_file")

Usage:
    python3 whisper-proxy.py [--port 2022] [--whisper-url http://127.0.0.1:9000]
"""

import argparse
import io
import itertools
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import urllib.request
import urllib.error
import re


class WhisperProxyHandler(BaseHTTPRequestHandler):

    whisper_url = "http://127.0.0.1:9000"

    # Per-request tracing. The ~61s STT stalls (60s client timeout + a retry
    # that succeeds in ~1s) leave no trace anywhere else: the proxy's own
    # upstream timeout is 30s, so a stalled attempt that actually reached
    # _proxy_transcription could not have taken 60s. Tracing each phase tells
    # us whether the hung attempt ever arrived at all, and if it did, which
    # phase swallowed it.
    _seq = itertools.count(1)

    def _trace(self, phase, rid, **kw):
        extra = " ".join(f"{k}={v}" for k, v in kw.items())
        print(
            f"[whisper-proxy] {time.strftime('%H:%M:%S')}."
            f"{int(time.time() * 1000) % 1000:03d} #{rid} {phase} {extra}",
            flush=True,
        )

    # Backend probe for /health: short timeout, result cached so a burst of
    # health checks costs one backend request.
    PROBE_TIMEOUT = 1.5
    PROBE_TTL = 2.0
    _probe_lock = threading.Lock()
    _probe_at = 0.0
    _probe_ok = False

    @classmethod
    def _backend_up(cls):
        with cls._probe_lock:
            now = time.monotonic()
            if cls._probe_at and now - cls._probe_at < cls.PROBE_TTL:
                return cls._probe_ok
            try:
                urllib.request.urlopen(cls.whisper_url, timeout=cls.PROBE_TIMEOUT).close()
                ok = True
            except urllib.error.HTTPError:
                ok = True   # an HTTP error status still means something answered
            except Exception:
                ok = False
            cls._probe_ok, cls._probe_at = ok, time.monotonic()
            return ok

    def do_POST(self):
        if self.path == "/v1/audio/transcriptions":
            self._proxy_transcription()
        else:
            self.send_error(404, "Not Found")

    def do_GET(self):
        if self.path == "/health":
            # Report the BACKEND, not just this process: a proxy whose backend is
            # dead answers every transcription with 502, so "200" must mean the
            # whole path works (2026-11-17: this answered 200 over a dead backend
            # and hid the configured engine for hours).
            if self._backend_up():
                status = 200
                payload = {"status": "ok", "engine": "whisper-proxy", "backend": "ok"}
            else:
                status = 503
                payload = {"status": "backend_unreachable", "backend": self.whisper_url}
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/v1/models":
            response = json.dumps({
                "object": "list",
                "data": [
                    {
                        "id": "whisper-1",
                        "object": "model",
                        "created": 1700000000,
                        "owned_by": "local",
                    }
                ],
            })
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response.encode())
        else:
            self.send_error(404, "Not Found")

    def _proxy_transcription(self):
        rid = next(self._seq)
        t0 = time.perf_counter()
        content_type = self.headers.get("Content-Type", "")
        content_length = int(self.headers.get("Content-Length", 0))
        self._trace("ACCEPT", rid, bytes=content_length,
                    peer=self.client_address[1], threads=threading.active_count())
        body = self.rfile.read(content_length)
        self._trace("BODY", rid, ms=f"{(time.perf_counter() - t0) * 1000:.0f}")

        # Parse multipart form data to extract the file
        boundary = self._extract_boundary(content_type)
        if not boundary:
            self.send_error(400, "Missing multipart boundary")
            return

        file_data, file_name, fields = self._parse_multipart(body, boundary)
        if not file_data:
            self.send_error(400, "No audio file found in request")
            return

        # Build new multipart request for /asr endpoint
        new_boundary = b"----ProxyBoundary1234567890"
        new_body = self._build_multipart(
            new_boundary, file_data, file_name,
            language=fields.get("language"),
        )

        # Forward to whisper service (output=txt for plain text)
        url = f"{self.whisper_url}/asr?output=txt"
        language = fields.get("language", "")
        # Filter out "auto" — the whisper ASR backend doesn't support it
        # and returns 500. Omitting the param lets whisper auto-detect.
        if language and language != "auto":
            url += f"&language={language}"

        req = urllib.request.Request(
            url,
            data=new_body,
            headers={"Content-Type": f"multipart/form-data; boundary={new_boundary.decode()}"},
            method="POST",
        )

        t_up = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                result_text = resp.read().decode().strip()
        except urllib.error.URLError as e:
            self._trace("UPSTREAM_ERR", rid,
                        ms=f"{(time.perf_counter() - t_up) * 1000:.0f}", err=e)
            self.send_error(502, f"Whisper service error: {e}")
            return
        self._trace("UPSTREAM_OK", rid,
                    ms=f"{(time.perf_counter() - t_up) * 1000:.0f}",
                    chars=len(result_text))

        # Return response in the requested format
        response_format = fields.get("response_format", "json")
        if response_format == "text":
            response = result_text
            content_type = "text/plain"
        else:
            response = json.dumps({"text": result_text})
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response.encode())
        self._trace("DONE", rid, ms=f"{(time.perf_counter() - t0) * 1000:.0f}")

    def _extract_boundary(self, content_type):
        match = re.search(r"boundary=(.+)", content_type)
        if match:
            return match.group(1).strip().encode()
        return None

    def _parse_multipart(self, body, boundary):
        file_data = None
        file_name = "audio.wav"
        fields = {}

        parts = body.split(b"--" + boundary)
        for part in parts:
            if b"Content-Disposition" not in part:
                continue

            header_end = part.find(b"\r\n\r\n")
            if header_end == -1:
                continue

            header = part[:header_end].decode(errors="replace")
            data = part[header_end + 4:]
            # Strip trailing \r\n
            if data.endswith(b"\r\n"):
                data = data[:-2]

            name_match = re.search(r'name="([^"]+)"', header)
            if not name_match:
                continue
            name = name_match.group(1)

            if name == "file":
                file_data = data
                fn_match = re.search(r'filename="([^"]+)"', header)
                if fn_match:
                    file_name = fn_match.group(1)
            else:
                fields[name] = data.decode(errors="replace")

        return file_data, file_name, fields

    def _build_multipart(self, boundary, file_data, file_name, language=None):
        body = io.BytesIO()
        body.write(b"--" + boundary + b"\r\n")
        body.write(
            f'Content-Disposition: form-data; name="audio_file"; filename="{file_name}"\r\n'.encode()
        )
        body.write(b"Content-Type: application/octet-stream\r\n\r\n")
        body.write(file_data)
        body.write(b"\r\n")
        body.write(b"--" + boundary + b"--\r\n")
        return body.getvalue()

    def log_message(self, format, *args):
        # The whole line (request, status, size), control characters replaced.
        line = "".join(c if c.isprintable() else "?" for c in format % args)
        print(f"[whisper-proxy] {line}", flush=True)

    def log_error(self, format, *args):
        # send_error's message can quote an exception or a tool's output, which may hold the
        # words spoken or heard: log its code only.
        if args and isinstance(args[0], int):
            self.log_message("code %d", args[0])
        else:
            self.log_message(format, *args)


def read_config_value(key, default=""):
    """KEY=value from the voicemode-local config, read as voicemode-switch's
    vm_read_config does: the last non-empty KEY= line wins. The path comes from
    VOICEMODE_LOCAL_CONFIG (tests), default ~/.voicemode-local/config."""
    path = os.environ.get("VOICEMODE_LOCAL_CONFIG") or os.path.expanduser("~/.voicemode-local/config")
    value = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.rstrip("\r\n")
                if line.startswith(key + "="):
                    value = line[len(key) + 1:] or value
    except OSError:
        pass
    return value or default


def main():
    parser = argparse.ArgumentParser(description="Whisper OpenAI-compatible proxy")
    parser.add_argument("--port", type=int, default=2022, help="Port to listen on (default: 2022)")
    # Bind 0.0.0.0 so the proxy is reachable from Windows via localhost under WSL
    # NAT + localhostForwarding (a 127.0.0.1 bind is only reachable inside WSL).
    parser.add_argument("--host", default="0.0.0.0", help="Address to bind (default: 0.0.0.0)")
    parser.add_argument(
        "--whisper-url",
        default="http://127.0.0.1:9000",
        help="Upstream whisper service URL (default: http://127.0.0.1:9000)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Serve even when STT_ENGINE=faster-whisper (default: exit 0 and leave port 2022 to the native engine)",
    )
    args = parser.parse_args()

    # The ~/.bashrc autostart starts this proxy whenever nothing listens on 2022.
    # With the native engine configured that took the port from it (2026-11-17),
    # so stand down and let `voicemode-switch ensure` start the engine.
    if not args.force and read_config_value("STT_ENGINE", "docker") == "faster-whisper":
        print("STT_ENGINE=faster-whisper: not starting the Docker proxy; run voicemode-switch ensure",
              file=sys.stderr)
        return 0

    WhisperProxyHandler.whisper_url = args.whisper_url
    # ThreadingHTTPServer, not HTTPServer: the proxies are shared by every
    # concurrent voice-mode process on this machine. A single-threaded
    # server serialises them, so one session's STT/TTS stalls everyone
    # else's — observed as multi-second freezes with several sessions open.
    server = ThreadingHTTPServer((args.host, args.port), WhisperProxyHandler)
    print(f"[whisper-proxy] Listening on http://{args.host}:{args.port}")
    print(f"[whisper-proxy] Forwarding to {args.whisper_url}/asr")
    print(f"[whisper-proxy] OpenAI endpoint: POST /v1/audio/transcriptions")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[whisper-proxy] Shutting down")
        server.server_close()


if __name__ == "__main__":
    main()
