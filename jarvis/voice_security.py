"""Offline speaker voiceprint verification and gated hands-free wake-word detection."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import numpy as np

if TYPE_CHECKING:
    from jarvis.voice import VoiceEngine

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
_WAKE_PATTERN = re.compile(
    r"^(?:hey|hi|ok|okay|yo|hello|alright)?[\s,.:!-]*jarvis\b[\s,.:!-]*(.*)$",
    re.IGNORECASE,
)


def parse_wake_phrase(transcript: str) -> tuple[bool, str]:
    """Return (matched, trailing_command) when utterance starts by addressing JARVIS."""
    cleaned = re.sub(r"\s+", " ", (transcript or "").strip())
    if not cleaned:
        return False, ""
    m = _WAKE_PATTERN.match(cleaned)
    if not m:
        return False, ""
    trailing = (m.group(1) or "").strip()
    return True, trailing


def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _mel_filterbank(n_fft: int, sample_rate: int, n_mels: int = 24) -> np.ndarray:
    low_mel = float(_hz_to_mel(60.0))
    high_mel = float(_hz_to_mel(min(7600.0, sample_rate * 0.48)))
    mels = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_pts = _mel_to_hz(mels)
    bins = np.floor((n_fft + 1) * hz_pts / sample_rate).astype(int)
    fbank = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float64)
    for m in range(1, n_mels + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        if center > left:
            for k in range(left, center):
                if 0 <= k < fbank.shape[1]:
                    fbank[m - 1, k] = (k - left) / (center - left)
        if right > center:
            for k in range(center, right):
                if 0 <= k < fbank.shape[1]:
                    fbank[m - 1, k] = (right - k) / (right - center)
    return fbank


def extract_voice_embedding(
    audio: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
) -> np.ndarray | None:
    """Extract an L2-normalized 38-dim acoustic speaker voiceprint (MFCC + spectral + F0 pitch)."""
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    if arr.size < int(sample_rate * 0.25):
        return None

    # Pre-emphasis + peak normalization so mic gain changes don't skew profile.
    arr = arr - float(np.mean(arr))
    peak = float(np.max(np.abs(arr)))
    if peak < 1e-4:
        return None
    arr = arr / peak
    arr = np.append(arr[0], arr[1:] - 0.97 * arr[:-1])

    frame_len = int(0.025 * sample_rate)
    hop_len = int(0.010 * sample_rate)
    if arr.size < frame_len:
        return None

    n_frames = 1 + (arr.size - frame_len) // hop_len
    if n_frames < 4:
        return None

    indices = np.arange(frame_len)[None, :] + np.arange(n_frames)[:, None] * hop_len
    frames = arr[indices]
    energies = np.sqrt(np.mean(frames * frames, axis=1))
    noise_floor = float(np.percentile(energies, 15))
    peak_e = float(np.max(energies))
    vad_thresh = max(0.015, min(peak_e * 0.45, noise_floor * 1.25))
    voiced = frames[energies >= vad_thresh]
    if voiced.shape[0] < 4:
        return None

    window = np.hanning(frame_len)[None, :]
    win_frames = voiced * window
    n_fft = 512
    spec = np.abs(np.fft.rfft(win_frames, n=n_fft, axis=1))
    power = (spec * spec) / n_fft

    fbank = _mel_filterbank(n_fft, sample_rate, n_mels=24)
    mel_e = np.maximum(1e-10, power @ fbank.T)
    log_mel = np.log(mel_e)

    # Type-II DCT -> first 16 MFCC coefficients across voiced frames.
    n_mels = log_mel.shape[1]
    n_mfcc = 16
    k_idx = np.arange(n_mfcc)[:, None]
    n_idx = np.arange(n_mels)[None, :]
    dct_mat = np.cos(np.pi * k_idx * (2.0 * n_idx + 1.0) / (2.0 * n_mels))
    mfcc = log_mel @ dct_mat.T
    # Drop c0 (overall loudness); keep c1..c15 mean and std (30 dims).
    mfcc_body = mfcc[:, 1:]
    mfcc_mean = np.mean(mfcc_body, axis=0)
    mfcc_std = np.std(mfcc_body, axis=0)

    # Spectral centroid & rolloff + zero-crossing rate (3 * 2 = 6 dims).
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    spec_sum = np.maximum(1e-10, np.sum(spec, axis=1, keepdims=True))
    centroid = np.sum(spec * freqs[None, :], axis=1) / spec_sum[:, 0] / 4000.0
    cum_spec = np.cumsum(spec, axis=1)
    rolloff_idx = np.argmax(cum_spec >= 0.85 * spec_sum, axis=1)
    rolloff = freqs[rolloff_idx] / 4000.0
    zcr = np.mean(np.abs(np.diff(np.signbit(voiced), axis=1)), axis=1)

    # Pitch F0 estimate via frame autocorrelation in 65 Hz .. 340 Hz human vocal band.
    min_lag = max(1, int(sample_rate / 340.0))
    max_lag = min(frame_len - 2, int(sample_rate / 65.0))
    pitches: list[float] = []
    for frm in voiced:
        centered = frm - np.mean(frm)
        norm = float(np.dot(centered, centered))
        if norm < 1e-8 or max_lag <= min_lag:
            continue
        ac = np.correlate(centered, centered, mode="full")[frame_len - 1 :]
        seg = ac[min_lag : max_lag + 1]
        best_idx = int(np.argmax(seg))
        if seg[best_idx] / norm >= 0.30:
            pitches.append((sample_rate / float(min_lag + best_idx)) / 300.0)
    f0_mean = float(np.mean(pitches)) if pitches else 0.4
    f0_std = float(np.std(pitches)) if pitches else 0.05

    vec = np.concatenate(
        [
            mfcc_mean,
            mfcc_std,
            np.array(
                [
                    float(np.mean(centroid)),
                    float(np.std(centroid)),
                    float(np.mean(rolloff)),
                    float(np.mean(zcr)),
                    f0_mean,
                    f0_std,
                ],
                dtype=np.float64,
            ),
        ]
    )
    norm_v = float(np.linalg.norm(vec))
    if norm_v < 1e-10 or not np.all(np.isfinite(vec)):
        return None
    return vec / norm_v


class SpeakerVerifier:
    """Enrolls and verifies the laptop owner's voiceprint locally."""

    def __init__(self, profile_path: Path) -> None:
        self.profile_path = Path(profile_path).expanduser()
        self._lock = threading.Lock()
        self.owner_name: str = "sir"
        self.sample_count: int = 0
        self.embedding: np.ndarray | None = None
        self.load()

    @property
    def is_enrolled(self) -> bool:
        with self._lock:
            return self.embedding is not None and self.sample_count > 0

    def load(self) -> None:
        if not self.profile_path.exists():
            return
        try:
            data = json.loads(self.profile_path.read_text(encoding="utf-8"))
            raw_vec = data.get("embedding")
            if isinstance(raw_vec, list) and len(raw_vec) >= 16:
                vec = np.asarray(raw_vec, dtype=np.float64)
                norm = float(np.linalg.norm(vec))
                if norm > 1e-10 and np.all(np.isfinite(vec)):
                    with self._lock:
                        self.embedding = vec / norm
                        self.sample_count = max(1, int(data.get("sample_count", 1)))
                        self.owner_name = str(data.get("owner_name") or "sir")
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    def save(self) -> None:
        with self._lock:
            if self.embedding is None:
                return
            payload = {
                "owner_name": self.owner_name,
                "sample_count": self.sample_count,
                "embedding": [round(float(x), 6) for x in self.embedding.tolist()],
                "updated_at": time.time(),
            }
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.profile_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def enroll(
        self,
        clips: list[np.ndarray],
        owner_name: str = "sir",
        sample_rate: int = SAMPLE_RATE,
    ) -> tuple[bool, str]:
        embeddings = []
        for clip in clips:
            emb = extract_voice_embedding(clip, sample_rate=sample_rate)
            if emb is not None:
                embeddings.append(emb)
        if not embeddings:
            return False, "No clear speech detected to build a voice profile."

        avg = np.mean(np.stack(embeddings, axis=0), axis=0)
        norm = float(np.linalg.norm(avg))
        if norm < 1e-10:
            return False, "Voice sample lacked clear vocal features."
        with self._lock:
            self.embedding = avg / norm
            self.sample_count = len(embeddings)
            self.owner_name = owner_name
        self.save()
        return True, f"Enrolled voice profile ({self.sample_count} sample(s))."

    def adapt(
        self,
        audio: np.ndarray,
        sample_rate: int = SAMPLE_RATE,
        weight: float = 0.12,
    ) -> bool:
        """Gently blend a verified utterance into an existing speaker voiceprint."""
        emb = extract_voice_embedding(audio, sample_rate=sample_rate)
        if emb is None:
            return False
        with self._lock:
            if self.embedding is None:
                self.embedding = emb
                self.sample_count = 1
            else:
                blended = (1.0 - weight) * self.embedding + weight * emb
                norm = float(np.linalg.norm(blended))
                if norm < 1e-10:
                    return False
                self.embedding = blended / norm
                self.sample_count += 1
        self.save()
        return True

    def verify(
        self,
        audio: np.ndarray,
        threshold: float = 0.78,
        require_enrolled: bool = False,
        sample_rate: int = SAMPLE_RATE,
    ) -> tuple[bool, float]:
        """Return (accepted, cosine_similarity) against the enrolled voiceprint."""
        with self._lock:
            ref = self.embedding.copy() if self.embedding is not None else None
        if ref is None:
            return (not require_enrolled), (0.0 if require_enrolled else 1.0)
        emb = extract_voice_embedding(audio, sample_rate=sample_rate)
        if emb is None or emb.shape != ref.shape:
            return False, 0.0
        sim = float(np.dot(ref, emb))
        # Clamp numerical drift slightly outside [-1, 1]
        sim = max(-1.0, min(1.0, sim))
        return sim >= threshold, round(sim, 3)


