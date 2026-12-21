"""Voice output (neural British TTS + macOS say fallback) and offline Whisper STT."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable

import numpy as np

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK_SECONDS = 0.1
CALIBRATION_BLOCKS = 3


def sanitize_for_speech(text: str, preserve_pauses: bool = False) -> str:
    """Strip markdown and URLs so spoken output reads naturally."""
    cleaned = re.sub(r"```[\s\S]*?```", " code snippet omitted. ", text)
    cleaned = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "link", cleaned)
    if preserve_pauses:
        # Preserve Caramel pause tags like <p:200>, <p:500>, <p:900> while removing markdown tokens.
        cleaned = re.sub(r"<p:(\d+)>", r" @@CARAMELPAUSE:\1@@ ", cleaned)
        cleaned = re.sub(r"[`*_~#>]", "", cleaned)
        cleaned = re.sub(r"@@CARAMELPAUSE:(\d+)@@", r"<p:\1>", cleaned)
    else:
        cleaned = re.sub(r"<p:\d+>", " ", cleaned)
        cleaned = re.sub(r"[`*_~#>]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def split_sentences(text: str) -> list[str]:
    """Split spoken text into natural clauses/sentences for low-latency streaming TTS."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    if not parts:
        return [text] if text.strip() else []
    merged: list[str] = []
    for part in parts:
        if merged and len(merged[-1]) < 45:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


