"""Final read-only public API checks for every blocker axis and compact inline headers."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_variation_analyzer_api_review import analyze


INLINE = 'Cores: Preto, Branco. Tamanhos: P/M/G/GG. Modelos: Flor, Coração. Capacidades: 500ml/750ml/1L'


def test_inline_compact_all_axes():
    result, axes = analyze(INLINE)
    assert result['summary'] == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
    assert {name: [o['value'] for o in axis['options']] for name, axis in axes.items()} == {
        'Cor': ['Preto', 'Branco'], 'Tamanho': ['P', 'M', 'G', 'GG'],
        'Modelo': ['Flor', 'Coração'], 'Medida': ['500ml', '750ml', '1L'],
    }


def test_generic_blocks_every_axis():
    result, axes = analyze(INLINE + '. Envio aleatório.')
    assert result['should_create_any'] is False
    assert all(a['blocked'] and not a['should_create'] for a in axes.values())
    assert any(b['scope'] == 'all' for b in result['blockers'])


@pytest.mark.parametrize('clause,blocked', [
    ('As cores serão enviadas conforme estoque.', 'Cor'),
    ('Os tamanhos serão enviados conforme estoque.', 'Tamanho'),
    ('Modelos enviados sortidos.', 'Modelo'),
    ('As capacidades serão enviadas conforme estoque.', 'Medida'),
    ('Tamanho único.', 'Tamanho'),
])
def test_specific_only_blocks_named_axis(clause, blocked):
    _, axes = analyze(INLINE + '. ' + clause)
    assert {n for n, a in axes.items() if a['blocked']} == {blocked}
    assert {n for n, a in axes.items() if a['should_create']} == set(axes) - {blocked}