"""Run one SenseVoiceSmall CPU candidate against the frozen M3 corpus."""

import argparse
import json
import math
import platform
import re
import statistics
import threading
import time
import wave
from importlib.metadata import version
from pathlib import Path

import numpy as np
import psutil

from validate import normalize, validate


def edit_distance(reference: str, hypothesis: str) -> int:
    previous = list(range(len(hypothesis) + 1))
    for i, want in enumerate(reference, 1):
        row = [i]
        for j, got in enumerate(hypothesis, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (want != got)))
        previous = row
    return previous[-1]


def load_engine(engine, directory, threads):
    if engine == "funasr":
        from funasr_onnx import SenseVoiceSmall

        model = SenseVoiceSmall(str(directory), batch_size=1, quantize=True,
                                device_id="-1", intra_op_num_threads=threads)
        return lambda audio: model(audio, language="zh", textnorm="withitn")[0]

    from sherpa_onnx import OfflineRecognizer

    model = OfflineRecognizer.from_sense_voice(
        model=str(directory / "model.int8.onnx"), tokens=str(directory / "tokens.txt"),
        num_threads=threads, provider="cpu", language="zh", use_itn=True,
    )

    def infer(audio):
        stream = model.create_stream()
        stream.accept_waveform(16000, audio)
        model.decode_stream(stream)
        return stream.result.text

    return infer


def timed(infer, audio):
    start = time.perf_counter()
    try:
        raw = infer(audio)
        if not isinstance(raw, str):
            raise TypeError(f"Unexpected transcript type: {type(raw).__name__}")
        return {"ms": (time.perf_counter() - start) * 1000, "raw": raw}
    except Exception as error:
        return {"ms": (time.perf_counter() - start) * 1000, "error": str(error)}


def score(sample, raw):
    transcript = normalize(re.sub(r"<\|[^<>]+\|>", "", raw))
    target = normalize(sample["reference"])
    return {"normalized": transcript, "reference_chars": len(target),
            "edits": edit_distance(target, transcript) if target else None,
            "proper_names": {name: min(transcript.count(normalize(name)), target.count(normalize(name)))
                             for name in sample["proper_names"]},
            "near_mistaken": "近音词" in sample["tags"] and "普瑞赛斯" in transcript,
            "silence": ("empty" if not transcript else "false_transcript") if not target else None}


def load_samples(manifest, audio_dir):
    validate(manifest, audio_dir)
    samples = json.loads(manifest.read_text(encoding="utf-8"))["samples"]
    sounds = []
    for item in samples:
        with wave.open(str(audio_dir / item["file"]), "rb") as wav:
            audio = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32)
        sounds.append((item, audio / 32768))
    return sounds


def run(args):
    sounds = load_samples(args.manifest, args.audio_dir)
    process = psutil.Process()
    finish = threading.Event()
    cpu_samples = []

    def monitor():
        process.cpu_percent()
        while not finish.wait(0.1):
            cpu_samples.append(process.cpu_percent())

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    try:
        start = time.perf_counter()
        infer = load_engine(args.engine, args.model_dir, args.threads)
        load_ms = (time.perf_counter() - start) * 1000
        loaded_rss = process.memory_info().rss
        first = timed(infer, sounds[0][1])
        rows = []
        for sample, audio in sounds:
            runs = [timed(infer, audio) for _ in range(args.repeats)]
            for result in runs:
                if "raw" in result:
                    result.update(score(sample, result["raw"]))
            rows.append({"id": sample["id"], "runs": runs})
        times = sorted(result["ms"] for row in rows for result in row["runs"] if "raw" in result)
        memory = process.memory_info()
    finally:
        finish.set()
        monitor_thread.join()
    package = "funasr-onnx" if args.engine == "funasr" else "sherpa-onnx"
    return {
        "engine": args.engine, "version": version(package), "python": platform.python_version(),
        "platform": platform.platform(), "threads": args.threads, "repeats": args.repeats,
        "model_load_ms": load_ms, "first_inference": first, "loaded_rss": loaded_rss,
        "peak_rss": getattr(memory, "peak_wset", memory.rss),
        "peak_cpu_pct_one_core": max(cpu_samples, default=None),
        "warm_median_ms": statistics.median(times) if times else None,
        "warm_p95_ms": times[math.ceil(len(times) * .95) - 1] if times else None,
        "samples": rows,
    }


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=["funasr", "sherpa"])
    parser.add_argument("model_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--manifest", type=Path, default=folder / "m3-02-v1.json")
    parser.add_argument("--audio-dir", type=Path, default=folder.parents[1] / "data/m3-02-1/v1")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.threads < 1 or args.repeats < 1:
        parser.error("threads and repeats must be positive")
    result = run(args)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Results written to {args.output}")
