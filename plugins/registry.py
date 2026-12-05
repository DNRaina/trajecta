from .bbh import BBHExactEvaluator
from .exact_text import ExactTextEvaluator
from .humaneval import HumanEvalHarnessEvaluator
from .math_numeric import MathNumericEvaluator

_PLUGINS = {
    item.identifier: item
    for item in (
        MathNumericEvaluator(),
        BBHExactEvaluator(),
        HumanEvalHarnessEvaluator(),
        ExactTextEvaluator(),
    )
}


def normalize_identifier(identifier: str) -> str:
    """Strip optional '/vN' version suffixes so legacy metadata resolves cleanly."""
    return identifier.split("/", 1)[0]


def get(identifier: str, **kwargs):
    """Return an evaluator instance for *identifier*, optionally configured."""
    key = normalize_identifier(identifier)
    if key not in _PLUGINS:
        raise KeyError(f"unknown evaluator plugin: {identifier}")
    if kwargs:
        return type(_PLUGINS[key])(**kwargs)
    return _PLUGINS[key]


def list_plugins():
    return [{"identifier": x.identifier, "version": x.version} for x in _PLUGINS.values()]
