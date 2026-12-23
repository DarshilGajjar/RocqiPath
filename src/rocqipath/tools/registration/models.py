"""Records passed around the alignment pipeline.

`CaseContext` says which two slides form a pair; `AlignedCaseResult` says what
came out of registering them.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class CaseContext:
    """One reference/moving slide pair.

    Args:
        case_id (str):
            ``<sample_id>_<pair_name>``; names the output folder and files.
        sample_id (str):
            Patient, block or slide identifier shared by both slides.
        pair_name (str):
            Pair folder name, for example ``"cd8"``.
        reference_file (str):
            Path to the reference slide.
        moving_file (str):
            Path to the slide that is moved onto it.

    """

    case_id: str
    sample_id: str
    pair_name: str
    reference_file: str
    moving_file: str

    @classmethod
    def from_paths(
        cls,
        reference_path: str,
        moving_path: str,
        pair_name: str,
        *,
        sample_id: Optional[str] = None,
    ) -> "CaseContext":
        """Construct a case context from reference and moving paths.

        When *sample_id* is omitted it is derived from the reference filename
        stem (everything before the first ``_``).

        Args:
            reference_path (str):
                Reference slide; stored as an absolute path.
            moving_path (str):
                Moving slide; stored as an absolute path.
            pair_name (str):
                Pair folder name; lowercased in ``case_id``.
            sample_id (Optional[str]):
                Sample ID; ``None`` takes the reference file stem up to the first ``_``.

        Returns:
            CaseContext:
                Context with ``case_id`` ``<sample_id>_<pair_name>``.

        """
        if sample_id is None:
            sample_id = Path(reference_path).stem.split("_")[0]
        return cls(
            case_id=f"{sample_id}_{pair_name.lower()}",
            sample_id=sample_id,
            pair_name=pair_name,
            reference_file=str(Path(reference_path).resolve()),
            moving_file=str(Path(moving_path).resolve()),
        )


@dataclass
class AlignedCaseResult:
    """Outcome of aligning one slide pair.

    Args:
        case (CaseContext):
            The pair.
        registrar (WSIRegistrar or None):
            The registrar that aligned it; ``None`` in a dry run.
        thumb (PIL.Image.Image or None):
            Thumbnail the tissue grid was found on.
        valid_grids (list of int):
            Row-major indices of the grid cells holding tissue.
        aligned_moving_path (str, optional):
            The aligned slide; ``None`` in a dry run.
        manifest_path (pathlib.Path, optional):
            The ``_manifest.json`` beside it.
        magnification (float, optional):
            Magnification of the aligned slide's pixels.
        quality (dict):
            ``quality_score``, ``quality_metric``, ``quality_threshold`` and
            ``quality_ok`` (see `rocqipath.tools.registration.quality`).
        qc_path (str, optional):
            Center-patch QC figure, when one was made.

    """

    case: CaseContext
    registrar: Any
    thumb: Any
    valid_grids: List[int]
    aligned_moving_path: Optional[str] = None
    manifest_path: Optional[Path] = None
    magnification: Optional[float] = None
    quality: Dict[str, Any] = field(default_factory=dict)
    qc_path: Optional[str] = None
