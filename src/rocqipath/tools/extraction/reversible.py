"""Extract patch pairs and rebuild a whole slide from them.

`ReversiblePatchExtractor` is for the predict-and-stitch workflow: cut an H&E
slide and its aligned IHC slide into patches, let a model predict IHC patches
from the H&E patches, and stitch the predictions into one slide that can be
opened in a viewer.

1. `ReversiblePatchExtractor.run` extracts every case (the windows are cut by
   `rocqipath.tools.extraction.patches.save_case_patches`);
2. the model writes its predictions to
   ``<output_dir>/patch_extraction/<case>/predicted_ihc/``, keeping the patch
   number in the file name;
3. `ReversiblePatchExtractor.reconstruct_wsi` rebuilds the slide.

Expected input folders::

    <he_root>/<biomarker>/he/Sample_0001_he.tif
    <aligned_root>/<biomarker>/Sample_0001_he/*.ome.tif*
    <aligned_root>/Sample_0001_<biomarker>/*.ome.tif*      (or this layout)

`rocqipath.extract_patches` does step 1 for any file naming and is the better
choice when nothing has to be rebuilt.

"""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.io.discovery import find_aligned_wsi
from rocqipath.io.magnification import DEFAULT_TARGET_MAGNIFICATION, resolve_mpp
from rocqipath.io.slide import SlideReader
from rocqipath.tools.extraction.patches import save_case_patches
from rocqipath.tools.extraction.reconstruct import (
    assemble_canvas,
    finalize_canvas,
    index_patch_files,
    load_metadata,
    patch_directory,
    save_pyramid,
)


