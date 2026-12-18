"""Classify authorized direct media with FFmpeg and a separately configured local audio/vision model."""

import base64
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
from urllib.parse import urljoin, urlsplit

import urllib3

CDNS = ("douyinvod.com", "douyin.com", "douyincdn.com", "amemv.com", "bytecdn.cn",
        "bilivideo.com", "bilivideo.cn", "googlevideo.com", "tiktokcdn.com", "tiktokcdn-us.com")
LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in
                       ("127.0.0.0/8", "10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12", "::1/128", "fc00::/7"))
MAX_MEDIA = 32 * 1024 * 1024
CLIP_SECONDS = 6


def _number(value):
    try:
        if isinstance(value, bool):
            return 0
        n = float(value)
        return n if math.isfinite(n) and n > 0 else 0
    except (TypeError, ValueError):
        return 0


def _addresses(host, port, local):
    ips = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    if not ips:
        raise ValueError("unresolved host")
    for ip in ips:
        if local:
            if not any(ip in network for network in LOCAL_NETWORKS):
                raise ValueError("model endpoint must resolve to a private service")
        elif not ip.is_global or ip.is_multicast:
            raise ValueError("non-public media address")
    return sorted(ips, key=lambda ip: (ip.version, str(ip)))


def _connection(url, *, local):
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.fragment or parsed.scheme not in (("https", "http") if local else ("https",))):
        raise ValueError("unsupported endpoint")
    host = parsed.hostname.rstrip(".").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not local:
        extra = os.getenv("MEDIA_CDN_HOSTS", "").split(",")
        domains = [d.strip().lstrip(".").lower() for d in (*CDNS, *extra) if d.strip()]
        if port != 443 or not any(host == d or host.endswith("." + d) for d in domains):
            raise ValueError("unapproved CDN")
    address = str(_addresses(host, port, local)[0])
    # Pin the checked address while preserving TLS SNI and certificate checks for the original host.
    if parsed.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(address, port, server_hostname=host, assert_hostname=host)
    else:
        pool = urllib3.HTTPConnectionPool(address, port)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    return pool, target, parsed.netloc


def _download(url, path, deadline, remaining):
    for _ in range(4):
        budget = deadline - time.monotonic()
        if budget <= 0 or remaining <= 0:
            raise ValueError("media budget exceeded")
        pool, target, host = _connection(url, local=False)
        with pool:
            response = pool.urlopen("GET", target, headers={"Host": host, "Accept-Encoding": "identity"},
                                    timeout=urllib3.Timeout(total=budget, connect=min(4, budget), read=min(4, budget)), retries=False,
                                    redirect=False, preload_content=False)
            with response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status != 200 or int(response.headers.get("Content-Length", 0)) > remaining:
                    raise ValueError("unavailable or oversized media")
                with path.open("wb") as out:
                    size = 0
                    while chunk := response.read1(64 * 1024, decode_content=False):
                        size += len(chunk)
                        if size > remaining or time.monotonic() > deadline:
                            raise ValueError("media budget exceeded")
                        out.write(chunk)
                return size
    raise ValueError("too many redirects")


def _input(path):
    with path.open("rb") as file:
        header = file.read(16)
    if header[4:8] in (b"ftyp", b"moov", b"styp", b"free"):
        fmt = "mov"
    elif header.startswith(bytes.fromhex("1a45dfa3")):
        fmt = "matroska"
    else:
        raise ValueError("requires direct ISO BMFF or WebM media")
    return ["-protocol_whitelist", "file", "-f", fmt, "-i", str(path)]


def _clip(path, audio_path, directory, executable="ffmpeg"):
    audio_stream = "0:a:0"
    inputs = _input(path)
    if audio_path is not None:
        inputs.extend(_input(audio_path))
        audio_stream = "1:a:0"
    # All inputs are bounded local files; demuxer selection excludes playlists and remote protocols.
    command = [executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-max_alloc", "134217728",
               "-threads", "1", *inputs, "-map", "0:v:0", "-t", str(CLIP_SECONDS),
               "-vf", "fps=1,scale=480:480:force_original_aspect_ratio=decrease", "-frames:v", "6",
               "-q:v", "5", str(directory / "frame-%02d.jpg"),
               "-map", audio_stream, "-t", str(CLIP_SECONDS), "-ac", "1", "-ar", "16000",
               "-c:a", "pcm_s16le", str(directory / "audio.wav")]
    subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12, check=True)
    frames = sorted(directory.glob("frame-*.jpg"))
    wav = directory / "audio.wav"
    if len(frames) < 2 or not 1000 <= wav.stat().st_size <= 210_000 or any(f.stat().st_size > 250_000 for f in frames):
        raise ValueError("insufficient observations")
    def encode(p):
        return base64.b64encode(p.read_bytes()).decode("ascii")
    return ([{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encode(f)}} for f in frames]
            + [{"type": "input_audio", "input_audio": {"data": encode(wav), "format": "wav"}}])


