"""The generated standalone scripts are current, parse, and match the golden snapshots."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.golden._calls import REQUIRES
from tests.golden.test_golden_workflows import _missing

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "standalone"
BUILDER = ROOT / "scripts" / "build_standalone.py"

# Golden case -> the standalone script whose embedded modules must reproduce it.
GOLDEN_SCRIPT = {
    "extract_tma": "extract_tma",
    "extract_patches": "extract_patches",
    "align_orb": "align",
    "stain_reinhard": "normalize_stain",
    "stain_macenko": "normalize_stain",
    "count_single": "count_cells",
    "count_batch": "count_cells",
    "count_pair": "count_cells",
    "overlay_markers": "overlay_markers",
    "compare": "compare",
}

# Runs in a fresh interpreter: load a script (installing its embedded rocqipath),
# run one golden case (through main() when via_cli), and print the snapshot plus
# where every loaded rocqipath module came from.
_RUNNER = r"""
import json, os, runpy, sys
script, name, root, via_cli = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
namespace = runpy.run_path(script, run_name="standalone")
sys.path.insert(0, os.getcwd())
import matplotlib
matplotlib.use("Agg")
from pathlib import Path
from tests.golden import _calls, _data as D
from tests.golden.test_golden_workflows import snapshot
root = Path(root)
os.chdir(root.parent)
if via_cli:
    mag = str(D.SOURCE_MAG)
    if name == "count_pair":
        d = D.make_count_slides(root)
        argv = [str(d["gt"]), "--compare-to", str(d["pred"]), "--dpi", "50", "--max-plots", "2",
                "--label", "CD8", "--source-magnification", mag,
                "--paired-source-magnification", mag, "--target-magnification", mag,
                "--patch-size", "256", "--min-cell-area", "20"]
    elif name == "compare":
        d = D.make_compare_slides(root)
        argv = [str(d["he"]), str(d["gt"]), str(d["pred"]), "--dpi", "50",
                "--title-reference", "HE", "--title-truth", "GT", "--title-prediction", "Pred",
                "--regions", "center", "--zooms", "detail:256", "--random-rois", "1",
                "--scale-bars", "--mpp", "0.5"]
    else:  # overlay_markers
        argv = [str(D.make_overlay_case(root)), "--base-marker", "he", "--dpi", "50",
                "--markers", '{"he": {"color": [0, 0, 255]}, "cd8": {"color": [255, 0, 0]}}',
                "--combinations", '[{"base": "he", "overlays": ["cd8"]}]']
    assert namespace["main"](argv + ["--output-dir", str(root / "out")]) == 0
    output_dir, returned = root / "out", {}
else:
    output_dir, returned = _calls.CALLS[name](root)
origins = sorted({getattr(m, "__file__", "") for k, m in sys.modules.items()
                  if k == "rocqipath" or k.startswith("rocqipath.")})
print(json.dumps({"snapshot": snapshot(output_dir, returned, root), "origins": origins}))
"""
# Golden cases the runner can also drive through the script's own main().
CLI_CASES = {"count_pair", "compare", "overlay_markers"}


def _scripts():
    return sorted(SCRIPTS.glob("rocqipath_*.py"))


def test_scripts_are_up_to_date():
    proc = subprocess.run([sys.executable, str(BUILDER), "--check"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.stem)
def test_script_help_exits_cleanly(script):
    proc = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "--output-dir" in proc.stdout


@pytest.mark.parametrize("name", sorted(GOLDEN_SCRIPT))
@pytest.mark.parametrize("via_cli", [False, True], ids=["library", "cli"])
def test_script_reproduces_golden(name, via_cli, tmp_path):
    if via_cli and name not in CLI_CASES:
        pytest.skip("no command-line variant for this case")
    missing = _missing(REQUIRES[name])
    if missing:
        pytest.skip(f"requires {', '.join(missing)}")
    root = tmp_path / "work"
    root.mkdir()
    script = SCRIPTS / f"rocqipath_{GOLDEN_SCRIPT[name]}.py"
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER, str(script), name, str(root), "1" if via_cli else "0"],
        capture_output=True, text=True, cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    # Nothing may come from an installed rocqipath: every module is the embedded copy.
    assert all(o.startswith("<rocqipath standalone") for o in report["origins"]), report["origins"]
    expected = json.loads((ROOT / "tests" / "golden" / "expected" / f"{name}.json").read_text())
    from tests.golden.test_golden_workflows import _differences

    actual = report["snapshot"]
    assert sorted(actual["files"]) == sorted(expected["files"])
    assert _differences(actual["files"], expected["files"]) == []
    if not via_cli:
        assert _differences(actual["returned"], expected["returned"]) == []
