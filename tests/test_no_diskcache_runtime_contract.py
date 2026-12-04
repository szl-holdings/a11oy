from __future__ import annotations
import ast
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
MODEL_CONSTRUCTORS=(ROOT/'a11oy_governed_cortex.py',ROOT/'szl_alloy_models.py',ROOT/'organs'/'amaru'/'src'/'chakras'/'chakra_3_solar'/'rimay_llamacpp_path.py')
def _llama_calls(path):
    tree=ast.parse(path.read_text(encoding='utf-8'),filename=str(path))
    return [node for node in ast.walk(tree) if isinstance(node,ast.Call) and ((isinstance(node.func,ast.Attribute) and node.func.attr=='Llama') or (isinstance(node.func,ast.Name) and node.func.id=='Llama'))]
def test_runtime_model_constructors_explicitly_disable_disk_cache():
    for path in MODEL_CONSTRUCTORS:
        calls=_llama_calls(path); assert calls,path
        for call in calls:
            cache=[kw for kw in call.keywords if kw.arg=='cache']; assert len(cache)==1,(path,ast.unparse(call))
            assert isinstance(cache[0].value,ast.Constant) and cache[0].value.value is None,(path,ast.unparse(call))
def test_runtime_sources_do_not_select_disk_cache():
    for path in MODEL_CONSTRUCTORS:
        source=path.read_text(encoding='utf-8'); assert 'LlamaDiskCache' not in source; assert 'cache_type' not in source
