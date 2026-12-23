![RocqiPath pathology image-analysis workflow](assets/rocqipath-banner.jpg)

# RocqiPath

Whole-slide image processing for computational pathology: cut out tissue
and TMA cores, align IHC slides onto H&E, extract matched patch pairs,
normalize stains, quantify IHC (positive and negative cells), and make QC and publication
figures.

```python
import rocqipath as rp

aligned = rp.align("pairs/", "results/aligned")
patches = rp.extract_patches(aligned, "results/patches", patch_size=512)
counts = rp.quantify_ihc(aligned, "results/counts", label="CD8")
```

Every workflow is called the same way, `rp.<workflow>(inputs, output_dir, **settings)`,
and returns a `Result` listing the files it produced. A workflow's result, or
its output folder, can be the next workflow's input.

| Workflow | Command | What it does |
|---|---|---|
| `rp.extract_tissue` | `rocqipath extract-tissue` | Cut each piece of tissue out of whole-slide images |
| `rp.extract_tma` | `rocqipath extract-tma` | Cut TMA cores out of H&E and matching IHC slides |
| `rp.align` | `rocqipath align` | Register IHC slides onto H&E (VALIS or TIAToolbox) |
| `rp.extract_patches` | `rocqipath extract-patches` | Pixel-matched H&E/IHC patch pairs |
| `rp.train_stain_normalizer`, `rp.normalize_stain` | `rocqipath train-stain-normalizer`, `normalize-stain` | Reinhard, Macenko or Vahadane |
| `rp.quantify_ihc` | `rocqipath quantify-ihc` | IHC quantification: positive and negative cells, percentage and density with Cellpose, or real-vs-predicted comparison |
| `rp.compare` | `rocqipath compare` | H&E / true IHC / predicted IHC figures |
| `rp.overlay_markers` | `rocqipath overlay-markers` | Several IHC markers as colored masks |

## Install

RocqiPath needs 64-bit Python 3.10 or newer. Install the extras for the
workflows you use:

```console
git clone https://github.com/DarshilGajjar/RocqiPath.git
cd RocqiPath
python -m pip install -e ".[extraction,valis,cellpose,viz]"
```

`rp.align` uses VALIS by default, which needs the `valis` extra. VALIS and TIAToolbox
need different NumPy versions and cannot share an environment. For stain normalization
(`stain`) or the TIAToolbox tissue model (`semantic`), make a second environment with
`".[extraction,tia,stain,semantic,cellpose,viz]"` (Python 3.11+); there, align with
`backend="tia"`. `rp.quantify_ihc` uses Cellpose by default (`cellpose` extra; about 1.2 GB
of weights are downloaded on first use, and a GPU is strongly advised); with only `ihc`
installed, pass `detector="threshold"`, which finds positive cells only. OpenSlide
and libvips are native libraries; `python -m pip install openslide-bin "pyvips[binary]"`
installs both if your system does not. The `pyvips[binary]` wheel reads SVS and
TIFF only; to cut regions or cores from MRXS, SCN, VMS or NDPI slides, install libvips
with OpenSlide support from your system or conda-forge. `rocqipath list` shows what is ready.

## Use

- **Python** — `import rocqipath as rp`; every setting is a documented field of
  the workflow's config class (`help(rp.AlignConfig)`).
- **Command line** — `rocqipath <workflow> INPUT… OUTPUT --setting value`;
  `--help` for common settings, `--help-all` for every one, `--config file.toml`.
  If the command is not found, `python -m rocqipath` does the same.
  Warnings are hidden and errors shown; `--debug`, or `rp.set_log_level("INFO")` in
  Python, shows the warnings.
- **Paired study** — `rocqipath init CD8study CD8` makes the folders for H&E, IHC and
  predicted slides; `rocqipath check CD8study` then reports file names `align` would skip,
  samples without a partner, unknown magnification and missing tools, and prints the
  `align` command to run next. Name slides `case01_he.svs` and `case01_ihc.svs`; links to
  slides stored elsewhere work.
- **Notebooks** — [`how_to_use/`](how_to_use/README.md) walks through every workflow.

## Documentation

Everything is documented inside the modules, in Google-style docstrings with
arguments, units, return values, errors and examples:

```python
help(rp.quantify_ihc)          # a workflow: inputs, outputs, examples
help(rp.QuantifyIHCConfig)     # every setting, its unit and its effect
help("rocqipath.analysis.ihc.quantifier")   # how cells are found and classified, step by step
```

Three rules hold for every workflow:

- **Magnification** is an objective (`20.0` means 20x), never a pyramid level. It is
  looked up in this order: the `source_magnification` setting, the slide's own metadata, the
  manifest RocqiPath wrote beside the file. Leave the setting empty unless the
  metadata is missing or wrong, because it overrides the file.
- **Pixel size** from a file is used only when it fits the objective; otherwise the
  objective decides (0.2528 µm/px at 40x) and the results say so in `mpp_source`.
- **Problems are not hidden.** A run in which nothing worked raises an error. Inputs that failed
  are listed in `result.summary["failed"]`, poor alignments in `summary["low_quality"]`.

## Safety

Whole-slide images and filenames may contain patient information. Keep data
outside the repository and do not attach it to public issues.

## License

No license has been selected yet. See [LICENSE](LICENSE) for the current terms.
