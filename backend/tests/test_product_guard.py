from product_guard import validate_product_draft


def test_valid_draft_passes():
    result = validate_product_draft(
        raw_title="Caneta Touch Universal B125",
        cleaned_title="Caneta Touch Universal B125",
        sku="B125",
        cost=10,
        sale_price=1990,
        price_found=True,
    )
    assert result["ok"] is True
    assert result["errors"] == []


def test_missing_price_is_blocked():
    result = validate_product_draft(
        raw_title="Suporte KA-6070",
        cleaned_title="Suporte KA-6070",
        sku="KA-6070",
        cost=10,
        sale_price=None,
        price_found=False,
    )
    assert result["ok"] is False
    assert "preço de venda não encontrado na tabela" in result["errors"]


def test_title_rules_are_blocked():
    result = validate_product_draft(
        raw_title="Produto KV-229",
        cleaned_title="Produto / com nome KV-229",
        sku="KV-229",
        cost=10,
        sale_price=1990,
        price_found=True,
    )
    assert result["ok"] is False
    assert "título contém caracteres não permitidos" in result["errors"]


def test_code_must_be_at_end():
    result = validate_product_draft(
        raw_title="Produto KA-6070",
        cleaned_title="KA-6070 Produto",
        sku="KA-6070",
        cost=10,
        sale_price=1990,
        price_found=True,
    )
    assert result["ok"] is False
    assert "SKU/código não está no final do título" in result["errors"]


def test_title_over_60_characters_is_blocked():
    title = "Produto muito importante com descrição realmente longa demais ABC123"
    assert len(title) > 60
    result = validate_product_draft(
        raw_title=title,
        cleaned_title=title,
        sku="ABC123",
        cost=10,
        sale_price=1990,
        price_found=True,
    )
    assert result["ok"] is False
    assert "título acima de 60 caracteres" in result["errors"]


def test_missing_sku_is_blocked():
    result = validate_product_draft(
        raw_title="Produto sem codigo",
        cleaned_title="Produto sem codigo",
        sku="",
        cost=10,
        sale_price=1990,
        price_found=True,
    )
    assert result["ok"] is False
    assert "SKU/código do produto ausente" in result["errors"]