class ReversiblePatchExtractor:
    """Cut aligned H&E and IHC slides into patches that can be stitched back.

    Args:
        cfg (dict):
            Settings:

            - ``he_root`` (str): folder with ``<biomarker>/he/Sample_NNNN_he.tif``.
            - ``aligned_root`` (str): folder with the aligned IHC slides.
            - ``biomarker_folders`` (list of str): biomarkers to process.
            - ``output_dir`` (str): output root. Default ``"./output"``.
            - ``patch_size`` (int): patch edge in pixels. Default 256.
            - ``stride`` (int): step in pixels. Default ``patch_size``. A
              smaller step gives overlapping patches, which are averaged on
              reconstruction and hide the seams between predictions.
            - ``target_magnification`` (float): magnification of the patches,
              also accepted as ``magnification``. Default 20.
            - ``tissue_threshold`` (float): smallest tissue fraction of a kept
              patch. Default 0.9. Use 0 to rebuild the slide without white
              gaps.
            - ``reference_source_magnification`` and
              ``target_source_magnification`` (float): level-0 magnification
              of the H&E and the aligned slides, for files that do not record
              it.

    Raises:
        KeyError:
            If ``he_root`` or ``aligned_root`` is missing.
        ValueError:
            If ``biomarker_folders`` is missing or empty.

    Examples:
        >>> extractor = ReversiblePatchExtractor({  # doctest: +SKIP
        ...     "he_root": "slides", "aligned_root": "aligned",
        ...     "biomarker_folders": ["CD8"], "output_dir": "out"})
        >>> extractor.run()  # doctest: +SKIP
        >>> extractor.reconstruct_wsi(  # doctest: +SKIP
        ...     "Sample_0001_CD8", "CD8", "out", mode="predicted_ihc")

    """

    _HE_PAT = re.compile(r"^(Sample_\d{4})_he\.tiff?$", re.IGNORECASE)

    def __init__(self, cfg: Dict[str, Any]) -> None:
        """Read the settings and create the output folder."""
        self.cfg = cfg
        self.patch_size = int(cfg.get("patch_size", 256))
        self.stride = int(cfg.get("stride", self.patch_size))
        self.output_dir = os.path.abspath(cfg.get("output_dir", "./output"))
        self.he_root = os.path.abspath(cfg["he_root"])
        self.aligned_root = os.path.abspath(cfg["aligned_root"])
        self.target_magnification = float(
            cfg.get("target_magnification", cfg.get("magnification", DEFAULT_TARGET_MAGNIFICATION))
        )
        self.reference_source_magnification = cfg.get("reference_source_magnification")
        self.target_source_magnification = cfg.get("target_source_magnification")
        self.tissue_threshold = cfg.get("tissue_threshold", 0.9)
        if not cfg.get("biomarker_folders"):
            raise ValueError(
                "cfg['biomarker_folders'] is required: the list of biomarker folder names "
                "to process, for example ['CD8', 'CD31']."
            )
        self.biomarker_folders = cfg["biomarker_folders"]
        os.makedirs(self.output_dir, exist_ok=True)

    def _scan_he_cases(self) -> List[Tuple[str, str, str]]:
        """Find the H&E slides of every configured biomarker.

        Returns:
            List[Tuple[str, str, str]]:
                ``(sample_id, biomarker in upper case, path)``, sorted by
                biomarker and sample. A biomarker without a ``he`` folder is
                logged and skipped.

        """
        cases = []
        for biomarker in self.biomarker_folders:
            folder = os.path.join(self.he_root, biomarker, "he")
            if not os.path.isdir(folder):
                logger.warning(f"HE subfolder missing: {folder}")
                continue
            for name in os.listdir(folder):
                match = self._HE_PAT.match(name)
                if match:
                    cases.append((match.group(1), biomarker.upper(), os.path.join(folder, name)))
        return sorted(cases, key=lambda case: (case[1], case[0]))

    def _find_aligned_ihc(self, sample_id: str, biomarker: str) -> Optional[str]:
        """Find the aligned IHC slide of one sample.

        Args:
            sample_id (str):
                Sample, for example ``Sample_0001``.
            biomarker (str):
                Biomarker name.

        Returns:
            str or None:
                Path of the slide, or ``None`` when there is none.

        """
        return find_aligned_wsi(
            self.aligned_root,
            biomarker,
            sample_id,
            "he",
            priority_keywords=(biomarker.lower(), "ihc", "aligned"),
            sort_mode="lexical",
            resolve=False,
        )

    def extract_from_case(self, case_id: str, hne_path: str, marker_files: Dict[str, str]) -> None:
        """Extract the patches of one case.

        Args:
            case_id (str):
                Case name; files go to ``<output_dir>/patch_extraction/<case_id>``.
            hne_path (str):
                H&E slide. A window is kept when its H&E patch is tissue.
            marker_files (Dict[str, str]):
                Marker name mapped to its aligned slide. The same windows are
                saved from each.

        Raises:
            ValueError:
                If a slide's magnification is unknown.

        """
        with contextlib.ExitStack() as opened:
            reference = opened.enter_context(SlideReader(hne_path))
            reference.configure_magnification(
                self.target_magnification, self.reference_source_magnification
            )
            readers = {"he": reference}
            for marker, path in marker_files.items():
                readers[marker] = opened.enter_context(SlideReader(path))
                readers[marker].configure_magnification(
                    self.target_magnification, self.target_source_magnification
                )
            count = save_case_patches(
                case_id,
                readers,
                self.output_dir,
                patch_size=self.patch_size,
                stride=self.stride,
                tissue_threshold=self.tissue_threshold,
            )
        logger.info(f"{case_id}: {count} patches saved")

    def reconstruct_wsi(
        self,
        case_id: str,
        biomarker: str,
        output_path: str,
        mode: str = "he",
        split: str = "test",
    ) -> Dict[str, int]:
        """Stitch the patches of one case into a pyramidal TIFF.

        Windows that were not extracted are white. Overlapping patches are
        averaged. With ``tissue_threshold=0`` the H&E and marker slides are
        reproduced pixel for pixel at the extraction magnification.

        Args:
            case_id (str):
                Case to rebuild, for example ``Sample_0001_CD8``.
            biomarker (str):
                Marker whose patches are used when ``mode`` is neither ``"he"``
                nor ``"predicted_ihc"``.
            output_path (str):
                Folder that receives
                ``reconstructed_wsi/<case_id>_<mode>_pyramid.tif``.
            mode (str):
                ``"he"`` for the H&E patches, ``"predicted_ihc"`` for the files
                in the ``predicted_ihc`` subfolder, anything else (usually
                ``"ihc"``) for the marker patches.
            split (str):
                Not used.

        Returns:
            Dict[str, int]:
                Number of ``placed`` and ``missing`` patches. A missing patch
                leaves a white hole. When nothing could be placed, no file is
                written and an error is logged.

        Raises:
            FileNotFoundError:
                If the case was not extracted.

        """
        del split
        metadata = load_metadata(self, case_id)
        patches = metadata["patches"]
        patch_dir = patch_directory(self, case_id, mode)
        overlapping = metadata["stride"] < metadata["patch_size"]
        canvas, counts, placed, missing = assemble_canvas(
            metadata["dimensions"],
            patches,
            index_patch_files(patch_dir) if os.path.isdir(patch_dir) else {},
            case_id=case_id,
            tag="he" if mode.lower() in ("he", "predicted_ihc") else biomarker.lower(),
            mode=mode,
            overlapping=overlapping,
        )
        if not placed:
            logger.error(f"{case_id}: no {mode} patches found in {patch_dir}; nothing written")
            return {"placed": 0, "missing": missing}
        if missing:
            logger.warning(f"{case_id}: {missing} of {len(patches)} patches missing, left white")

        implied = resolve_mpp(None, None, metadata["target_magnification"])
        save_dir = os.path.join(output_path, "reconstructed_wsi")
        os.makedirs(save_dir, exist_ok=True)
        path = os.path.join(save_dir, f"{case_id}_{mode}_pyramid.tif")
        save_pyramid(
            finalize_canvas(canvas, counts, overlapping),
            path,
            (metadata.get("mpp_x", implied[0]), metadata.get("mpp_y", implied[1])),
        )
        logger.info(f"Saved {path} (placed={placed}, missing={missing})")
        return {"placed": placed, "missing": missing}

    def run(self) -> None:
        """Extract the patches of every case found under ``he_root``.

        Cases without an aligned IHC slide are logged and skipped. When no H&E
        slide is found an error is logged and nothing is done.

        """
        cases = self._scan_he_cases()
        if not cases:
            logger.error("No HE files found. Check he_root and biomarker_folders.")
        skipped = 0
        for sample_id, biomarker, he_path in tqdm(cases, desc="Processing cases", unit="case"):
            case_id = f"{sample_id}_{biomarker}"
            aligned = self._find_aligned_ihc(sample_id, biomarker)
            if aligned is None:
                logger.error(f"{case_id}: aligned IHC not found, skipped")
                skipped += 1
                continue
            self.extract_from_case(case_id, he_path, {biomarker.lower(): aligned})
        logger.info(f"Processed: {len(cases) - skipped}, skipped: {skipped}")


__all__ = ["ReversiblePatchExtractor"]
