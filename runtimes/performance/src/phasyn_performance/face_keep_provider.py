"""CPU components of face-keep restore: the single-character check and the face composite."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, override

from phasyn_components.errors import ComponentError
from phasyn_components.provider import (
    BaseProvider,
    Description,
    LoadContext,
    LoadResult,
    Port,
    RunContext,
    UnloadContext,
    settings_schema,
)
from phasyn_components.settings import normalize_recording
from phasyn_media.errors import MediaError
from phasyn_media.providers._failure import media_failure

from .capture import WEIGHTS, model_bytes


if TYPE_CHECKING:
    from .face_keep import HeadDetector


def _video(name: str, description: str) -> Port:
    return Port(name, "media.video.v1", transport="file", description=description)


class FaceKeepCheckProvider(BaseProvider):
    """Refuse a take that face-keep restore cannot protect, and pass a suitable take on unchanged."""

    provider_id: ClassVar[str] = "media.face_keep_check"
    label: ClassVar[str] = "Face-keep single-character check"
    detector: HeadDetector | None = None

    @classmethod
    def ports(cls) -> tuple[list[Port], list[Port]]:
        """Input and output ports of this provider."""
        return (
            [_video("video_file", "Take to restore")],
            [
                _video("video_file", "The same take, unchanged, once it passed"),
                Port(
                    "report",
                    "media.face_keep.v1",
                    transport="inline",
                    description="Measured head counts and face sizes",
                ),
            ],
        )

    @classmethod
    def describe(cls, settings: Mapping[str, Any] | None) -> Description:
        """Describe the ports and requirements without opening the model."""
        del settings
        inputs, outputs = cls.ports()
        available = find_spec("cv2") is not None
        return Description(
            provider_id=cls.provider_id,
            kind=cls.provider_id,
            label=cls.label,
            inputs=inputs,
            outputs=outputs,
            settings_schema=settings_schema(
                require_model_path=True, device_kinds=("cpu",)
            ),
            parameters_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            default_settings={
                "load": {
                    "device": {
                        "kind": "cpu",
                        "id": "cpu",
                        "resource_group": "cpu-performance",
                    },
                    "model_path": "/path/to/models/deepghs/" + WEIGHTS["head"][0],
                },
                "invoke": {},
                "recording": normalize_recording({"mode": "detailed"}),
            },
            available=available,
            unavailable_code=None if available else "PROVIDER_NOT_INSTALLED",
            unavailable_reason=None
            if available
            else "Install the performance CPU runtime providing cv2.",
            facts={
                "model_sha256": WEIGHTS["head"][2],
                "max_frames": 900,
                "single_character": True,
                "mode": cls.provider_id,
            },
        )

    @override
    def load(self, ctx: LoadContext) -> LoadResult:
        """Verify the configured head detector, then open it on CPU."""
        try:
            weights = model_bytes(Path(ctx.load["model_path"]), "head")
        except OSError as exc:
            raise ComponentError(
                "INVALID_ARGUMENT", "Unable to open the configured head detector."
            ) from exc
        detector: HeadDetector = import_module(
            "phasyn_performance.face_keep"
        ).HeadDetector(weights)
        self.detector = detector
        return LoadResult(
            effective_load=ctx.load,
            expanded_parts=ctx.expanded_parts,
            model_identity={"sha256": WEIGHTS["head"][2]},
            runtime_identity={"engine": detector.library},
        )

    @override
    def unload(self, ctx: UnloadContext) -> None:
        """Release the detector owned by this component."""
        del ctx
        if self.detector is not None:
            self.detector.close()
            self.detector = None

    def run(self, ctx: RunContext, detector: HeadDetector) -> None:
        """Run this provider's step."""
        import_module("phasyn_performance.face_keep").check(ctx, detector)

    def invoke(self, ctx: RunContext) -> None:
        """Run the step with the loaded detector."""
        if self.detector is None:
            raise ComponentError(
                "COMPONENT_NOT_READY", "Load the head detector before invoking it."
            )
        try:
            with ctx.recorder.phase("face_keep"):
                self.run(ctx, self.detector)
        except MediaError as exc:
            raise media_failure(ctx, exc, what="Face-keep step failed") from exc


class FaceKeepProvider(FaceKeepCheckProvider):
    """Paste the original take's faces back onto its restored version."""

    provider_id: ClassVar[str] = "media.face_keep"
    label: ClassVar[str] = "Face-keep composite (original face on the restored take)"

    @classmethod
    @override
    def ports(cls) -> tuple[list[Port], list[Port]]:
        """Input and output ports of this provider."""
        return (
            [
                _video("source_file", "Original take (its faces are kept)"),
                _video("video_file", "Restored version of the same take"),
            ],
            [
                Port("asset", "media.asset.v1", transport="inline"),
                _video("video_file", "Restored take with the original faces"),
            ],
        )

    @override
    def run(self, ctx: RunContext, detector: HeadDetector) -> None:
        """Run this provider's step."""
        import_module("phasyn_performance.face_keep").composite(ctx, detector)
