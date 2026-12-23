"""Pair slides, register each pair, export it and record how well it went.

`rocqipath.align` runs this. For a folder input:

1. Find the pair folders (``cd8/`` with ``cd8/reference/`` and
   ``cd8/moving/``) and match slides by the sample ID in their file names.
2. Register each pair with the configured backend
   (`rocqipath.tools.registration.registrar.WSIRegistrar`).
3. Export the moving slide on the reference slide's pixel grid.
4. Write a manifest beside it with its magnification, pixel size and
   registration quality.
5. Optionally draw a center-patch QC figure.

A pair that fails is logged and listed in ``failed``; the others continue.
Every run registers every pair again and overwrites its files.

Files, per pair, in ``<output_dir>/alignment/<sample>_<pair>/``:

- ``<case>_aligned_moving.ome.tiff`` and ``<case>_aligned_moving_manifest.json``
- ``<backend>_registration_*.png`` QC pictures
- ``<case>_center_qc.png`` when ``qc_enabled``
- ``<backend>/`` intermediate files, unless ``valis__keep_diagnostics=False``

"""

from __future__ import annotations

import json
import re
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.io.discovery import (
    build_sample_pairs,
    discover_pair_folders,
    ensure_directory,
    index_pair_folder,
)
from rocqipath.io.naming import build_filename_pattern, parse_wsi_filename
from rocqipath.io.output import OutputLayout
from rocqipath.io.slide import image_base_name
from rocqipath.tools.registration.config import AlignConfig
from rocqipath.tools.registration.export import reference_mpp
from rocqipath.tools.registration.models import AlignedCaseResult, CaseContext
from rocqipath.tools.registration.quality import qc_center_patch_side_by_side
from rocqipath.tools.registration.registrar import WSIRegistrar, registrar_settings
from rocqipath.utils.exceptions import ExtractionError

__all__ = [
    "AlignConfig",
    "CaseContext",
    "AlignedCaseResult",
    "build_filename_pattern",
    "discover_pair_folders",
    "parse_wsi_filename",
    "index_pair_folder",
    "build_sample_pairs",
    "qc_center_patch_side_by_side",
    "AlignmentProcessor",
    "align_pair",
]


def _aligned_wsi_facts(registrar: WSIRegistrar, aligned_path: str, level: int) -> Dict[str, Any]:
    """Describe an aligned slide for its manifest.

    The aligned slide lies on the reference slide's grid, so its magnification
    and pixel size are the reference slide's at the exported level.

    Args:
        registrar (WSIRegistrar):
            Registrar that produced the slide.
        aligned_path (str):
            The aligned OME-TIFF.
        level (int):
            Reference pyramid level it was exported at.

    Returns:
        dict:
            ``output_magnification`` (read back by
            `rocqipath.io.slide.SlideReader`), ``output_mpp_x``,
            ``output_mpp_y`` and ``output_mpp_source``, how they were derived,
            both paths and the four ``quality_*`` values.

    """
    downsample = float(registrar.slide_ref.level_downsamples[level])
    base = registrar.ref_magnification_plan.base_magnification
    mpp_x, mpp_y, mpp_source = reference_mpp(registrar)
    return {
        "output_magnification": base / downsample,
        "output_mpp_x": mpp_x * downsample,
        "output_mpp_y": mpp_y * downsample,
        "output_mpp_source": mpp_source,
        "alignment_target_magnification": float(registrar.config["target_magnification"]),
        "aligned_wsi_level": level,
        "reference_base_magnification": base,
        "reference_level_downsample": downsample,
        "reference_path": registrar.path_ref,
        "aligned_path": aligned_path,
        **registrar.quality,
    }


