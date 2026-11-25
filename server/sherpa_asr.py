import ctypes
import math
import multiprocessing
import re
from multiprocessing.connection import Connection
from pathlib import Path


def recognize_in_process(connection: Connection, audio, model_dir: Path, threads: int) -> None:
    with connection:
        try:
            import numpy as np
            from sherpa_onnx import OfflineRecognizer

            recognizer = OfflineRecognizer.from_sense_voice(
                model=str(model_dir / "model.int8.onnx"), tokens=str(model_dir / "tokens.txt"),
                provider="cpu", language="zh", use_itn=True, num_threads=threads,
            )
        except Exception as exc:
            connection.send(("error", type(exc).__name__))
            return

        connection.send(("ready", ""))
        parent = multiprocessing.parent_process()
        while parent is not None and parent.is_alive():
            if not connection.poll(0.5):
                continue
            try:
                size = connection.recv()
            except EOFError:
                return
            try:
                samples = np.frombuffer(audio, dtype="<i2", count=size // 2).astype(np.float32)
                samples /= 32768
                stream = recognizer.create_stream()
                stream.accept_waveform(16000, samples)
                recognizer.decode_stream(stream)
                text = re.sub(r"<\|[^<>]+\|>", "", stream.result.text)
                del stream, samples
                if len(text) > 8000:
                    raise ValueError("Transcript exceeds message limit")
            except Exception as exc:
                connection.send(("error", type(exc).__name__))
                return
            connection.send(("result", text))


class SherpaTranscriber:
    """Owns one warm recognizer for the single voice worker."""

    def __init__(self, model_dir: Path, *, max_pcm_bytes: int, threads: int = 4, timeout_seconds: float = 10):
        if type(threads) is not int or not 1 <= threads <= 32:
            raise ValueError("voice.threads must be an integer between 1 and 32")
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or not 0 < timeout_seconds <= 60):
            raise ValueError("voice.timeout_seconds must be greater than 0 and at most 60")
        for name in ("model.int8.onnx", "tokens.txt"):
            if not (model_dir / name).is_file():
                raise ValueError(f"Voice model file missing: {model_dir / name}")
        self.model_dir = model_dir
        self.threads = threads
        self.timeout_seconds = timeout_seconds
        self.max_pcm_bytes = max_pcm_bytes
        self.context = multiprocessing.get_context("spawn")
        self.process = None
        self.connection = None
        self.audio = None

    def start(self) -> None:
        if self.process is not None:
            return
        # Only send the byte count through the pipe, so a wedged child cannot block a large audio write.
        audio = self.context.RawArray(ctypes.c_ubyte, self.max_pcm_bytes)
        connection, child = self.context.Pipe()
        process = self.context.Process(
            target=recognize_in_process, args=(child, audio, self.model_dir, self.threads),
            name="Priestess SenseVoice", daemon=True,
        )
        try:
            with child:
                process.start()
        except BaseException:
            connection.close()
            raise
        self.process, self.connection, self.audio = process, connection, audio
        try:
            self._receive(15, "ready")
        except BaseException:
            self.close()
            raise

    def _receive(self, timeout: float, expected: str) -> str:
        connection = self.connection
        if not connection.poll(timeout):
            raise TimeoutError(f"SenseVoice {expected} timed out")
        try:
            kind, payload = connection.recv()
        except (EOFError, OSError) as exc:
            raise RuntimeError("SenseVoice process exited") from exc
        if kind != expected:
            raise RuntimeError(f"SenseVoice {expected} failed ({payload})")
        return payload

    def __call__(self, pcm: bytes) -> str:
        if not pcm or len(pcm) > self.max_pcm_bytes or len(pcm) % 2:
            raise ValueError("Invalid PCM length")
        self.start()
        with memoryview(self.audio).cast("B") as shared:
            shared[:len(pcm)] = pcm
            try:
                self.connection.send(len(pcm))
                return self._receive(self.timeout_seconds, "result")
            except (TimeoutError, RuntimeError, OSError):
                self.close()
                raise
            finally:
                shared[:len(pcm)] = bytes(len(pcm))

    def close(self) -> None:
        if self.process is None:
            return
        self.connection.close()
        self.process.join(timeout=0.2)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
        self.process.close()
        self.process = self.connection = self.audio = None
