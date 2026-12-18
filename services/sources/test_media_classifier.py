import base64
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
import wave

import media_classifier as media


class ClassifierTest(unittest.TestCase):
    def test_very_short_vertical_rule_and_missing_service(self):
        with patch.dict(os.environ, {"MEDIA_MODEL_BASE_URL": "", "MEDIA_MODEL_NAME": ""}):
            self.assertEqual(media.classify_media(None, width=360, height=640, duration=15), "竖屏极短视频")
            self.assertEqual(media.classify_media(None, width=360, height=640, duration=15.01), "")
            self.assertEqual(media.classify_media(None, width=None, height=100, duration=4), "")

    def test_visual_audio_and_orientation_evidence(self):
        verdict = dict(kind="live", confidence=.95, hasSpeech=True, visibleSpeaker=True, evidence="画中人物在说话")
        self.assertEqual(media._format(verdict, 1080, 1080), "真人口播")
        self.assertEqual(media._format({**verdict, "visibleSpeaker": False}, 1080, 1920), "")
        self.assertEqual(media._format({**verdict, "confidence": .6}, 1080, 1920), "")
        for width, height, expected in [(360, 640, "竖屏电子音"), (640, 360, "横屏电子音"), (400, 400, "")]:
            self.assertEqual(media._format({**verdict, "kind": "tts"}, width, height), expected)
        self.assertEqual(media._format({**verdict, "kind": "tts", "hasSpeech": False}, 360, 640), "")

    def test_destination_policy(self):
        for url in ("https://cdn.example/d.mp4", "http://x.googlevideo.com/f",
                    "file:///etc/passwd", "https://bilivideo.com.evil.invalid/f",
                    "https://user@bilivideo.com/f", "https://bilivideo.com:8123/f"):
            with self.assertRaises(ValueError):
                media._connection(url, local=False)
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, 1, 0, "", ("127.0.0.1", 443))]):
            with self.assertRaises(ValueError):
                media._connection("https://x.bilivideo.com/f", local=False)
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, 1, 0, "", ("8.8.8.8", 443))]):
            with self.assertRaises(ValueError):
                media._connection("https://public.example/v1/chat/completions", local=True)
            pool, _, host = media._connection("https://x.bilivideo.com/f", local=False)
            self.assertEqual((pool.host, pool.assert_hostname, host), ("8.8.8.8", "x.bilivideo.com", "x.bilivideo.com"))
            pool.close()

    def test_actual_frames_wav_and_local_request(self):
        binary = os.getenv("MEDIA_FFMPEG") or shutil.which("ffmpeg")
        if not binary:
            self.skipTest("real FFmpeg binary required")
        with tempfile.TemporaryDirectory(prefix="fixture-media-") as tmp:
            folder = Path(tmp)
            clip = folder / "fixture.mp4"
            subprocess.run([binary, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "7", "-c:v", "mpeg4",
                            "-c:a", "aac", str(clip)], check=True, timeout=20)
            parts = media._clip(clip, None, folder, binary)
        self.assertEqual(len(parts), 7)
        for image in parts[:-1]:
            data = base64.b64decode(image["image_url"]["url"].split(",", 1)[1])
            self.assertTrue(data.startswith(b"\xff\xd8"))
        with wave.open(io.BytesIO(base64.b64decode(parts[-1]["input_audio"]["data"]))) as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getnframes()), (16000, 1, 96000))
        captured = []

        class TestModel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                captured.append((self.path, self.headers.get("Authorization"),
                                 json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                result = {"choices": [{"message": {"content": json.dumps({"kind": "unknown"})}}]}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

        with HTTPServer(("127.0.0.1", 0), TestModel) as server:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}/v1"
            with patch.dict(os.environ, {"MEDIA_MODEL_API_KEY": "fixture-only"}):
                self.assertEqual(media._infer(parts, base, "fixture"), {"kind": "unknown"})
            thread.join(2)
        path, header, payload = captured[0]
        self.assertEqual((path, header), ("/v1/chat/completions", "Bearer fixture-only"))
        self.assertEqual(payload["messages"][0]["content"][1:], parts)


if __name__ == "__main__":
    unittest.main()
