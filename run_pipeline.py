"""Run the medallion pipeline locally, in order, and save each notebook with its outputs.

    python run_pipeline.py                  # all notebooks
    python run_pipeline.py 04 05            # only notebooks whose name starts with 04 or 05

In Microsoft Fabric the same notebooks are chained with a Data Pipeline instead (see README).
"""
import pathlib
import sys
import time

import nbformat
from nbclient import NotebookClient

NOTEBOOK_DIR = pathlib.Path(__file__).parent / "notebooks"
only = sys.argv[1:]

for path in sorted(NOTEBOOK_DIR.glob("[0-9]*.ipynb")):
    if only and not any(path.name.startswith(prefix) for prefix in only):
        continue
    print(f"> {path.name} ...", end=" ", flush=True)
    started = time.time()
    nb = nbformat.read(path, as_version=4)
    try:
        NotebookClient(nb, timeout=3600, kernel_name="python3", resources={"metadata": {"path": str(NOTEBOOK_DIR)}}).execute()
    finally:
        # Drop JVM start-up chatter (stderr) so the saved notebook only shows real results.
        for cell in nb.cells:
            if cell.cell_type == "code":
                cell["outputs"] = [
                    o for o in cell.get("outputs", [])
                    if not (o.get("output_type") == "stream"
                            and (o.get("name") == "stderr" or o.get("text", "").startswith(":: loading settings")))
                ]
        nbformat.write(nb, path)
    print(f"done in {time.time() - started:.0f}s")

print("Pipeline finished.")
