"""Run the local M3-08.2 voice acceptance fixture from the repository root."""
import argparse
import asyncio
import json
import logging
import math
import os
import re
import shlex
import socket
import subprocess
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from threading import Thread
from time import monotonic, perf_counter, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import uvicorn
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from server.app import create_app
from server.database import connect
from server.deepseek import DeepSeek
from server.devices import require_device
from server.sherpa_asr import SherpaTranscriber
from server.voice import MAX_FRAMES
from tools.asr_samples.validate import normalize
from tools.tts_probe import SAMPLES, finalize_wave


SHORT_REPLY = SAMPLES["greeting"]
LONG_REPLY = SAMPLES["long"]
PACKAGE = "local.priestess.app"
SAMPLE_DIR = Path("data/m3-02-1/v1")
VOICE_DIR = Path("data/m3-02-3/voices")
CASE = re.compile(r"case=(\S+) sample=(\S+) at_ms=(\d+)")
STAMP = re.compile(r"(\w+) at_ms=(\d+) turn=(\d+)")


def adb(*args, timeout=40):
    return subprocess.run(["adb", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          check=True, timeout=timeout).stdout


def run_detached_instrumentation(args, log_path, timeout):
    # Disconnecting USB must not terminate the instrumentation session.
    prefix = f"/data/local/tmp/priestess-acceptance-{uuid4().hex}"
    result_path = f"{prefix}.txt"
    device_log = f"{prefix}.log"
    command = shlex.join(["am", "instrument", "-w", *args])
    script = (
        f"logcat -T 1 -v brief -s PriestessVoiceCases:I PriestessVoiceTiming:D PriestessWake:I >{device_log} 2>&1 & "
        f"collector=$!; {command} >{result_path} 2>&1; code=$?; "
        f"sleep 1; kill $collector; echo __EXIT__=$code >>{result_path}"
    )
    adb("shell", f"setsid sh -c {shlex.quote(script)} </dev/null >/dev/null 2>&1 &")
    deadline = monotonic() + timeout
    output = ""
    while monotonic() < deadline:
        try:
            output = adb("shell", f"test ! -f {result_path} || cat {result_path}", timeout=8)
            if "__EXIT__=" in output:
                break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        sleep(.5)
    raw = adb("shell", "cat", device_log)
    log_path.write_text(raw, encoding="utf-8")
    if "__EXIT__=" not in output:
        raise TimeoutError(f"Instrumentation did not finish. Device output remains at {result_path}")
    adb("shell", "rm", "-f", result_path, device_log)
    return output


class SetupCode(logging.Handler):
    def emit(self, record):
        if record.msg == "Priestess setup code: %s":
            self.code = record.args[0]


def make_app(database, asr, cloud=None):
    mode = "short"
    reply_ms = {}
    attempts = defaultdict(int)
    clients = set()
    short_audio = (VOICE_DIR / "Serena-greeting.wav").read_bytes()
    long_audio = (VOICE_DIR / "Serena-long.wav").read_bytes()

    def generate(turn):
        started = perf_counter()
        if cloud is None:
            reply = LONG_REPLY if mode == "long" else SHORT_REPLY
        else:
            reply = cloud[0](turn, mode)
        reply_ms[turn.message_id] = (perf_counter() - started) * 1000
        return reply

    async def synthesize(text):
        if cloud is not None:
            return await cloud[1](text)
        if mode == "synthesis-error":
            await asyncio.sleep(5)
        return long_audio if text == LONG_REPLY else short_audio

    app = create_app(database, generate, transcribe=asr, synthesize=synthesize,
                     synthesis_timeout=16 if cloud is not None else 1.2, messages_per_minute=200)

    @app.middleware("http")
    async def control(request, next_handler):
        nonlocal mode
        path = request.url.path
        if path.startswith("/__voice_acceptance/"):
            try:
                require_device(request)
            except HTTPException as error:
                return JSONResponse({"detail": error.detail}, status_code=error.status_code)
            mode = path.rsplit("/", 1)[1]
            return JSONResponse({})
        if path == "/api/voice/transcriptions" and request.method == "POST":
            clients.add(request.client.host)
            recording_id = request.query_params["recording_id"]
            attempts[recording_id] += 1
            if mode == "upload-error" and attempts[recording_id] == 1:
                return JSONResponse({"detail": "fixture upload interruption"}, status_code=503)
            if mode == "weak":
                await asyncio.sleep(.8)
        elif mode == "weak" and path.endswith("/synthesis/audio"):
            await asyncio.sleep(.8)
        return await next_handler(request)

    return app, reply_ms, attempts, clients


def cloud_engines(workspace, voice):
    model = "qwen-audio-3.1-tts-flash"
    endpoint = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
    deepseek = DeepSeek(api_key=os.environ["DEEPSEEK_API_KEY"], model="deepseek-flash",
                        persona_version="priestess-v2", timeout=15, max_tokens=256)
    key = os.environ["DASHSCOPE_API_KEY"]

    async def synthesize_live(text):
        async with httpx.AsyncClient(timeout=13) as client:
            response = await client.post(endpoint, headers={"Authorization": f"Bearer {key}"}, json={
                "model": model,
                "input": {"text": text, "voice": voice, "format": "wav", "sample_rate": 24000},
            })
            response.raise_for_status()
            url = urlsplit(response.json()["output"]["audio"]["url"])
            if (url.scheme not in {"http", "https"} or not (url.hostname or "").endswith(".aliyuncs.com")
                    or url.username is not None or url.password is not None):
                raise ValueError("Unexpected audio download URL")
            data = bytearray()
            async with client.stream("GET", url._replace(scheme="https").geturl()) as download:
                download.raise_for_status()
                async for chunk in download.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 2 * 1024 * 1024:
                        raise ValueError("Provider audio exceeds the application limit")
            return finalize_wave(bytes(data))[0]

    def generate_live(turn, group):
        if group == "short":
            return deepseek(replace(turn, text=f"{turn.text}\n请用 10 至 20 个汉字直接回答。"))
        instruction = "本轮需要详细回答。写四个短段，每段 26 至 30 个汉字，全文 104 至 120 个汉字。"
        text = replace(turn, text=f"{turn.text}\n{instruction}")
        messages = deepseek.messages(text)
        messages[0]["content"] += f"\n{instruction} 本轮的字数要求优先于通常的对话篇幅。"
        return deepseek.request(text, messages, monotonic() + deepseek.timeout, 1)

    return generate_live, synthesize_live


def read_cases(raw):
    cases = []
    for line in raw.splitlines():
        if match := CASE.search(line):
            name, sample, stamp = match.groups()
            cases.append({"case": name, "sample": sample, "case_begin_ms": int(stamp), "android": {}})
        elif cases and (match := STAMP.search(line)):
            event, stamp, turn = match.groups()
            cases[-1]["android"].setdefault(event, []).append({"at_ms": int(stamp), "turn": int(turn)})
    return cases


def evidence(database, cases, reply_ms, attempts, peer_history):
    with connect(database) as conn:
        turns = [dict(row) for row in conn.execute(
            """SELECT v.id, v.recording_id, v.transcript, v.transcription_ms, v.message_id, v.status,
                      s.status AS synthesis_status, s.failure_code AS synthesis_failure, s.synthesis_ms,
                      s.assistant_message_id, a.body AS reply_text
               FROM voice_turns v LEFT JOIN synthesis_jobs s ON s.voice_turn_id=v.id
               LEFT JOIN messages a ON a.id=s.assistant_message_id ORDER BY v.id"""
        )]
    by_id = {turn["id"]: turn for turn in turns}
    matches = set()
    manifest = json.loads(Path("tools/asr_samples/m3-02-v1.json").read_text(encoding="utf-8"))
    references = {row["id"]: row["reference"] for row in manifest["samples"]}
    for case in cases:
        name = case["case"]
        marks = case["android"]
        if name in {"suite-start", "gesture-cancel", "wake-lock"} or name.startswith("wake-lock-"):
            assert not marks.get("upload_begin") and not marks.get("playback_start"), case
            continue
        released, = marks["capture_end"]
        accepted, = marks["upload_end"]
        turn_id = accepted["turn"]
        assert not turn_id in matches
        matches.add(turn_id)
        turn = by_id[turn_id]
        assert turn["status"] == "completed"
        assert turn["message_id"] in peer_history and turn["assistant_message_id"] in peer_history
        case["turn"] = turn_id
        case["transcript"] = turn["transcript"]
        case["reply_han_chars"] = len(re.findall(r"[\u3400-\u9fff]", turn["reply_text"] or ""))
        case["exact_normalized_transcript"] = (
            normalize(case["transcript"]) == normalize(references[case["sample"]])
        )
        case["upload_attempts"] = attempts[turn["recording_id"]]
        if name == "upload-retry":
            assert case["upload_attempts"] == 2
        case["synthesis_status"] = turn["synthesis_status"]
        measure = {
            "release_to_upload_ms": marks["upload_begin"][0]["at_ms"] - released["at_ms"],
            "accepted_upload_attempt_ms": accepted["at_ms"] - marks["upload_begin"][-1]["at_ms"],
            "transcription_ms": turn["transcription_ms"],
            "reply_ms": round(reply_ms[turn["message_id"]], 3) if reply_ms is not None else None,
            "synthesis_ms": turn["synthesis_ms"],
        }
        if name == "synthesis-timeout":
            assert turn["synthesis_failure"] == "synthesis_timeout" and not marks.get("playback_start")
        else:
            started, = marks["playback_start"]
            downloaded, = marks["download_end"]
            download_started, = marks["download_begin"]
            assert all(stamp["turn"] == turn_id for stamp in (started, downloaded, download_started))
            assert turn["synthesis_status"] == "ready"
            measure.update({
                "download_ms": downloaded["at_ms"] - download_started["at_ms"],
                "player_prepare_ms": started["at_ms"] - downloaded["at_ms"],
                "release_to_playback_ms": started["at_ms"] - released["at_ms"],
                "upload_ack_to_download_ms": download_started["at_ms"] - accepted["at_ms"],
            })
        case["measure_ms"] = measure
    assert matches == set(by_id)
    return cases


def p95(timings):
    return sorted(timings)[math.ceil(.95 * len(timings)) - 1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--group", choices=("short", "long"))
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--skip-lock", action="store_true")
    parser.add_argument("--lock-only", action="store_true")
    parser.add_argument("--cloud-workspace")
    parser.add_argument("--cloud-voice")
    args = parser.parse_args()
    if args.rounds < 0:
        parser.error("--rounds must be nonnegative")
    cloud = None
    if args.cloud_workspace is not None or args.cloud_voice is not None:
        if (not args.cloud_workspace or not re.fullmatch(r"[a-z0-9-]+", args.cloud_workspace)
                or not args.cloud_voice or not args.baseline_only or args.lock_only or not 1 <= args.rounds <= 20):
            parser.error("Cloud trials require a Beijing workspace, voice, --baseline-only and 1–20 rounds per group")
        cloud = cloud_engines(args.cloud_workspace, args.cloud_voice)
    local_env = Path("data/m3-02-2/run-venv/Lib/site-packages").resolve()
    if local_env.is_dir():
        sys.path.append(str(local_env))
    run = Path("data/m3-08-2") / f"run-{uuid4().hex[:8]}"
    run.mkdir(parents=True)
    print(f"Evidence directory: {run}", flush=True)
    database = run / "voice.sqlite3"
    asr = SherpaTranscriber(Path("data/m3-02-2/sherpa").resolve(), max_pcm_bytes=MAX_FRAMES * 2)
    capture = SetupCode()
    logger = logging.getLogger("uvicorn.error")
    logger.addHandler(capture)
    logger.setLevel(logging.INFO)
    samples = {name: SAMPLE_DIR / f"{name}.wav" for name in ("short-01", "short-02", "long-01")}
    samples["wake"] = Path("data/m3-06-2/wake-1.wav")
    inst = PACKAGE + ".test/androidx.test.runner.AndroidJUnitRunner"

    with socket.socket() as listener:
        listener.bind((args.host, 0))
        listener.listen()
        port = listener.getsockname()[1]
        url = f"http://{args.host}:{port}"
        asr.start()
        app, reply_ms, attempts, clients = make_app(database, asr, cloud)
        runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        thread = Thread(target=runner.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if runner.started:
                    break
                sleep(.05)
            assert runner.started
            with httpx.Client(base_url=url, trust_env=False) as admin:
                admin.post("/api/setup", json={"code": capture.code, "name": "M3-08.2 history peer"}).raise_for_status()
                conversation_id = admin.post("/api/conversations/default").raise_for_status().json()["conversation_id"]
                code = admin.post("/api/pairing-codes").raise_for_status().json()["code"]
                adb("install", "-r", "android/app/build/outputs/apk/debug/app-debug.apk")
                adb("install", "-r", "android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk")
                adb("shell", f"run-as {PACKAGE} mkdir -p files/voice-acceptance")
                for name, source in samples.items():
                    phone = f"/data/local/tmp/priestess-m3082-{name}.wav"
                    adb("push", str(source), phone)
                    adb("shell", f"cat {phone} | run-as {PACKAGE} tee files/voice-acceptance/{name}.wav >/dev/null")
                    adb("shell", "rm", "-f", phone)
                if args.host == "127.0.0.1":
                    adb("reverse", f"tcp:{port}", f"tcp:{port}")
                try:
                    flags = ["-e", "voiceAcceptanceBaselineOnly", "true"] if args.baseline_only else []
                    if args.skip_lock:
                        flags += ["-e", "voiceAcceptanceSkipLock", "true"]
                    if args.lock_only:
                        flags += ["-e", "voiceAcceptanceLockOnly", "true"]
                    if args.group:
                        flags += ["-e", "voiceAcceptanceGroup", args.group]
                    log_path = run / "logcat.txt"
                    instrument_args = (
                        "-e", "class", PACKAGE + ".VoiceAcceptanceTest", "-e", "voiceAcceptanceServer", url,
                        "-e", "voiceAcceptanceCode", code, "-e", "voiceAcceptanceRounds", str(args.rounds), *flags, inst,
                    )
                    output = run_detached_instrumentation(instrument_args, log_path, 190 if args.lock_only else 1000)
                    (run / "instrumentation.txt").write_text(output, encoding="utf-8")
                    measured = {"reply_ms": reply_ms, "upload_attempts": dict(attempts)}
                    (run / "server-timings.json").write_text(json.dumps(measured, indent=2), encoding="utf-8")
                    print(output, flush=True)
                    assert "OK (1 test)" in output
                finally:
                    if args.host == "127.0.0.1":
                        adb("reverse", "--remove", f"tcp:{port}")
                other_history = admin.get(f"/api/conversations/{conversation_id}/history").raise_for_status().json()
                history_ids = {row["message_id"] for row in other_history["messages"]}
            cases = read_cases(log_path.read_text(encoding="utf-8", errors="replace"))
            first = max(i for i, case in enumerate(cases) if case["case"] == "suite-start")
            cases = evidence(database, cases[first:], reply_ms, attempts, history_ids)
            groups = {}
            for group in ((args.group,) if args.group else ("short", "long")):
                rows = [case for case in cases if case["case"].startswith(group + "-")]
                assert len(rows) == (0 if args.lock_only else args.rounds)
                if not rows:
                    continue
                groups[group] = {
                    "count": len(rows),
                    "p95_ms": {name: p95([case["measure_ms"][name] for case in rows])
                               for name in rows[0]["measure_ms"]},
                    "exact_transcripts": sum(case["exact_normalized_transcript"] for case in rows),
                    "within_reply_length": sum(
                        (1 <= case["reply_han_chars"] <= 25 if group == "short"
                         else 80 <= case["reply_han_chars"] <= 120) for case in rows
                    ),
                }
            device = adb("shell", "getprop", "ro.product.model").strip()
            summary = {"transport": "wifi" if args.host != "127.0.0.1" else "adb-reverse",
                       "device": device, "client_addresses": sorted(clients), "input_manifest": "m3-02-v1",
                       "asr": "SenseVoiceSmall INT8, sherpa-onnx CPU (4 threads)",
                       "reply": "deepseek-flash / priestess-v2" if cloud else "fixed M3-02.3 text",
                       "synthesis": ("qwen-audio-3.1-tts-flash / " + args.cloud_voice
                                     if cloud else "cached Serena WAV from M3-02.3"),
                       "groups": groups, "cases": cases}
            (run / "evidence.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"device": device, "groups": groups}, indent=2), flush=True)
        finally:
            runner.should_exit = True
            thread.join(10)
            asr.close()


if __name__ == "__main__":
    main()
