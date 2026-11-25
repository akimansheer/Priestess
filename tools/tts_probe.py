"""Generate comparable Qwen3-TTS-Flash clips and measure complete WAV readiness."""

import argparse
import json
import os
import re
import struct
import time
import wave
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


MODEL = "qwen3-tts-flash"
ENDPOINTS = {
    "beijing": "https://dashscope.aliyuncs.com",
    "singapore": "https://dashscope-intl.aliyuncs.com",
}
SAMPLES = {
    "greeting": "你好。今天想先聊点什么？",
    "names": "星禾，我是普瑞赛斯。你叫我了吗？",
    "command": "好，我已经在书房电脑上出现了。客厅屏幕保持原样。",
    "long": "我先把刚才的内容整理一下。打开应用后，检查手机和电脑是否加入同一个网络。然后在手机上发送一条简短消息，确认电脑也能看到。最后，回到手机点一下播放，听完之后告诉我哪一步需要再说明。",
}


def remaining(deadline):
    seconds = deadline - time.perf_counter()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def finalize_wave(data):
    # DashScope can put streaming length placeholders in its complete PCM download.
    # Only repair the observed placeholder pair in a canonical 44-byte PCM header.
    if (len(data) >= 44 and data[:4] == b"RIFF" and data[8:16] == b"WAVEfmt "
            and data[36:40] == b"data"
            and struct.unpack_from("<I", data, 4)[0] == 0x7FFFFFBF
            and struct.unpack_from("<I", data, 40)[0] == 0x7FFFFF9B):
        if struct.unpack_from("<IH", data, 16) != (16, 1):
            raise ValueError("Expected a canonical PCM format chunk")
        block_align = struct.unpack_from("<H", data, 32)[0]
        if not block_align or (len(data) - 44) % block_align:
            raise ValueError("Incomplete PCM frame")
        header = bytearray(data[:44])
        struct.pack_into("<I", header, 4, len(data) - 8)
        struct.pack_into("<I", header, 40, len(data) - 44)
        return bytes(header) + data[44:], True
    return data, False


def synthesize(host, key, voice, text, timeout):
    started = time.perf_counter()
    deadline = started + timeout
    payload = {"model": MODEL, "input": {"text": text, "voice": voice, "language_type": "Chinese"}}
    request = Request(
        host + "/api/v1/services/aigc/multimodal-generation/generation",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=remaining(deadline)) as response:
        result = json.load(response)
    response_ms = (time.perf_counter() - started) * 1000
    audio_url = result.get("output", {}).get("audio", {}).get("url", "")
    url = urlsplit(audio_url)
    if url.scheme not in {"http", "https"} or not (url.hostname or "").endswith(".aliyuncs.com"):
        raise ValueError("Provider did not return an Alibaba Cloud audio URL")
    with urlopen(url._replace(scheme="https").geturl(), timeout=remaining(deadline)) as audio:
        data = audio.read(8 * 1024 * 1024 + 1)
    remaining(deadline)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("WAV exceeds probe size limit")
    data, header_repaired = finalize_wave(data)
    with wave.open(BytesIO(data), "rb") as wav:
        frames = wav.getnframes()
        if frames == 0 or len(wav.readframes(frames)) != frames * wav.getnchannels() * wav.getsampwidth():
            raise ValueError("Incomplete WAV payload")
        details = {"channels": wav.getnchannels(), "sample_rate_hz": wav.getframerate(),
                   "bits": wav.getsampwidth() * 8, "duration_s": frames / wav.getframerate()}
    return data, {"response_ms": response_ms, "ready_ms": (time.perf_counter() - started) * 1000,
                  "bytes": len(data), "header_repaired": header_repaired, **details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--region", choices=ENDPOINTS, default="beijing")
    parser.add_argument("--voices", nargs="+", choices=["Serena", "Cherry"], default=["Serena", "Cherry"])
    parser.add_argument("--samples", nargs="+", choices=SAMPLES, default=list(SAMPLES))
    parser.add_argument("--timeout", type=float, default=20)
    args = parser.parse_args()
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        parser.error("Set DASHSCOPE_API_KEY in the environment")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    for sample in args.samples:
        for voice in args.voices:
            row = {"sample": sample, "voice": voice, "text": SAMPLES[sample]}
            try:
                data, stats = synthesize(ENDPOINTS[args.region], key, voice, SAMPLES[sample], args.timeout)
                filename = f"{voice}-{sample}.wav"
                (args.output / filename).write_bytes(data)
                row.update(file=filename, **stats)
            except HTTPError as error:
                row["error"] = f"HTTP {error.code}"
                try:
                    code = json.loads(error.read()).get("code", "")
                    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", code):
                        row["provider_code"] = code
                except (OSError, ValueError):
                    pass
            except URLError as error:
                row["error"] = "timeout" if isinstance(error.reason, TimeoutError) else type(error.reason).__name__
            except (OSError, ValueError, wave.Error) as error:
                row["error"] = "timeout" if isinstance(error, TimeoutError) else type(error).__name__
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if row.get("error") in {"HTTP 401", "HTTP 403"}:
                break
        if row.get("error") in {"HTTP 401", "HTTP 403"}:
            break
    report = {"model": MODEL, "region": args.region, "timeout_s": args.timeout, "results": rows}
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(any("error" in row for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
