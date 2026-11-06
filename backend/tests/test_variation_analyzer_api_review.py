"""Read-only public API regression for variation axes, blockers and stock."""
import os
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

BASE_URL = (os.environ.get("REACT_APP_BACKEND_URL") or dotenv_values(Path('/app/frontend/.env'))['REACT_APP_BACKEND_URL']).rstrip('/')


def analyze(description):
    response = requests.post(f'{BASE_URL}/api/variations/analyze', json={'description': description}, timeout=30)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['ok'] is True
    assert [a['axis'] for a in result['axes']] == ['Cor', 'Tamanho', 'Modelo', 'Medida']
    assert isinstance(result['blockers'], list)
    assert all(isinstance(a['should_create'], bool) and a['decision_reason'] for a in result['axes'])
    return result, {a['axis']: a for a in result['axes']}


@pytest.mark.parametrize('description,expected', [
    ('Disponível nas cores: Roxo (08 und), Pink (03 und), Azul (02 und), Amarelo (esgotado)', {'Cor': {'Roxo':8,'Pink':3,'Azul':2,'Amarelo':0}}),
    ('Tamanho único. Cores disponíveis: Preto, Branco', {'Cor': {'Preto':None,'Branco':None}}),
    ('Medidas do produto: 20x30x10 cm. Peso: 500 g.', {}),
    ('Capacidades disponíveis: 500ml, 750ml, 1L', {'Medida': {'500ml':None,'750ml':None,'1L':None}}),
    ('Disponível na cor: Preto', {}),
    ('Modelos disponíveis: Dinossauro, Unicórnio, Astronauta', {'Modelo': {'Dinossauro':None,'Unicórnio':None,'Astronauta':None}}),
    ('Tamanhos disponíveis: P, M, G, GG', {'Tamanho': {'P':None,'M':None,'G':None,'GG':None}}),
    ('Modelos disponíveis: ABC-123, TZ-002, Preto', {}),
    ('Cores disponíveis: Preto, Branco. Tamanhos disponíveis: P, M, G', {'Cor':{'Preto':None,'Branco':None},'Tamanho':{'P':None,'M':None,'G':None}}),
    ('Disponível nas cores:\n-Roxo (08 und)\n-Pink (03 und)\n-Azul (02 und)\n-Amarelo (esgotado)\n-Preto (esgotado)\nMedidas do Produto: L: 10,5 x C: 10,5 x A: 26,5cm\nPeso: 650g', {'Cor':{'Roxo':8,'Pink':3,'Azul':2,'Amarelo':0,'Preto':0}}),
    ('Esse anúncio sai com 3 variações inclusas: ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un LILÁS — SKU ProdDP2026 142 un', {'Cor': {'Rosa':141,'Azul':144,'Lilás':142}}),
], ids=['stocks','unique_size','technical','capacity','single','models','sizes','skus','multi_axis','TZ002','Dropper'])
def test_core_api(description, expected):
    result, axes = analyze(description)
    assert {a['axis'] for a in result['axes'] if a['should_create']} == set(expected)
    for axis, options in expected.items():
        assert {o['value']:o['stock'] for o in axes[axis]['options']} == options
    assert result['should_create_any'] == bool(expected)


@pytest.mark.parametrize('description,axis,field,expected', [
    ('Cores: Azul, Verde. Tamanhos: P, M. Envio aleatório.', 'Tamanho', 'blocked', True),
    ('Cores: Azul, Verde. Modelos: Flor, Coração. Modelos enviados sortidos.', 'Cor', 'blocked', False),
    ('Cores: Azul, Verde. Envio conforme estoque.', 'Cor', 'blocked', True),
    ('Cores disponíveis:\nPreto\nRosa - Esgotado.\nVerde - Esgotado.', 'Cor', 'stocks', {'Preto':None,'Rosa':0,'Verde':0}),
    ('Cores disponíveis:\nAzul - 08 und\nRosa - 03 und', 'Cor', 'stocks', {'Azul':8,'Rosa':3}),
    ('Tamanhos disponíveis: P/M/G', 'Tamanho', 'values', ['P','M','G']),
    ('Capacidades disponíveis: 1.5 L, 2.5 L', 'Medida', 'values', ['1.5 L','2.5 L']),
    ('Modelos disponíveis:\nFlor\nGarantia: 90 dias', 'Modelo', 'should_create', False),
    ('Modelos disponíveis:\nFlor\nGarantia: vitalícia', 'Modelo', 'should_create', False),
    ('Cores disponíveis: Cinza com preto, Vermelho com preto', 'Cor', 'values', ['Cinza Com Preto','Vermelho Com Preto']),
], ids=['generic_scope','model_scope','short_stock_block','sold_out_suffix','dash_quantity','compact_sizes','decimal_capacities','section_boundary','text_section_boundary','compound_colors'])
def test_edge_api(description, axis, field, expected):
    _, axes = analyze(description)
    a = axes[axis]
    actual = ({o['value']:o['stock'] for o in a['options']} if field == 'stocks' else
              [o['value'] for o in a['options']] if field == 'values' else a[field])
    assert actual == expected, a


def test_invalid_payload_validation():
    response = requests.post(f'{BASE_URL}/api/variations/analyze', json={'description': ['invalid']}, timeout=30)
    assert response.status_code == 422
    assert response.json()['detail'][0]['loc'] == ['body', 'description']