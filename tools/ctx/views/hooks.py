"""Reads docs/codemap/hooks.tsv (retail boundary facts only). The table is derived by the gate (gate/crates/codemap/src/hooks.rs)."""
import csv

FIELDS = ['hook_address','patch_kind','stock_function','stock_name','description','stock_path',
          'phase','entry','preserves','callbacks','trust','module','source']


def read_hooks(root):
    path=root/'docs/codemap/hooks.tsv'
    if not path.exists(): return []
    with path.open(encoding='utf-8', newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        if reader.fieldnames!=FIELDS: raise ValueError('invalid hooks.tsv header')
        return list(reader)
