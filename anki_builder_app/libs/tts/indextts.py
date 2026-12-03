"""IndexTTS2 engine adapter."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import sys
import tempfile
import threading
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from anki_builder_app.libs.tts.ffmpeg import transcode_to_mp3
from anki_builder_app.libs.tts.priority import TtsPriority


DEFAULT_REQUIRED_CHECKPOINT_FILES = (
    "config.yaml",
    "gpt.pth",
    "s2mel.pth",
    "bpe.model",
    "qwen0.6bemo4-merge/model.safetensors",
)
DEFAULT_INDEXTTS_MODEL_REPO = "IndexTeam/IndexTTS-2"
DEFAULT_INDEXTTS_MODEL_REVISION = "740dcaff396282ffb241903d150ac011cd4b1ede"
DEFAULT_INDEXTTS_SOURCE_REVISION = "5ad340363609b81c16858b8aeff9c3d777886e20"
INDEXTTS_CACHE_IDENTITY_VERSION = 1
FULL_REVISION_PATTERN = re.compile(r"[0-9a-f]{40}")

# IndexTTS2 emotion vector: [Happy, Angry, Sad, Fear, Hate, Melancholy, Surprise, Calm]
EMO_VECTOR = [0, 0, 0, 0, 0, 1.0, 0, 1.0]
EMOTION_VECTOR_DIMENSIONS = 8
_FATAL_CUDA_ERROR_MARKERS = (
    "cuda error:",
    "device-side assert",
    "srcindex < srcselectdimsize",
)


@dataclass(frozen=True)
class IndexTtsSettings:
    """Explicit IndexTTS installation, model, and runtime settings."""

    mode: str
    install_dir: Path
    checkpoint_dir: Path
    reference_wav: Path
    required_checkpoint_files: tuple[str, ...]
    use_fp16: bool
    use_cuda_kernel: bool
    use_deepspeed: bool
    debug: bool
    model_repo: str = DEFAULT_INDEXTTS_MODEL_REPO
    model_revision: str = DEFAULT_INDEXTTS_MODEL_REVISION
    source_revision: str = DEFAULT_INDEXTTS_SOURCE_REVISION

    def __post_init__(self) -> None:
        if not self.required_checkpoint_files:
            raise ValueError("required_checkpoint_files cannot be empty")
        if not self.model_repo.strip():
            raise ValueError("model_repo cannot be empty")
        validate_immutable_revision("model_revision", self.model_revision)
        validate_immutable_revision("source_revision", self.source_revision)


class IndexTtsBackend(Protocol):
    """Synthesis boundary shared by the local engine and worker client."""

    def cache_identity(self) -> str:
        """Return model, implementation, and reference-audio cache provenance."""
        ...

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        """Prepare synthesis and return a non-None readiness token when available."""
        ...

    def synthesize_to_mp3(
        self,
        tts_input: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        log_prefix: str,
        pad_seconds: float = 0,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        deadline_monotonic: float | None = None,
    ) -> bool:
        """Synthesize one MP3, returning whether output was published."""
        ...


class IndexTtsEngine:
    """Load and run one configured IndexTTS model instance."""

    def __init__(self, settings: IndexTtsSettings) -> None:
        self.settings = settings
        self.model: Any | None = None
        self.load_failed = False
        self.status_logged = False
        self._load_lock = threading.Lock()
        self._inference_lock = threading.Lock()

    @property
    def disabled(self) -> bool:
        return self.settings.mode.strip().casefold() in {
            "0",
            "false",
            "no",
            "off",
            "disabled",
        }

    @property
    def auto(self) -> bool:
        return self.settings.mode.strip().casefold() in {"", "auto"}

    def reference_wav_path(self) -> Path:
        """Return the exact configured reference WAV without substitution."""

        return self.settings.reference_wav

    def cache_identity(self) -> str:
        """Return stable cache provenance for this exact model and voice."""

        return index_tts_cache_identity(
            model_repo=self.settings.model_repo,
            model_revision=self.settings.model_revision,
            source_revision=self.settings.source_revision,
            reference_wav=self.settings.reference_wav,
        )

    def missing_checkpoint_files(self) -> list[str]:
        """Return missing checkpoint paths relative to the configured directory."""

        return [
            relative_path
            for relative_path in self.settings.required_checkpoint_files
            if not (self.settings.checkpoint_dir / relative_path).is_file()
        ]

    def prepare_import_path(self) -> None:
        """Add the configured IndexTTS checkout to ``sys.path``."""

        if not self.settings.install_dir.exists():
            return
        install_dir = str(self.settings.install_dir)
        if install_dir not in sys.path:
            sys.path.insert(0, install_dir)

    def mark_unavailable(self, message: str) -> None:
        """Record and log that this engine cannot be used."""

        self.load_failed = True
        self.model = None
        if not self.status_logged:
            print(f"[indextts] {message}", flush=True)
            self.status_logged = True

    def load_model(self, *, edge_fallback_enabled: bool) -> Any | None:
        """Load the configured model, returning ``None`` when unavailable."""

        model, load_failed = self._load_state()
        if model is not None:
            return model if self._reference_is_ready(edge_fallback_enabled) else None
        if load_failed:
            return None
        with self._load_lock:
            model, load_failed = self._load_state()
            if model is not None:
                return model if self._reference_is_ready(edge_fallback_enabled) else None
            if load_failed:
                return None
            return self._load_model(edge_fallback_enabled=edge_fallback_enabled)

    def _load_state(self) -> tuple[Any | None, bool]:
        """Return a state snapshot that may change while another thread loads."""

        return self.model, self.load_failed

    def _load_model(self, *, edge_fallback_enabled: bool) -> Any | None:
        """Load the model while the instance load lock is held."""

        fallback = _fallback_status(edge_fallback_enabled)
        if self.disabled:
            self.mark_unavailable(f"IndexTTS2 disabled; {fallback}.")
            return None

        self.prepare_import_path()
        if self.auto and importlib.util.find_spec("indextts") is None:
            self.mark_unavailable(f"IndexTTS2 package not found; {fallback}.")
            return None

        try:
            validate_reference_wav(self.settings.reference_wav)
        except ValueError as exc:
            self.mark_unavailable(f"IndexTTS2 reference WAV is invalid: {exc}; {fallback}.")
            return None

        missing_checkpoints = self.missing_checkpoint_files()
        if missing_checkpoints:
            self.mark_unavailable(
                "IndexTTS2 checkpoints missing under "
                f"{self.settings.checkpoint_dir}: {', '.join(missing_checkpoints)}; {fallback}."
            )
            return None

        try:
            patch_transformers_tp_plan_bug()
            from indextts.infer_v2 import IndexTTS2

            checkpoint_path = str(self.settings.checkpoint_dir)
            cfg_path = str(self.settings.checkpoint_dir / "config.yaml")
            print("[indextts] Loading IndexTTS2 model...", flush=True)
            self.model = IndexTTS2(
                cfg_path=cfg_path,
                model_dir=checkpoint_path,
                use_fp16=self.settings.use_fp16,
                use_cuda_kernel=self.settings.use_cuda_kernel,
                use_deepspeed=self.settings.use_deepspeed,
            )
            print("[indextts] IndexTTS2 ready.", flush=True)
        except ModuleNotFoundError as exc:
            self.mark_unavailable(f"IndexTTS2 import failed: {exc}; {fallback}.")
        except Exception as exc:
            self.mark_unavailable(f"IndexTTS2 load failed: {exc}; {fallback}.")
            if self.settings.debug:
                import traceback

                traceback.print_exc()

        return self.model

    def _reference_is_ready(self, edge_fallback_enabled: bool) -> bool:
        """Revalidate the current configured voice before reporting readiness."""

        try:
            validate_reference_wav(self.settings.reference_wav)
        except ValueError as exc:
            self.mark_unavailable(
                "IndexTTS2 reference WAV is invalid: "
                f"{exc}; {_fallback_status(edge_fallback_enabled)}."
            )
            return False
        return True

    def synthesize_to_mp3(
        self,
        tts_input: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        log_prefix: str,
        pad_seconds: float = 0,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        deadline_monotonic: float | None = None,
    ) -> bool:
        """Run IndexTTS2 inference to MP3. Return ``True`` on success."""

        # The worker consumes background priority before entering this engine.
        # A direct-local caller must not bypass its interactive admission lane.
        if TtsPriority(priority) is TtsPriority.BACKGROUND:
            raise ValueError("Background synthesis requires the IndexTTS worker.")
        del deadline_monotonic  # The remote HTTP transport owns its request deadline.

        normalized_log_prefix = log_prefix.strip()
        if not normalized_log_prefix:
            raise ValueError("log_prefix cannot be empty")
        resolved_emotion_vector = (
            EMO_VECTOR
            if emotion_vector is None
            else list(validate_emotion_vector(emotion_vector))
        )

        with self._inference_lock:
            model = self.load_model(edge_fallback_enabled=edge_fallback_enabled)
            if model is None:
                return False
            reference_wav = self.reference_wav_path()
            if not reference_wav.exists():
                print(
                    f"  [{normalized_log_prefix}] reference WAV not found: {reference_wav}",
                    flush=True,
                )
                return False

            tmp_wav = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
                    tmp_wav = Path(tmp.name)
                print(
                    f"  [{normalized_log_prefix}] sending to IndexTTS2 characters={len(tts_input)}",
                    flush=True,
                )
                model.infer(
                    spk_audio_prompt=str(reference_wav),
                    text=tts_input,
                    output_path=str(tmp_wav),
                    emo_vector=resolved_emotion_vector,
                    verbose=False,
                )

                if not tmp_wav.exists() or tmp_wav.stat().st_size == 0:
                    print(
                        f"  [{normalized_log_prefix}] "
                        f"IndexTTS2 produced empty output characters={len(tts_input)}",
                        flush=True,
                    )
                    return False

                return transcode_to_mp3(
                    tmp_wav,
                    out_mp3,
                    ffmpeg_path=ffmpeg_path,
                    pad_seconds=pad_seconds,
                    log_prefix=normalized_log_prefix,
                )
            except Exception as exc:
                print(
                    f"  [{normalized_log_prefix}] "
                    f"IndexTTS2 inference failed: {type(exc).__name__} "
                    f"characters={len(tts_input)}",
                    flush=True,
                )
                if _is_fatal_cuda_error(exc):
                    self.mark_unavailable(
                        "IndexTTS2 disabled after a fatal CUDA inference failure; "
                        "restart the bot process to recover its CUDA context; "
                        f"{_fallback_status(edge_fallback_enabled)}."
                    )
                return False
            finally:
                if tmp_wav and tmp_wav.exists():
                    tmp_wav.unlink(missing_ok=True)


def validate_emotion_vector(vector: Sequence[float]) -> tuple[float, ...]:
    """Return a validated IndexTTS emotion vector."""

    normalized = tuple(float(value) for value in vector)
    if len(normalized) != EMOTION_VECTOR_DIMENSIONS:
        raise ValueError(
            f"emotion_vector must contain {EMOTION_VECTOR_DIMENSIONS} values"
        )
    if any(
        not math.isfinite(value) or not 0 <= value <= 1
        for value in normalized
    ):
        raise ValueError(
            "emotion_vector values must be finite and between 0 and 1"
        )
    return normalized


def emotion_vector_fingerprint(vector: Sequence[float]) -> str:
    """Return a stable cache identity for a validated emotion vector."""

    normalized = validate_emotion_vector(vector)
    payload = json.dumps(normalized, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()[:12]


def index_tts_cache_identity(
    *,
    model_repo: str,
    model_revision: str,
    source_revision: str,
    reference_wav: Path,
) -> str:
    """Return a cache identity bound to model, code, and reference WAV bytes."""

    provenance = {
        "schema_version": INDEXTTS_CACHE_IDENTITY_VERSION,
        "model_repository": _required_identity_part("model_repo", model_repo),
        "model_revision": validate_immutable_revision(
            "model_revision",
            model_revision,
        ),
        "source_revision": validate_immutable_revision(
            "source_revision",
            source_revision,
        ),
        "reference_wav_sha256": _reference_wav_sha256(reference_wav),
    }
    payload = json.dumps(provenance, separators=(",", ":"), sort_keys=True)
    return "indextts-provenance-v1-" + hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()


def validate_reference_wav(reference_wav: Path) -> None:
    """Require a nonempty WAV whose complete declared audio data is readable."""

    if not reference_wav.is_file():
        raise ValueError(f"not a regular file: {reference_wav}")
    if reference_wav.stat().st_size <= 0:
        raise ValueError(f"file is empty: {reference_wav}")
    try:
        with wave.open(str(reference_wav), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_rate = wav_file.getframerate()
            frame_count = wav_file.getnframes()
            if channels <= 0 or sample_width <= 0 or frame_rate <= 0 or frame_count <= 0:
                raise ValueError(f"contains no decodable audio frames: {reference_wav}")
            bytes_per_frame = channels * sample_width
            remaining_frames = frame_count
            while remaining_frames:
                requested_frames = min(remaining_frames, 65_536)
                audio = wav_file.readframes(requested_frames)
                if len(audio) != requested_frames * bytes_per_frame:
                    raise ValueError(
                        f"contains truncated audio data: {reference_wav}"
                    )
                remaining_frames -= requested_frames
    except (EOFError, OSError, wave.Error) as exc:
        raise ValueError(f"cannot be decoded as WAV: {reference_wav}: {exc}") from exc


def validate_immutable_revision(name: str, value: object) -> str:
    """Return one lowercase full commit SHA or reject a mutable revision."""

    if (
        not isinstance(value, str)
        or value != value.strip()
        or FULL_REVISION_PATTERN.fullmatch(value) is None
    ):
        raise ValueError(f"{name} must be a lowercase full 40-character commit SHA")
    return value


def _required_identity_part(name: str, value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty")
    return normalized


def _reference_wav_sha256(reference_wav: Path) -> str:
    if not reference_wav.is_file():
        raise ValueError(f"reference_wav is not a regular file: {reference_wav}")
    if reference_wav.stat().st_size <= 0:
        raise ValueError(f"reference_wav is empty: {reference_wav}")
    digest = hashlib.sha256()
    with reference_wav.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fallback_status(edge_fallback_enabled: bool) -> str:
    if edge_fallback_enabled:
        return "using edge_tts fallback"
    return "edge_tts fallback disabled"


def _is_fatal_cuda_error(exc: Exception) -> bool:
    message = str(exc).casefold()
    return any(marker in message for marker in _FATAL_CUDA_ERROR_MARKERS)


def patch_transformers_tp_plan_bug() -> None:
    """Patch a Transformers 4.52.1 TP verifier crash hit by w2v-bert loading."""

    try:
        from transformers import modeling_utils
        from transformers.integrations import tensor_parallel
    except Exception:
        return

    original = getattr(tensor_parallel, "verify_tp_plan", None)
    if original is None or getattr(original, "_anki_builder_tp_patch", False):
        return

    def patched_verify_tp_plan(expected_keys: Any, tp_plan: Any) -> Any:
        try:
            return original(expected_keys, tp_plan)
        except ValueError as exc:
            if "too many values to unpack" not in str(exc):
                raise
            print(
                "  [indextts] ignored Transformers TP verifier bug while loading semantic model",
                flush=True,
            )
            return None

    patched_verify_tp_plan.__dict__["_anki_builder_tp_patch"] = True
    tensor_parallel.verify_tp_plan = patched_verify_tp_plan
    if getattr(modeling_utils, "verify_tp_plan", None) is original:
        modeling_utils.verify_tp_plan = patched_verify_tp_plan