class AlignmentProcessor:
    """Align every slide pair of a folder, or pairs given one by one.

    Creating it compiles the filename pattern, creates ``output_dir`` and looks
    for pair folders. A folder without any is only a warning, and `run` then
    returns an empty list.

    Args:
        input_dir (str or pathlib.Path or None):
            Existing folder containing the pair folders. ``None`` skips the
            search, for aligning explicit pairs with `process_case`.
        output_dir (str or pathlib.Path):
            Output root; created when missing.
        config (AlignConfig):
            Alignment settings.

    Attributes:
        pair_folders (list of str):
            Pair-folder names `run` will process.
        failed (list of dict):
            ``{"case_id", "reason"}`` for each pair `run` could not align.

    Raises:
        FileNotFoundError:
            If ``input_dir`` does not exist.

    """

    def __init__(
        self,
        input_dir: Union[str, Path, None],
        output_dir: Union[str, Path],
        config: AlignConfig,
    ) -> None:
        """Resolve the folders, compile the filename pattern and find pair folders."""
        self.cfg = config

        self.output_dir = ensure_directory(output_dir, create=True)
        self.failed: List[dict] = []
        self._pattern = re.compile(config.filename_pattern, re.IGNORECASE)
        if input_dir is None:
            self.input_dir = None
            self.pair_folders: List[str] = []
            return
        self.input_dir = ensure_directory(input_dir, create=False)

        self.pair_folders: List[str] = config.pair_folders or discover_pair_folders(
            self.input_dir, config.reference_name, config.moving_name
        )
        if not self.pair_folders:
            logger.warning(
                "No alignment pair folders found under: %s\n"
                "Each pair folder must have a '%s/' and/or '%s/' subdirectory.",
                self.input_dir,
                config.reference_name,
                config.moving_name,
            )

    def align_case(self, case: CaseContext, output_root: Union[str, Path]) -> AlignedCaseResult:
        """Register one pair, export the aligned slide and write its manifest.

        Args:
            case (CaseContext):
                The pair to align.
            output_root (str or pathlib.Path):
                Output root; files go to ``<output_root>/alignment/<case_id>/``.

        Returns:
            AlignedCaseResult:
                The aligned pair with its registrar still open; the caller
                closes it. In a dry run there is no registrar.

        Raises:
            Exception:
                Whatever registration or export raised; the slides are closed
                first.

        """
        if self.cfg.dry_run:
            return AlignedCaseResult(case=case, registrar=None, thumb=None, valid_grids=[])

        registrar = WSIRegistrar(
            case.reference_file,
            case.moving_file,
            registrar_settings(self.cfg, output_root, case.case_id),
            valis_cfg=self.cfg.valis,
        )
        try:
            registrar.register_slides(method=self.cfg.backend)
            thumb, valid_grids = registrar.generate_grid_map()
            aligned_path = registrar.save_aligned_wsi(
                level=self.cfg.aligned_wsi_level,
                output_path=str(
                    Path(registrar.output_dir) / f"{case.case_id}_aligned_moving.ome.tiff"
                ),
            )
            facts = _aligned_wsi_facts(registrar, aligned_path, self.cfg.aligned_wsi_level)
            # SlideReader looks for the manifest under this name.
            manifest_path = Path(aligned_path).with_name(
                f"{image_base_name(Path(aligned_path))}_manifest.json"
            )
            manifest_path.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
        except Exception:
            registrar.close()
            raise

        return AlignedCaseResult(
            case=case,
            registrar=registrar,
            thumb=thumb,
            valid_grids=valid_grids,
            aligned_moving_path=aligned_path,
            manifest_path=manifest_path,
            magnification=facts["output_magnification"],
            quality=registrar.quality,
        )

    def process_case(
        self,
        case: CaseContext,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> AlignedCaseResult:
        """Align one pair, draw its QC figure when enabled, then close its slides.

        Args:
            case (CaseContext):
                The pair to align.
            on_status (callable, optional):
                Receives short progress labels (``"qc"``).

        Returns:
            AlignedCaseResult:
                The aligned pair; its registrar is already closed.

        Raises:
            Exception:
                Whatever registration or export raised. QC figure failures are
                only logged.

        """
        aligned = self.align_case(case, self.output_dir)
        if aligned.registrar is None:
            return aligned
        aligned.registrar.close()
        if self.cfg.qc_enabled:
            if on_status is not None:
                on_status("qc")
            qc_root = Path(self.cfg.qc_output_dir or aligned.registrar.output_dir)
            try:
                aligned.qc_path = qc_center_patch_side_by_side(
                    reference_path=case.reference_file,
                    moving_path=aligned.aligned_moving_path,
                    out_png=str(qc_root / f"{case.case_id}_center_qc.png"),
                    reference_level=self.cfg.qc_reference_level,
                    patch_size=self.cfg.qc_patch_size,
                    reference_read_level=self.cfg.qc_reference_read_level,
                    moving_read_level=self.cfg.qc_moving_read_level,
                    title=case.case_id,
                    dpi=self.cfg.qc_dpi,
                )
            except Exception as exc:
                logger.warning(f"[QC WARN] {case.case_id}: {exc}")
        return aligned

    def run(self) -> List[AlignedCaseResult]:
        """Align every pair of every pair folder.

        Returns:
            list of AlignedCaseResult:
                One entry per aligned pair, empty in a dry run. Pairs that
                failed are in ``failed``.

        Raises:
            ExtractionError:
                If there were pairs and every one of them failed.

        """
        all_results: List[AlignedCaseResult] = []
        total_ok = total_fail = 0

        for pair_name in self.pair_folders:
            pair_path = self.input_dir / pair_name
            if not pair_path.is_dir():
                logger.error(f"Alignment pair folder not found: {pair_path}")
                continue

            module_out = OutputLayout(self.output_dir).module_dir("alignment")
            logger.info(f"Pair folder: {pair_name}  →  {module_out}")

            index = index_pair_folder(
                pair_path,
                self._pattern,
                reference_name=self.cfg.reference_name,
                moving_name=self.cfg.moving_name,
            )
            pairs = build_sample_pairs(index)

            if not pairs:
                logger.error(
                    f"No complete {self.cfg.reference_name}/{self.cfg.moving_name} "
                    f"pairs found in {pair_path}"
                )
                continue

            ok = fail = 0

            with tqdm(pairs, desc=f"Aligning {pair_name}", unit="pair") as pbar:
                for sample_id, reference_path, moving_path in pbar:
                    case_id = f"{sample_id}_{pair_name.lower()}"
                    pbar.set_description(f"{pair_name} | {sample_id}")

                    case = CaseContext(
                        case_id=case_id,
                        sample_id=sample_id,
                        pair_name=pair_name,
                        reference_file=reference_path,
                        moving_file=moving_path,
                    )

                    if self.cfg.dry_run:
                        logger.info(
                            f"[DRY RUN] {case_id}"
                            f"  {self.cfg.reference_name}={reference_path}"
                            f"  {self.cfg.moving_name}={moving_path}"
                        )
                        ok += 1
                        continue

                    try:
                        pbar.set_postfix(status="registering")
                        aligned = self.process_case(
                            case, on_status=lambda status: pbar.set_postfix(status=status)
                        )
                        all_results.append(aligned)
                        ok += 1
                        logger.info(f"[OK] {case_id}")
                    except Exception as exc:
                        # format_exc() works with stdlib logging and loguru alike.
                        logger.error(f"[FAIL] {case_id}: {exc}\n{traceback.format_exc()}")
                        self.failed.append({"case_id": case_id, "reason": str(exc)})
                        fail += 1
                    finally:
                        pbar.set_postfix(status="done")

            total_ok += ok
            total_fail += fail
            logger.info(f"{pair_name} — ok={ok}  failed={fail}")

        logger.info(f"Alignment complete — total ok={total_ok}  failed={total_fail}")
        if self.failed and not all_results:
            details = "; ".join(f"{f['case_id']}: {f['reason']}" for f in self.failed)
            raise ExtractionError(f"Alignment failed for every pair ({details})")
        return all_results


def align_pair(
    reference: Union[str, Path],
    moving: Union[str, Path],
    output_dir: Union[str, Path],
    config: AlignConfig,
) -> AlignedCaseResult:
    """Register one moving slide onto one reference slide.

    The sample ID comes from ``filename_pattern`` when the reference name
    matches it, otherwise from the text before the reference file's first
    underscore. Outputs go to ``<output_dir>/alignment/<sample>_<moving_name>/``.

    Args:
        reference (str or pathlib.Path):
            Reference (fixed) slide.
        moving (str or pathlib.Path):
            Slide that is moved onto it.
        output_dir (str or pathlib.Path):
            Output root.
        config (AlignConfig):
            Alignment settings; ``pair_folders`` is ignored.

    Returns:
        AlignedCaseResult:
            The aligned pair; its registrar is already closed.

    Raises:
        Exception:
            Whatever registration or export raised.

    """
    processor = AlignmentProcessor(None, output_dir, config)
    parsed = parse_wsi_filename(Path(reference).name, processor._pattern)
    sample_id = parsed[0] if parsed else None
    case = CaseContext.from_paths(str(reference), str(moving), config.moving_name, sample_id=sample_id)
    if config.dry_run:
        logger.info(f"[DRY RUN] {case.case_id}  reference={reference}  moving={moving}")
    return processor.process_case(case)
