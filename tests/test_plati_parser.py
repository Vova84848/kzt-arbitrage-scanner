from bs4 import BeautifulSoup
from sources.plati import PlatiSource


def test_plati_extracts_unit_kzt_offer_from_digiseller():
    source = PlatiSource({"currency": "KZT"}, delay=0)
    offer = source._extract_from_digiseller({
        "id": 3428221,
        "name": "АВТОПОПОЛНЕНИЕ STEAM КАЗАХСТАН Тенге",
        "is_available": 1,
        "collection": "unit",
        "currency": "RUB",
        "card_url": "https://plati.market/itm/3428221",
        "seller": {"id": 1, "name": "SjMarket"},
        "prices_unit": {
            "unit_name": "Тенге",
            "unit_amount": 19.99,
            "unit_currency": "RUR",
            "unit_cnt": 103,
            "unit_cnt_max": 250000,
        },
        "units": {"desc": "1 Тенге", "price": 0.1941},
    })
    assert offer is not None
    assert offer.item_id == "3428221"
    assert offer.seller == "SjMarket"
    assert offer.effective_rate == 0.1941
    assert offer.denomination is None
    assert offer.stock == 250000.0
    assert offer.url == "https://plati.market/itm/3428221"


def test_plati_rejects_rub_unit_and_unavailable_and_region_change():
    source = PlatiSource({"currency": "KZT"}, delay=0)
    # RUB unit product must be skipped for KZT scanner
    assert source._extract_from_digiseller({
        "id": 3300218,
        "name": "ПОПОЛНЕНИЕ STEAM RUB UAH KZT",
        "is_available": 1,
        "collection": "unit",
        "currency": "RUB",
        "card_url": "https://plati.market/itm/3300218",
        "seller": {"name": "Killer1801"},
        "prices_unit": {"unit_name": "STEAM RUB", "unit_amount": 21.6, "unit_currency": "RUR", "unit_cnt": 20},
        "units": {"desc": "1 STEAM RUB", "price": 1.08},
    }) is None

    # Unavailable product must be skipped
    assert source._extract_from_digiseller({
        "id": 999,
        "name": "Пополнение 5000 KZT",
        "is_available": 0,
        "collection": "pins",
        "currency": "RUB",
        "price": 850.0,
        "card_url": "https://plati.market/itm/999",
    }) is None

    # Region change is not a balance top-up
    assert source._extract_from_digiseller({
        "id": 3384463,
        "name": "СМЕНА РЕГИОНА STEAM КАЗАХСТАН 1000 KZT",
        "is_available": 1,
        "collection": "pins",
        "currency": "RUB",
        "price": 170.0,
        "card_url": "https://plati.market/itm/3384463",
    }) is None


def test_plati_extracts_fixed_denomination_lot():
    source = PlatiSource({"currency": "KZT"}, delay=0)
    offer = source._extract_from_digiseller({
        "id": 777,
        "name": "Steam Gift Card 10 000 KZT Казахстан",
        "is_available": 1,
        "collection": "pins",
        "currency": "RUB",
        "price": 1700.0,
        "card_url": "https://plati.market/itm/777",
        "seller": {"name": "CardShop"},
    })
    assert offer is not None
    assert offer.denomination == 10000.0
    assert offer.price_rub == 1700.0
    assert abs(offer.rate - 0.17) < 1e-9
    assert offer.seller == "CardShop"


def test_plati_html_card_extracts_seller_and_denomination():
    html = """
    <a product_id="555" href="/itm/steam-5000-kzt/555" title="Пополнение Steam 5000 KZT">
      <div>TopSeller</div>
      <span class="title-bold">850 ₽</span>
    </a>
    """
    card = BeautifulSoup(html, "html.parser").find("a")
    source = PlatiSource({"currency": "KZT"}, delay=0)
    offer = source._extract(card)
    assert offer is not None
    assert offer.seller == "TopSeller"
    assert offer.denomination == 5000.0
    assert offer.price_rub == 850.0
    assert offer.url == "https://plati.market/itm/steam-5000-kzt/555"
