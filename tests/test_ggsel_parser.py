from sources.ggsel import GGSelSource


def test_ggsel_url_normalization():
    assert GGSelSource._product_url({"url": "/en/catalog/product/foo-123"}, "123") == "https://ggsel.net/en/catalog/product/foo-123"
    assert GGSelSource._product_url({"url": "/catalog/product/foo-123"}, "123") == "https://ggsel.net/en/catalog/product/foo-123"
    assert GGSelSource._product_url({}, "123") == "https://ggsel.net/en/catalog/product/123"


def test_ggsel_full_url_keeps_product_path():
    assert GGSelSource._product_url({"url": "https://ggsel.net/en/catalog/product/foo-123"}, "123") == "https://ggsel.net/en/catalog/product/foo-123"


def test_ggsel_extract_returns_real_offer():
    source = GGSelSource({"url": "https://ggsel.net/en/catalog/steam-kazakhstan-kzt", "currency": "KZT"}, delay=0)
    offer = source._extract({
        "id_goods": 424242,
        "name": "Пополнение Steam KZT",
        "unit_name": "KZT",
        "price_brl_for_one": 0.01,
        "price_wmr_for_one": 0.175,
        "seller_name": "ExampleSeller",
        "url": "/en/catalog/product/steam-kzt-424242",
        "cnt_goods_available": 50000,
    })
    assert offer is not None
    assert offer.item_id == "424242"
    assert offer.seller == "ExampleSeller"
    assert offer.effective_rate == 0.175
    assert offer.stock == 50000.0
    assert offer.url == "https://ggsel.net/en/catalog/product/steam-kzt-424242"


def test_ggsel_rejects_wrong_currency_or_out_of_band_rate():
    source = GGSelSource({"url": "https://ggsel.net/en/catalog/steam-kazakhstan-kzt", "currency": "KZT"}, delay=0)
    assert source._extract({
        "id_goods": 1,
        "unit_name": "USD",
        "price_wmr_for_one": 0.18,
    }) is None
    assert source._extract({
        "id_goods": 2,
        "unit_name": "KZT",
        "price_wmr_for_one": 0.005,  # below sanity band 0.05
    }) is None
