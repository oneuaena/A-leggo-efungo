"""Bounded local Chinese transcription. No download or external API is used."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.untrusted import wrap_untrusted

_FORMATS = {".webm": "matroska", ".mp3": "mp3", ".wav": "wav", ".m4a": "mov", ".aac": "aac", ".mp4": "mov"}
SUFFIXES = tuple(_FORMATS)
MAX_SECONDS = 20 * 60
MAX_WALL_SECONDS = 150
MAX_INPUT_BYTES = 20 * 1024 * 1024
_MAX_OUTPUT_CHARS = 120_000
_SLOT = threading.BoundedSemaphore(1)


def transcribe(suffix: str, data: bytes) -> str:
    from app.services.files import ParseFailed

    model_path = os.environ.get("OFFLINE_ASR_MODEL_DIR")
    if not model_path or not (Path(model_path) / "model.bin").is_file():
        raise ParseFailed("离线 ASR 未配置本机模型权重（OFFLINE_ASR_MODEL_DIR）；请保留原件并补充人工核过的转写。")
    if len(data) > MAX_INPUT_BYTES:
        raise ParseFailed("音视频超过 20 MiB 上限")
    if not _SLOT.acquire(blocking=False):
        raise ParseFailed("离线 ASR 正在处理另一份文件，请稍后重试")
    try:
        with TemporaryDirectory(prefix="efango-asr-") as directory:
            source = Path(directory) / ("evidence" + suffix)
            source.write_bytes(data)
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "app.services.offline_asr", str(source), str(Path(model_path).resolve())],
                    capture_output=True, text=True, timeout=MAX_WALL_SECONDS, check=False,
                    env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
                )
            except subprocess.TimeoutExpired as exc:
                raise ParseFailed("离线 ASR 达到处理超时上限；请拆分原件后重试") from exc
            if proc.returncode != 0:
                raise ParseFailed("离线 ASR 失败：" + (proc.stdout.strip()[:300] or "本机解码器或识别模型不可用"))
            try:
                lines = json.loads(proc.stdout)
            except ValueError as exc:
                raise ParseFailed("离线 ASR 返回异常结构，转写未入卷") from exc
    finally:
        _SLOT.release()
    if not lines:
        raise ParseFailed("离线 ASR 未返回可辨识语音，原件仍可下载")
    note = "本机离线转写。时间戳为模型估计，置信提示为 exp(平均对数概率)，引用前必须对照原录音。"
    return wrap_untrusted(note + "\n" + "\n".join(lines), "offline ASR")


def _process(source: Path, model_path: str) -> list[str]:
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ValueError("缺少 faster-whisper 本机依赖") from exc

    wav = source.with_suffix(".decoded.wav")
    demuxer = _FORMATS[source.suffix]
    options = ["-enable_drefs", "0"] if demuxer == "mov" else []
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-f", demuxer, *options, "-i", str(source), "-vn", "-t", str(MAX_SECONDS + 1),
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("ffmpeg 不可用、输入无法解码或解码超时") from exc
    with wave.open(str(wav), "rb") as decoded:
        frames = decoded.getnframes()
        if frames > decoded.getframerate() * MAX_SECONDS:
            raise ValueError("音视频超过 20 分钟上限")
        # FFmpeg has already normalized the signal to signed 16-bit mono PCM.
        # Passing samples avoids a second container decode and PyAV version coupling.
        samples = np.frombuffer(decoded.readframes(frames), dtype="<i2").astype(np.float32) / 32768.0
    model = WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)
    segments, _ = model.transcribe(samples, language="zh", beam_size=3, vad_filter=False)
    lines = []
    chars = 0
    for seg in segments:
        if not seg.text.strip():
            continue
        confidence = math.exp(min(0, seg.avg_logprob))
        line = f"[{seg.start:.2f}–{seg.end:.2f}s · 置信提示 {confidence:.2f}] {seg.text.strip()}"
        chars += len(line)
        if chars > _MAX_OUTPUT_CHARS:
            raise ValueError("转写结果超过字符上限")
        lines.append(line)
    return lines


if __name__ == "__main__":
    try:
        print(json.dumps(_process(Path(sys.argv[1]), sys.argv[2]), ensure_ascii=False))
    except ValueError as exc:
        print(str(exc))
        sys.exit(1)
    except Exception:
        print("本机模型无法加载或识别失败")
        sys.exit(1)
