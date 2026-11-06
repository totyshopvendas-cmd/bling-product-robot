import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from variation_detector import analyze_variations


def axis(result, name):
    return next(a for a in result.axes if a.axis == name)


def values(result, name):
    return [o.value for o in axis(result, name).options]


def test_01_cor_com_quantidades_e_esgotado():
    r = analyze_variations("Disponível nas cores: Roxo (08 und), Pink (03 und), Amarelo (esgotado)")
    cor = axis(r, "Cor")
    assert cor.should_create is True
    assert values(r, "Cor") == ["Roxo", "Pink", "Amarelo"]
    stocks = {o.value: o.stock for o in cor.options}
    assert stocks == {"Roxo": 8, "Pink": 3, "Amarelo": 0}


def test_02_envio_conforme_estoque_bloqueia_cor():
    r = analyze_variations("Cores disponíveis: Azul, Rosa, Preto. As cores serão enviadas conforme disponibilidade do estoque.")
    cor = axis(r, "Cor")
    assert cor.should_create is False
    assert cor.blocked is True
    assert "disponibilidade" in cor.block_reason


def test_03_tamanho_unico_bloqueia_so_tamanho_mas_mantem_cor():
    r = analyze_variations("Tamanho único. Disponível nas cores: Preto, Branco")
    assert axis(r, "Tamanho").should_create is False
    assert axis(r, "Tamanho").blocked is True
    assert axis(r, "Cor").should_create is True


def test_04_medidas_tecnicas_nao_sao_variacao():
    r = analyze_variations("Medidas do produto: 20x30x10 cm. Peso: 500 g.")
    assert axis(r, "Medida").should_create is False


def test_05_capacidades_com_duas_opcoes_sao_medida():
    r = analyze_variations("Capacidades disponíveis: 500 ml, 750 ml, 1 L")
    assert axis(r, "Medida").should_create is True
    assert values(r, "Medida") == ["500 ml", "750 ml", "1 L"]


def test_06_uma_opcao_nao_vira_variacao():
    r = analyze_variations("Disponível na cor: Preto")
    assert axis(r, "Cor").should_create is False
    assert "apenas 1" in axis(r, "Cor").decision_reason


def test_07_modelos_escolhiveis():
    r = analyze_variations("Modelos disponíveis: Dinossauro, Unicórnio, Astronauta")
    assert axis(r, "Modelo").should_create is True
    assert values(r, "Modelo") == ["Dinossauro", "Unicórnio", "Astronauta"]


def test_08_modelo_sortido_bloqueia_modelo():
    r = analyze_variations("Modelos disponíveis: Flor, Coração. Modelo enviado sortido, a escolha fica a critério da loja.")
    assert axis(r, "Modelo").should_create is False
    assert axis(r, "Modelo").blocked is True


def test_09_tamanhos_escolhiveis():
    r = analyze_variations("Tamanhos disponíveis: P, M, G, GG")
    assert axis(r, "Tamanho").should_create is True
    assert values(r, "Tamanho") == ["P", "M", "G", "GG"]


def test_10_skus_nao_viram_modelos():
    r = analyze_variations("Modelos disponíveis: ABC-123, TZ-002, Preto")
    assert axis(r, "Modelo").should_create is False
    assert any("SKU" in i or "código" in i for i in axis(r, "Modelo").ignored)


def test_11_generico_aleatorio_bloqueia_todos():
    r = analyze_variations("Disponível nas cores: Azul, Verde. Envio aleatório, sem opção de escolha.")
    assert all(a.should_create is False for a in r.axes)
    assert axis(r, "Cor").blocked is True


def test_12_cor_unica_bloqueia_cor():
    r = analyze_variations("Cor única: Preto. Tamanhos disponíveis: P, M")
    assert axis(r, "Cor").blocked is True
    assert axis(r, "Tamanho").should_create is True


def test_13_composto_cores_maiusculas():
    r = analyze_variations("Cores disponíveis: AZUL CLARO, ROSA ESCURO, VERDE MILITAR")
    assert axis(r, "Cor").should_create is True
    assert values(r, "Cor") == ["Azul Claro", "Rosa Escuro", "Verde Militar"]


def test_14_peso_unitario_nao_medida_variacao():
    r = analyze_variations("Peso do produto: 500 g. Medidas: 10x20x30 cm.")
    assert axis(r, "Medida").should_create is False


def test_15_multieixo_cor_e_tamanho():
    r = analyze_variations("Cores disponíveis: Preto, Branco. Tamanhos disponíveis: P, M, G")
    assert axis(r, "Cor").should_create is True
    assert axis(r, "Tamanho").should_create is True
    assert axis(r, "Modelo").should_create is False


def test_real_tz002_quantidades():
    raw = """
    Disponível nas cores:
    -Roxo (08 und)
    -Pink (03 und)
    -Azul (02 und)
    -Branco (08 und)
    -Ciano (08 und)
    -Cinza (02 und)
    -Amarelo (esgotado)
    -Preto (esgotado)
    Medidas do Produto: L: 10,5 x C: 10,5 x A: 26,5cm
    Peso do Produto: 650g
    """
    r = analyze_variations(raw)
    assert axis(r, "Cor").should_create is True
    stocks = {o.value: o.stock for o in axis(r, "Cor").options}
    assert stocks["Roxo"] == 8 and stocks["Pink"] == 3 and stocks["Amarelo"] == 0 and stocks["Preto"] == 0
    assert axis(r, "Medida").should_create is False


def test_real_dropper_variacoes_inclusas():
    raw = "Esse anúncio sai com 3 variações inclusas: ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un LILÁS — SKU ProdDP2026 142 un"
    r = analyze_variations(raw)
    assert axis(r, "Cor").should_create is True
    assert values(r, "Cor") == ["Rosa", "Azul", "Lilás"]
    assert {o.value: o.stock for o in axis(r, "Cor").options} == {"Rosa": 141, "Azul": 144, "Lilás": 142}


def test_real_dropper_conforme_estoque_bloqueia_mesmo_com_lista():
    raw = "Variações inclusas: ROSA — SKU ProdDP1 10 un AZUL — SKU ProdDP2 20 un. Cores enviadas conforme disponibilidade do estoque."
    r = analyze_variations(raw)
    assert axis(r, "Cor").should_create is False
    assert axis(r, "Cor").blocked is True


def test_inline_headers_abreviados_todos_eixos():
    raw = "Cores: Preto, Branco. Tamanhos: P, M. Modelos: Flor, Coração. Capacidades: 500ml, 750ml, 1L"
    r = analyze_variations(raw)
    assert axis(r, "Cor").should_create is True
    assert axis(r, "Tamanho").should_create is True
    assert axis(r, "Modelo").should_create is True
    assert axis(r, "Medida").should_create is True