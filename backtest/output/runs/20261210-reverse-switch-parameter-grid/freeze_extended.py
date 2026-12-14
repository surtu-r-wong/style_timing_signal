"""Reuse the original read-only freeze, including its eligibility rules and QA."""
from pathlib import Path
import runpy
import pandas as pd

out=Path(__file__).resolve().parent
old=out.parent/'20261210-breadth-index-quadrants'
freeze=runpy.run_path(str(old/'freeze_inputs.py'))['freeze']
freeze.__globals__.update(OUT=out, HORIZONS=[1,5,10,20,40,60,120])
freeze()
old_breadth=pd.read_parquet(old/'stock_breadth.parquet')
new_breadth=pd.read_parquet(out/'stock_breadth.parquet')
pd.testing.assert_frame_equal(new_breadth[old_breadth.columns],old_breadth)
pd.testing.assert_frame_equal(pd.read_parquet(old/'index_closes.parquet'), pd.read_parquet(out/'index_closes.parquet'))
print('Shared index closes and legacy breadth fields match.',flush=True)
