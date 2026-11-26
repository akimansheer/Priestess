"""Measure keyword spotting on an Android device with the radio connections off."""

import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess


DEVICE_DIR = "/data/local/tmp/priestess-m3061"
MODELS = {
    "wenet": ("epoch-12-avg-2-chunk-16-left-64", "int8.onnx"),
    "bilingual": ("epoch-13-avg-2-chunk-16-left-64", "onnx"),
}
GROUPS = {
    "target": [f"v1/{name}.wav" for name in ("name-01", "name-02", "long-02", "noise-01")],
    "near": [f"v1/{name}.wav" for name in ("near-01", "near-02")],
    "no_keyword": [f"v1/{name}.wav" for name in ("short-01", "short-02", "long-01", "silence-01")]
    + ["voices/background-dialogue.wav"],
    "tts_with_keyword": [f"voices/{voice}-names.wav" for voice in ("Serena", "Cherry")],
    "tts_without_keyword": [
        f"voices/{voice}-{name}.wav"
        for voice in ("Serena", "Cherry")
        for name in ("greeting", "command", "long")
    ],
}


def shell(serial: str, command: str) -> str:
    return subprocess.run(
        ["adb", "-s", serial, "shell", command], check=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, encoding="utf-8", timeout=75,
    ).stdout


def offline_state(serial: str) -> dict:
    state = shell(serial, "cmd connectivity airplane-mode; settings get global wifi_on; "
                          "settings get global mobile_data; dumpsys connectivity | grep 'Active default network'")
    airplane, wifi, mobile, default = state.splitlines()
    if (airplane, wifi, mobile, default.strip()) != ("enabled", "0", "0", "Active default network: none"):
        raise RuntimeError(f"Target device is not offline:\n{state}")
    return {"airplane": True, "wifi": False, "mobile_data": False, "active_default_network": None}


def measure(serial: str, model: str, threshold: float, groups: dict[str, list[str]]) -> list[dict]:
    suffix, decoder_suffix = MODELS[model]
    arguments = [
        "./sherpa-onnx-keyword-spotter", "--print-args=false", "--provider=cpu",
        "--sample-rate=16000", "--feat-dim=80", "--num-threads=2",
        "--max-active-paths=4", "--num-trailing-blanks=1", "--keywords-score=1",
        f"--keywords-threshold={threshold}", "--keywords-file=keywords.txt",
        f"--tokens={model}/tokens.txt", f"--encoder={model}/encoder-{suffix}.int8.onnx",
        f"--decoder={model}/decoder-{suffix}.{decoder_suffix}",
        f"--joiner={model}/joiner-{suffix}.int8.onnx",
    ]
    files = {f"samples/{sample}": group for group, samples in groups.items() for sample in samples}
    command = f"set -e; cd {DEVICE_DIR}; export LD_LIBRARY_PATH=.; " + " ".join(
        f"echo MARK {shlex.quote(file)}; test -s {shlex.quote(file)}; "
        f"{shlex.join(arguments)} {shlex.quote(file)};" for file in files
    )
    try:
        output = shell(serial, command)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"Android keyword spotter failed:\n{error.stdout}") from error
    chunks = re.split(r"^MARK ([^\r\n]+)\r?$", output, flags=re.MULTILINE)
    if chunks[1::2] != list(files):
        raise RuntimeError("Android output did not account for every sample")
    return [
        {"group": files[file], "sample": file.removeprefix("samples/"),
         "detections": [json.loads(line) for line in lines.splitlines() if line.startswith("{")]}
        for file, lines in zip(chunks[1::2], chunks[2::2], strict=True)
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--threshold", type=float, default=0.25)
    parser.add_argument("--speaker-loopback", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 0 < args.threshold <= 1:
        parser.error("threshold must be greater than 0 and at most 1")
    offline = offline_state(args.serial)
    groups = GROUPS | {
        "speaker_loopback_with_keyword": ["loopback/Serena-names.wav", "loopback/Cherry-names.wav"],
        "speaker_loopback_without_keyword": ["loopback/Serena-greeting.wav", "loopback/Cherry-command.wav"],
    } if args.speaker_loopback else GROUPS
    rows = measure(args.serial, args.model, args.threshold, groups)
    offline_state(args.serial)
    summary = {
        group: {"samples": len(samples), "triggered": sum(
            bool(row["detections"]) for row in rows if row["group"] == group
        )}
        for group, samples in groups.items()
    }
    args.output.write_text(json.dumps({
        "runtime": "sherpa-onnx v2.0.3 Android aarch64",
        "model": args.model, "threshold": args.threshold, "network": offline,
        "groups": summary, "samples": rows,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
