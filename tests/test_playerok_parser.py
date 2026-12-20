from sources.playerok import PlayerokSource


def test_playerok_parses_graphql_item_edges():
    source = PlayerokSource({"url": "https://playerok.com/apps/steam/popolnenie", "currency": "KZT"}, delay=0)
    payload = {
        "data": {
            "items": {
                "edges": [
                    {
                        "node": {
                            "id": "abc-1",
                            "slug": "popolnenie-steam-5000-kzt-abc1",
                            "name": "Пополнение Steam 5 000 KZT Казахстан",
                            "price": 850,
                            "status": "APPROVED",
                            "user": {"username": "FastTopUp"},
                        }
                    },
                    {
                        "node": {
                            "id": "abc-2",
                            "slug": "smena-regiona-kz",
                            "name": "Смена региона Steam 1000 KZT",
                            "price": 200,
                            "status": "APPROVED",
                            "user": {"username": "RegionGuy"},
                        }
                    },
                    {
                        "node": {
                            "id": "abc-3",
                            "slug": "sold-item",
                            "name": "Пополнение Steam 5000 KZT",
                            "price": 800,
                            "status": "SOLD",
                            "user": {"username": "OldSeller"},
                        }
                    },
                ]
            }
        }
    }
    offers = source.parse_graphql_payload(payload)
    assert len(offers) == 1
    offer = offers[0]
    assert offer.item_id == "abc-1"
    assert offer.seller == "FastTopUp"
    assert offer.denomination == 5000.0
    assert offer.price_rub == 850.0
    assert abs(offer.rate - 0.17) < 1e-9
    assert offer.url == "https://playerok.com/products/popolnenie-steam-5000-kzt-abc1"


def test_playerok_parses_rendered_catalog_cards():
    html = """
    <div>
      <a href="/products/steam-10000-kzt-xyz">
        <span>Пополнение Steam 10 000 KZT</span>
        <span>1 700 ₽</span>
        <span data-testid="seller-name">SellerKZ</span>
      </a>
      <a href="/products/no-denomination">
        <span>Пополнение Steam быстро</span>
        <span>1 050 ₽</span>
      </a>
    </div>
    """
    source = PlayerokSource({"url": "https://playerok.com/apps/steam/popolnenie", "currency": "KZT"}, delay=0)
    offers = source.parse_catalog_html(html)
    assert len(offers) == 1
    assert offers[0].denomination == 10000.0
    assert offers[0].price_rub == 1700.0
    assert offers[0].seller == "SellerKZ"
    assert offers[0].url == "https://playerok.com/products/steam-10000-kzt-xyz"
