"""Installed reasoning resources must work without a checkout or runtime writes."""

from importlib import resources, util
from pathlib import Path

import pytest

from maus.python.analysis.bayesian_extractor import BayesianRuleExtractor
from maus.python.core.neural_symbolic_reasoner import NeuralSymbolicReasoner


def test_packaged_model_is_populated() -> None:
    model = resources.files('maus').joinpath('resources/bayes_tags.json')
    with resources.as_file(model) as path:
        extractor = BayesianRuleExtractor()
        assert extractor.load_model(path)
    assert extractor.total_docs > 0
    assert 'BerryTimeline' in extractor.label_to_count
    distribution = extractor.predict_distribution('timeline zoom levels')
    assert distribution
    assert sum(distribution.values()) == pytest.approx(1.0)


def test_reasoner_uses_packaged_model_without_training_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    def reject_io(*args: object, **kwargs: object) -> None:
        pytest.fail('Reasoner attempted runtime model training or persistence')

    monkeypatch.setattr(BayesianRuleExtractor, 'train_from_docs', reject_io)
    monkeypatch.setattr(BayesianRuleExtractor, 'save_model', reject_io)
    reasoner = NeuralSymbolicReasoner()
    assert reasoner.bayesian.total_docs > 0
    assert reasoner.bayesian.predict_distribution('timeline zoom levels')
    assert list(tmp_path.iterdir()) == []


def test_missing_packaged_model_fails_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resources, 'files', lambda package: tmp_path)
    with pytest.raises(RuntimeError, match='packaged Bayesian tag model'):
        NeuralSymbolicReasoner()
    assert list(tmp_path.iterdir()) == []


def test_seed_command_writes_explicit_package_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = Path(__file__).resolve().parents[1] / 'scripts/seed_bayes.py'
    spec = util.spec_from_file_location('seed_bayes_test', script)
    assert spec is not None and spec.loader is not None
    seed = util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    monkeypatch.setattr(seed, '__file__', str(tmp_path / 'scripts/seed_bayes.py'))
    # The command inserts its own checkout path; restore that process state.
    monkeypatch.syspath_prepend(str(tmp_path / 'src'))
    docs = tmp_path / 'Docs'
    docs.mkdir()
    (docs / 'timeline.md').write_text(
        '[#BerryTimeline] timeline zoom', encoding='utf-8'
    )
    assert seed.main() == 0
    extractor = BayesianRuleExtractor()
    assert extractor.load_model(tmp_path / 'src/maus/resources/bayes_tags.json')
    assert extractor.total_docs == 1
    assert extractor.predict_distribution('timeline') == {'BerryTimeline': 1.0}
    assert not (tmp_path / 'build').exists()
