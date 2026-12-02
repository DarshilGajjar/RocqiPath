# Standalone workflow scripts

One single-file script per workflow, each runnable without installing
RocqiPath. Every script embeds verbatim copies of the RocqiPath modules its
workflow needs; install only the third-party packages listed in its docstring.

```bash
python rocqipath_count_cells.py cd8_slides/ --output-dir counts --label CD8
python rocqipath_align.py --help
```

These files are **generated**. Do not edit them: change `src/rocqipath`, then run
`python scripts/build_standalone.py`. CI runs `--check` (via
`tests/test_standalone_scripts.py`) and fails when a script is stale.