def _openai_root(base):
    clean = base.rstrip("/")
    if re.search(r"/(?:v\d+(?:alpha\d*|beta\d*)?|openai)$", clean, re.I):
        return clean
    return clean + "/v1"


def _infer(parts, base, model):
    url = _openai_root(base) + "/chat/completions"
    pool, target, host = _connection(url, local=True)
    instruction = (
        "依据同一视频开头的连续抽帧和原始声音分类。live 表示画面中真人向镜头讲话且声画对应；"
        "tts 表示能从清晰的人声音轨判断为合成配音。仅看到人脸、字幕、听到音乐或旁白不充分。"
        "无语音、真人和电子音混杂、声画不清楚或难以判断均选 unknown。"
        "输出 JSON，仅含 kind (live/tts/unknown)、confidence (0到1)、hasSpeech (布尔值)、"
        "visibleSpeaker (布尔值)、evidence（简述所见所闻）。"
    )
    payload = {"model": model, "temperature": 0, "max_tokens": 512, "response_format": {"type": "json_object"},
               "messages": [{"role": "user", "content": [{"type": "text", "text": instruction}, *parts]}]}
    headers = {"Host": host, "Content-Type": "application/json"}
    if key := os.getenv("MEDIA_MODEL_API_KEY"):
        headers["Authorization"] = "Bearer " + key
    with pool:
        response = pool.urlopen("POST", target, body=json.dumps(payload).encode(), headers=headers,
                                timeout=urllib3.Timeout(connect=4, read=35), retries=False, redirect=False,
                                preload_content=False)
        with response:
            body = response.read(32769)
            if response.status != 200 or len(body) > 32768:
                raise ValueError("model unavailable")
    content = json.loads(body)["choices"][0]["message"]["content"]
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        raise ValueError("invalid model content")
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", content)
    if "</think>" in cleaned:
        cleaned = cleaned.rsplit("</think>", 1)[-1]
    cleaned = cleaned.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start:end + 1]
    return json.loads(cleaned)


def _format(verdict, width, height):
    if (not isinstance(verdict, dict) or verdict.get("hasSpeech") is not True
            or not .9 <= _number(verdict.get("confidence")) <= 1
            or not isinstance(verdict.get("evidence"), str) or not verdict["evidence"].strip()):
        return ""
    if verdict.get("kind") == "live" and verdict.get("visibleSpeaker") is True:
        return "真人口播"
    if verdict.get("kind") == "tts" and min(width, height) > 0 and width != height:
        return "竖屏电子音" if height > width else "横屏电子音"
    return ""


def classify_media(media_url, *, width=0, height=0, duration=0, audio_url=None):
    """Return a supported Chinese format or an empty string when evidence is insufficient."""
    width, height, seconds = map(_number, (width, height, duration))
    if 0 < width < height and 0 < seconds <= 15:
        return "竖屏极短视频"
    base, model = os.getenv("MEDIA_MODEL_BASE_URL", "").strip(), os.getenv("MEDIA_MODEL_NAME", "").strip()
    if not media_url or not base or not model:
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="research-clip-") as tmp:
            directory = Path(tmp)
            video, audio = directory / "video", directory / "audio"
            deadline = time.monotonic() + 15
            used = _download(media_url, video, deadline, MAX_MEDIA)
            if audio_url:
                _download(audio_url, audio, deadline, MAX_MEDIA - used)
            parts = _clip(video, audio if audio_url else None, directory, os.getenv("MEDIA_FFMPEG", "ffmpeg"))
        return _format(_infer(parts, base, model), width, height)
    except (OSError, ValueError, KeyError, TypeError, IndexError, urllib3.exceptions.HTTPError, subprocess.SubprocessError):
        return ""
