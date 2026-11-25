"""Validate the frozen M3-02 corpus and share the text normalization rules."""

import argparse
import hashlib
import json
import unicodedata
import wave
from pathlib import Path


REQUIRED_TAGS = {"短句", "长句", "专名", "近音词", "背景噪声", "静音"}


def normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in folded
                   if not char.isspace() and not unicodedata.category(char).startswith("P"))


def validate(manifest: Path, directory: Path) -> tuple[int, int]:
    samples = json.loads(manifest.read_text(encoding="utf-8"))["samples"]
    samples_by_id = {item["id"]: item for item in samples}
    if len(samples_by_id) != len(samples):
        raise ValueError("Duplicate sample ID")
    tags = {tag for item in samples for tag in item["tags"]}
    if missing := REQUIRED_TAGS - tags:
        raise ValueError(f"Missing sample categories: {sorted(missing)}")
    total_frames = 0
    for item in samples:
        path = directory / item["file"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError(f"{path.name}: SHA-256 mismatch")
        with wave.open(str(path), "rb") as wav:
            if (wav.getnchannels(), wav.getframerate(), wav.getsampwidth(), wav.getcomptype()) != (1, 16000, 2, "NONE"):
                raise ValueError(f"{path.name}: expected mono 16 kHz PCM16")
            frames = wav.getnframes()
            audio = wav.readframes(frames)
        if frames != item["frames"] or len(audio) != frames * 2 or round(frames / 16000, 6) != item["duration_s"]:
            raise ValueError(f"{path.name}: WAV duration, frame count or data length mismatch")
        reference = normalize(item["reference"])
        silent = "静音" in item["tags"]
        if silent != (not any(audio)) or silent != (not reference):
            raise ValueError(f"{path.name}: reference or audio does not match silence label")
        if any(normalize(name) not in reference for name in item["proper_names"]):
            raise ValueError(f"{path.name}: expected proper name missing from reference")
        if clean_id := item["source"].get("clean_id"):
            clean = samples_by_id[clean_id]
            if clean["frames"] != frames or clean["reference"] != item["reference"]:
                raise ValueError(f"{path.name}: noisy sample does not match its clean counterpart")
        total_frames += frames
    return len(samples), total_frames


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=folder / "m3-02-v1.json")
    parser.add_argument("--audio-dir", type=Path, default=folder.parents[1] / "data/m3-02-1/v1")
    args = parser.parse_args()
    count, frames = validate(args.manifest, args.audio_dir)
    print(f"{count} WAV files verified, {frames} frames ({frames / 16000:.3f} seconds)")