def play_sound(sound_name: str = "Tink") -> None:
    """Play a built-in macOS alert sound asynchronously if present."""
    sound_path = Path(f"/System/Library/Sounds/{sound_name}.aiff")
    if sound_path.exists():
        try:
            subprocess.Popen(
                ["/usr/bin/afplay", str(sound_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass


def get_microphone_status() -> str:
    """Return macOS microphone TCC status: 'authorized', 'not_determined', 'denied', or 'unknown'."""
    try:
        import AVFoundation

        status = int(
            AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(
                AVFoundation.AVMediaTypeAudio
            )
        )
        return {
            0: "not_determined",
            1: "denied",
            2: "denied",
            3: "authorized",
        }.get(status, "unknown")
    except Exception:
        return "unknown"


def ensure_microphone_permission(prompt: bool = True, timeout: float = 15.0) -> tuple[bool, str]:
    """Check and optionally trigger the macOS Microphone permission dialog."""
    status = get_microphone_status()
    if status == "authorized":
        return True, "authorized"
    if status != "not_determined":
        return False, status
    if not prompt:
        return False, "not_determined"

    try:
        import AVFoundation

        done = threading.Event()
        granted_box = [False]

        def completion(granted: bool) -> None:
            granted_box[0] = bool(granted)
            done.set()

        AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_(
            AVFoundation.AVMediaTypeAudio,
            completion,
        )
        done.wait(timeout=timeout)
        final_status = "authorized" if granted_box[0] else get_microphone_status()
        return granted_box[0], final_status
    except Exception as exc:
        logger.warning("Could not request microphone permission via AVFoundation: %s", exc)
        return False, "unknown"


class VoiceEngine:
    """Handles expressive British neural speech synthesis and local Whisper transcription."""

    def __init__(
        self,
        voice_name: str = "Daniel",
        voice_rate: int = 185,
        whisper_model: str = "base.en",
        tts_engine: str = "neural",
        neural_voice: str = "en-GB-OliverNeural",
        caramel_voice: str = "caramel-2-male",
        caramel_tone: str = "auto",
        caramel_steps: int = 7,
        caramel_dir: str = "",
        on_speak_level: Callable[[float], None] | None = None,
    ) -> None:
        self.voice_name = voice_name
        self.voice_rate = voice_rate
        self.whisper_model_name = whisper_model
        self.tts_engine = tts_engine
        self.neural_voice = neural_voice
        self.caramel_voice = caramel_voice
        self.caramel_tone = caramel_tone
        self.caramel_steps = caramel_steps
        self.caramel_dir = caramel_dir
        self.on_speak_level = on_speak_level

        self._speech_lock = threading.Lock()
        self._speech_proc: subprocess.Popen[bytes] | None = None
        self._stop_speech_event = threading.Event()
        self._speech_thread: threading.Thread | None = None
        self._stt_lock = threading.Lock()
        self._stt_model: WhisperModel | None = None
        self.last_audio: np.ndarray | None = None
        self._caramel = None

    def _get_caramel(self):
        if self._caramel is None:
            from jarvis.caramel_tts import CaramelTTSClient

            self._caramel = CaramelTTSClient(caramel_dir=self.caramel_dir)
        return self._caramel

    def unload_caramel(self) -> None:
        """Stop the Caramel-2 worker process and free MLX unified memory."""
        if self._caramel is not None:
            self._caramel.unload()

    @property
    def is_speaking(self) -> bool:
        with self._speech_lock:
            proc_alive = self._speech_proc is not None and self._speech_proc.poll() is None
            thread_alive = self._speech_thread is not None and self._speech_thread.is_alive()
            return proc_alive or thread_alive

    def stop_speaking(self) -> None:
        """Interrupt active speech playback if any."""
        self._stop_speech_event.set()
        with self._speech_lock:
            if self._speech_proc is not None and self._speech_proc.poll() is None:
                self._speech_proc.terminate()
                try:
                    self._speech_proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    self._speech_proc.kill()
            self._speech_proc = None

    def _preview_cache_path(self, sample_text: str, cache_dir: Path) -> Path:
        voice_id = (
            self.caramel_voice
            if self.tts_engine == "caramel"
            else self.neural_voice
            if self.tts_engine == "neural"
            else self.voice_name
        )
        digest = hashlib.sha256(f"{self.tts_engine}:{voice_id}:{sample_text}".encode("utf-8")).hexdigest()[:12]
        safe_voice = re.sub(r"[^a-zA-Z0-9_-]", "_", voice_id)
        ext = ".mp3" if self.tts_engine == "neural" else ".aiff"
        return cache_dir / f"{self.tts_engine}_{safe_voice}_{digest}{ext}"

    def preview_voice(
        self,
        sample_text: str = "",
        cache_dir: Path | None = None,
        play: bool = True,
    ) -> dict[str, object]:
        """Synthesize (once) and play a locally cached voice sample so repeat previews are instant."""
        text = sanitize_for_speech(sample_text or "At your service, sir. All systems are standing by.")
        target_dir = cache_dir or (Path.home() / ".jarvis" / "voice_previews")
        target_dir.mkdir(parents=True, exist_ok=True)
        cache_path = self._preview_cache_path(text, target_dir)
        cached = cache_path.exists() and cache_path.stat().st_size > 0

        if not cached:
            if self.tts_engine == "neural":
                try:
                    import edge_tts

                    async def _synth() -> None:
                        comm = edge_tts.Communicate(text, self.neural_voice, rate="+4%", pitch="-3Hz")
                        await comm.save(str(cache_path))

                    asyncio.run(_synth())
                except Exception as exc:
                    logger.info("Neural voice preview failed (%s); falling back to say.", exc)
                    cache_path = cache_path.with_suffix(".aiff")
                    cached = cache_path.exists() and cache_path.stat().st_size > 0
            if not cached and (self.tts_engine != "neural" or cache_path.suffix == ".aiff"):
                subprocess.run(
                    [
                        "/usr/bin/say",
                        "-v",
                        self.voice_name,
                        "-r",
                        str(self.voice_rate),
                        "-o",
                        str(cache_path),
                        text,
                    ],
                    capture_output=True,
                    timeout=10,
                )

        if play and cache_path.exists() and cache_path.stat().st_size > 0:
            self.stop_speaking()
            self._stop_speech_event.clear()
            self._play_audio_file(cache_path)

        return {
            "path": str(cache_path),
            "cached": cached,
            "engine": self.tts_engine,
            "voice": (
                self.neural_voice
                if self.tts_engine == "neural"
                else self.caramel_voice
                if self.tts_engine == "caramel"
                else self.voice_name
            ),
        }

    def speak(self, text: str, wait: bool = True) -> None:
        """Speak text aloud using Caramel-2, pipelined neural TTS, or macOS `say` fallback."""
        spoken = sanitize_for_speech(text, preserve_pauses=(self.tts_engine == "caramel"))
        if not spoken:
            return

        self.stop_speaking()
        self._stop_speech_event.clear()

        if wait:
            self._speak_blocking(spoken)
        else:
            t = threading.Thread(target=self._speak_blocking, args=(spoken,), daemon=True)
            with self._speech_lock:
                self._speech_thread = t
            t.start()

    def _speak_blocking(self, spoken: str) -> None:
        if self.tts_engine == "caramel":
            try:
                if self._speak_caramel_streaming(spoken):
                    return
            except Exception as exc:
                logger.info("Caramel-2 TTS unavailable (%s); falling back to neural TTS.", exc)
            # Clean pause tags before falling back to Edge Neural / macOS say.
            spoken = sanitize_for_speech(spoken, preserve_pauses=False)

        if self.tts_engine in ("caramel", "neural"):
            try:
                if self._speak_neural_pipelined(spoken):
                    return
            except Exception as exc:
                logger.info("Neural TTS unavailable (%s); falling back to macOS say.", exc)

        self._speak_macos_say(spoken)

    def _speak_caramel_streaming(self, spoken: str) -> bool:
        # Caramel-2 is English-only; route Hindi scripts to Edge/macOS voices cleanly.
        if re.search(r"[\u0900-\u097F]", spoken):
            return False

        import sounddevice as sd
        from jarvis.caramel_tts import infer_caramel_tone, split_for_caramel

        caramel = self._get_caramel()
        if not caramel.is_installed():
            return False

        chunks_text = split_for_caramel(spoken)
        if not chunks_text:
            return True

        tone = infer_caramel_tone(spoken, self.caramel_tone)
        out_stream: sd.OutputStream | None = None
        current_sr = 0
        try:
            for line in chunks_text:
                if self._stop_speech_event.is_set():
                    break
                for sr, pcm in caramel.stream_chunks(
                    line,
                    voice=self.caramel_voice,
                    style=tone,
                    steps=self.caramel_steps,
                    stop_event=self._stop_speech_event,
                ):
                    if self._stop_speech_event.is_set():
                        break
                    if out_stream is None or sr != current_sr:
                        if out_stream is not None:
                            out_stream.stop()
                            out_stream.close()
                        out_stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32")
                        out_stream.start()
                        current_sr = sr
                    if self.on_speak_level is not None and pcm.size > 0:
                        rms = float(np.sqrt(np.mean(np.square(pcm))))
                        self.on_speak_level(min(1.0, rms * 4.5))
                    out_stream.write(pcm.reshape(-1, 1))
        finally:
            if out_stream is not None:
                try:
                    out_stream.stop()
                    out_stream.close()
                except Exception:
                    pass
        return True

    def _speak_neural_pipelined(self, spoken: str) -> bool:
        import edge_tts

        sentences = split_sentences(spoken)
        if not sentences:
            return True

        has_hindi = bool(re.search(r"[\u0900-\u097F]", spoken))
        voice = "hi-IN-MadhurNeural" if has_hindi else self.neural_voice
        rate = "+4%" if not has_hindi else "+0%"
        pitch = "-3Hz" if not has_hindi else "+0Hz"

        def synth_to_temp(chunk: str) -> Path:
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                out_path = Path(tmp.name)

            async def _run() -> None:
                comm = edge_tts.Communicate(chunk, voice, rate=rate, pitch=pitch)
                await comm.save(str(out_path))

            asyncio.run(_run())
            return out_path

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(synth_to_temp, s) for s in sentences]
            try:
                for fut in futures:
                    if self._stop_speech_event.is_set():
                        break
                    mp3_path = fut.result(timeout=12.0)
                    try:
                        if self._stop_speech_event.is_set():
                            break
                        self._play_audio_file(mp3_path)
                    finally:
                        mp3_path.unlink(missing_ok=True)
            finally:
                for fut in futures:
                    if fut.done() and not fut.cancelled():
                        try:
                            fut.result().unlink(missing_ok=True)
                        except Exception:
                            pass
        return True

    def _play_audio_file(self, path: Path) -> None:
        proc = subprocess.Popen(
            ["/usr/bin/afplay", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with self._speech_lock:
            self._speech_proc = proc
        proc.wait()
        with self._speech_lock:
            if self._speech_proc is proc:
                self._speech_proc = None

    def _speak_macos_say(self, spoken: str) -> None:
        selected_voice = (
            "Lekha" if re.search(r"[\u0900-\u097F]", spoken) else self.voice_name
        )
        cmd = [
            "/usr/bin/say",
            "-v",
            selected_voice,
            "-r",
            str(self.voice_rate),
            spoken,
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("Failed to invoke macOS say: %s", exc)
            return

        with self._speech_lock:
            self._speech_proc = proc

        proc.wait()
        with self._speech_lock:
            if self._speech_proc is proc:
                self._speech_proc = None

    def preload_stt(self) -> None:
        """Warm up the Whisper model in the background so first voice turn is fast."""
        try:
            self._get_stt_model()
        except Exception as exc:  # pragma: no cover - best-effort warmup
            logger.warning("Whisper preload deferred: %s", exc)

    def _get_stt_model(self) -> WhisperModel:
        with self._stt_lock:
            if self._stt_model is None:
                from faster_whisper import WhisperModel

                logger.info("Loading Whisper model %s...", self.whisper_model_name)
                self._stt_model = WhisperModel(
                    self.whisper_model_name,
                    device="cpu",
                    compute_type="int8",
                )
            return self._stt_model

    def record_utterance(
        self,
        stop_event: threading.Event | None = None,
        silence_duration: float = 1.2,
        max_seconds: float = 20.0,
        listen_timeout: float = 5.0,
        on_level: Callable[[float], None] | None = None,
    ) -> np.ndarray | None:
        """Record mono 16kHz audio until speech ends or stop_event is set."""
        import sounddevice as sd

        block_size = int(SAMPLE_RATE * BLOCK_SECONDS)
        chunks: list[np.ndarray] = []
        rms_samples: list[float] = []
        speech_started = False
        silence_blocks = 0
        max_silence_blocks = max(3, int(silence_duration / BLOCK_SECONDS))
        max_blocks = max(10, int(max_seconds / BLOCK_SECONDS))
        timeout_blocks = max(10, int(listen_timeout / BLOCK_SECONDS))

        play_sound("Tink")
        time.sleep(0.12)

        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=block_size,
        ) as stream:
            for idx in range(max_blocks):
                if stop_event is not None and stop_event.is_set():
                    break

                data, _ = stream.read(block_size)
                mono = data[:, 0].copy()
                rms = float(np.sqrt(np.mean(np.square(mono))))
                chunks.append(mono)
                if on_level is not None:
                    try:
                        on_level(min(1.0, rms * 14.0))
                    except Exception:
                        pass

                if idx < CALIBRATION_BLOCKS:
                    rms_samples.append(rms)
                    continue

                ambient = float(np.median(rms_samples)) if rms_samples else 0.005
                threshold = max(0.010, min(0.045, ambient * 2.3))

                if rms >= threshold:
                    speech_started = True
                    silence_blocks = 0
                elif speech_started:
                    silence_blocks += 1
                    if silence_blocks >= max_silence_blocks:
                        break
                elif idx >= timeout_blocks:
                    logger.info(
                        "Listening timed out without speech (max observed RMS=%.5f).",
                        max((float(np.sqrt(np.mean(np.square(c)))) for c in chunks), default=0.0),
                    )
                    return None

        play_sound("Pop")
        if not speech_started or not chunks:
            return None
        return np.concatenate(chunks, axis=0)

    def transcribe(self, audio: np.ndarray, context_hint: str = "") -> str:
        """Transcribe 16kHz float32 audio offline with faster-whisper and contextual UI vocabulary hints."""
        model = self._get_stt_model()
        base_vocab = "JARVIS, Opera GX, Antigravity, KEATS, BAILII, Spotify, Apple Music, Reminders"
        combined_hint = f"{base_vocab}. {context_hint}".strip() if context_hint.strip() else base_vocab
        segments, _ = model.transcribe(
            audio,
            language="en",
            vad_filter=True,
            beam_size=1,
            initial_prompt=combined_hint[:240],
        )
        return " ".join(seg.text.strip() for seg in segments).strip()

    def listen_and_transcribe(
        self,
        stop_event: threading.Event | None = None,
        silence_duration: float = 1.2,
        max_seconds: float = 20.0,
        listen_timeout: float = 5.0,
        on_level: Callable[[float], None] | None = None,
        context_hint: str = "",
    ) -> str:
        """Record from the microphone and return transcribed text (or empty string)."""
        audio = self.record_utterance(
            stop_event=stop_event,
            silence_duration=silence_duration,
            max_seconds=max_seconds,
            listen_timeout=listen_timeout,
            on_level=on_level,
        )
        self.last_audio = audio
        if audio is None or audio.size == 0:
            return ""
        return self.transcribe(audio, context_hint=context_hint)
