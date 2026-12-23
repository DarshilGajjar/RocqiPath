# How to use RocqiPath — notebooks

Practical, editable walkthroughs of every workflow. Each notebook starts with
a **Parameters** cell; long-running steps sit behind `RUN_*` switches that
default to `False`, and small synthetic examples run straight away without
any private data.

| Notebook | Purpose | Extras |
|---|---|---|
| `00_Installation_and_API_Overview` | Environment check, the one calling pattern, settings, results | base |
| `01_Slide_Inspection_and_Magnification` | Open slides, resolve magnification, read exact regions | `extraction` |
| `02_WSI_and_TMA_Tissue_Extraction` | `rp.extract_tissue` and `rp.extract_tma` | `extraction` |
| `03_HnE_IHC_Alignment` | Pairing, dry run, VALIS/TIAToolbox alignment, QC | `valis` or `tia` |
| `04_Paired_Patch_Extraction_and_Reconstruction` | Matched patches straight from alignment; reconstruction | `extraction,viz` |
| `05_Stain_Normalization` | Train and apply Reinhard/Macenko/Vahadane | `stain` |
| `06_IHC_Quantification` | Positive and negative cells: single slide, cohort, real vs predicted | `cellpose` (or `ihc` without the model) |
| `07_Visualization_and_Quality_Control` | Patch QC, grid maps, marker overlays, comparison figures | `viz` |
| `08_End_to_End_HnE_CD8_Workflow` | Alignment → patches → normalization → counts, chained | combined |
| `09_TIAToolbox_WSI_Registration` | TIAToolbox's own WSI registration notebook, step by step (DFBR, B-spline), plus `backend="tia"` | `tia` (Python 3.11+) |

## Start Jupyter

From the repository root, with Python 3.10 or newer:

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[extraction,valis,cellpose,viz]"
python -m pip install jupyterlab
jupyter lab
```

Notebooks 05, 08 and 09 use TIAToolbox, which cannot share an environment with
VALIS. For them install `".[extraction,tia,stain,cellpose,viz]"` in a second
environment (Python 3.11+).

Put your slides under `data/` and results go to `results/`; both are ignored
by git. Synthetic examples write to `notebook_demo_outputs/`.

Every setting and function is documented in the package itself: `help(rp.quantify_ihc)`,
`help(rp.QuantifyIHCConfig)`.