class WakeWordListener:
    """Hands-free offline 'Jarvis' wake listener gated by speaker voiceprint verification."""

    def __init__(
        self,
        voice: VoiceEngine,
        verifier: SpeakerVerifier,
        on_wake: Callable[[str], None],
        is_busy: Callable[[], bool],
        threshold: float = 0.78,
        on_orb_state: Callable[[str, float], None] | None = None,
    ) -> None:
        self.voice = voice
        self.verifier = verifier
        self.on_wake = on_wake
        self.is_busy = is_busy
        self.threshold = float(threshold)
        self.on_orb_state = on_orb_state
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.is_running:
            return True
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(
            target=self._run_loop, name="jarvis-wake-word", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def process_candidate(self, audio: np.ndarray) -> tuple[bool, str, float]:
        """Evaluate one recorded speech burst for wake phrase + speaker verification."""
        if audio.size < int(SAMPLE_RATE * 0.35):
            return False, "too_short", 0.0
        transcript = self.voice.transcribe(audio)
        matched, trailing = parse_wake_phrase(transcript)
        if not matched:
            return False, "no_wake_phrase", 0.0
        ok, sim = self.verifier.verify(
            audio,
            threshold=self.threshold,
            require_enrolled=False,
        )
        if not ok:
            logger.info(
                "Wake phrase ignored: speaker verification score %.3f < %.2f (%r).",
                sim,
                self.threshold,
                transcript,
            )
            if self.on_orb_state is not None:
                self.on_orb_state("rejected", 0.4)
            return False, "speaker_mismatch", sim
        return True, trailing, sim

    def _run_loop(self) -> None:
        try:
            import sounddevice as sd
        except Exception as exc:
            logger.warning("Wake-word listener unavailable: %s", exc)
            self._running = False
            return

        block_size = int(SAMPLE_RATE * 0.1)
        ambient_window: list[float] = []
        active_chunks: list[np.ndarray] = []
        silence_blocks = 0

        try:
            with sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=block_size,
            ) as stream:
                while not self._stop_event.is_set():
                    if self.is_busy() or self.voice.is_speaking:
                        active_chunks.clear()
                        silence_blocks = 0
                        time.sleep(0.15)
                        continue

                    data, _ = stream.read(block_size)
                    mono = data[:, 0].copy()
                    rms = float(np.sqrt(np.mean(np.square(mono))))

                    if not active_chunks:
                        ambient_window.append(rms)
                        if len(ambient_window) > 25:
                            ambient_window.pop(0)
                        ambient = float(np.median(ambient_window)) if ambient_window else 0.005
                        thresh = max(0.014, min(0.055, ambient * 2.8))
                        if rms >= thresh:
                            active_chunks.append(mono)
                            silence_blocks = 0
                        continue

                    active_chunks.append(mono)
                    ambient = float(np.median(ambient_window)) if ambient_window else 0.005
                    thresh = max(0.012, min(0.045, ambient * 2.3))
                    if rms >= thresh:
                        silence_blocks = 0
                    else:
                        silence_blocks += 1

                    # Wait until brief pause or ~3.2s max burst before checking wake phrase.
                    if silence_blocks >= 5 or len(active_chunks) >= 32:
                        burst = np.concatenate(active_chunks, axis=0)
                        active_chunks.clear()
                        silence_blocks = 0
                        if self.is_busy() or self.voice.is_speaking:
                            continue
                        try:
                            woke, trailing, sim = self.process_candidate(burst)
                        except Exception:
                            logger.debug("Wake-word check failed", exc_info=True)
                            continue
                        if woke:
                            logger.info(
                                "Speaker-verified wake phrase matched (score=%.3f, trailing=%r).",
                                sim,
                                trailing,
                            )
                            self.on_wake(trailing)
        except Exception as exc:
            logger.warning("Wake-word audio stream stopped: %s", exc)
        finally:
            self._running = False
