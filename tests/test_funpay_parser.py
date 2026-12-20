from bs4 import BeautifulSoup

from sources.funpay import FunPaySource


def _row(data_s="0.0028", display="0.28 ₽", stock="10000"):
    amount, unit = display.rsplit(" ", 1)
    return BeautifulSoup(f"""
    <a class="tc-item" href="/lots/offer?id=123" data-f-currency="KZT">
      <div class="tc-desc-text">Пополнение Steam KZT</div>
      <div class="tc-price" data-s="{data_s}">{amount} <span class="unit">{unit}</span></div>
      <div class="tc-amount">{stock}</div>
      <div class="media-user-name">Seller</div>
    </a>
    """, "html.parser").find("a")


def test_funpay_uses_visible_rub_price_not_data_s_scale():
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0)
    offer = source._extract(_row(data_s="0.0028", display="0.28 ₽"), "KZT")
    assert offer is not None
    assert offer.effective_rate == 0.28
    assert offer.price_rub == 0.28
    assert offer.denomination is None


def test_funpay_accepts_live_eur_kzt_quote_and_converts_to_rub():
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0)
    row = _row(data_s="0.001969", display="0.00197 €")
    offer = source._extract(row, "KZT", fx_rates={"EUR:RUB": 97.69})
    assert offer is not None
    assert abs(offer.effective_rate - (0.001969 * 97.69)) < 1e-9


def test_funpay_rejects_unsupported_currency_without_guessing():
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0)
    row = _row(data_s="0.18", display="0.18 USD")
    assert source._extract(row, "KZT", fx_rates={"EUR:RUB": 97.69}) is None



def test_funpay_rejects_implausibly_small_visible_kzt_rate():
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0)
    row = _row(data_s="0.000028", display="0.0028 ₽")
    assert source._extract(row, "KZT") is None
