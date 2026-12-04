from .bbh import BBHExactEvaluator
from .humaneval import HumanEvalHarnessEvaluator
from .math_numeric import MathNumericEvaluator

_PLUGINS = {item.identifier: item for item in (MathNumericEvaluator(), BBHExactEvaluator(), HumanEvalHarnessEvaluator())}
def get(identifier): return _PLUGINS[identifier]
def list_plugins(): return [{"identifier":x.identifier,"version":x.version} for x in _PLUGINS.values()]
