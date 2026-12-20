import json
from pathlib import Path

from api_anything.result import BatchResult, Result

from sources.funpay import FunPaySource
from sources.ggsel import GGSelSource
from sources.plati import PlatiSource
from sources.playerok import PlayerokSource
from utils.api_anything_bridge import ApiAnythingBridge, sync_site_specs


class _FakeApiClient:
    def __init__(self, responses, pages=None, batch_responses=None):
        self._responses = responses
        self._pages = pages or {}
        self._batch_responses = batch_responses or []

    def call(self, site, op, args=None, **kwargs):
        return self._responses[(site, op)]

    def result(self, result_id, offset=None, **kwargs):
        return self._pages[(result_id, offset)]

    def batch(self, calls, concurrency=4):
        return BatchResult({"ok": True, "results": self._batch_responses})


def test_sync_site_specs_copies_bundled_files_without_overwriting(tmp_path: Path):
    synced = sync_site_specs(target_home=tmp_path, force=False)
    assert set(synced) == {"funpay", "ggsel", "plati", "playerok"}

    # User edits funpay.json (e.g. via api-anything heal) — sync without force must keep it.
    fp = tmp_path / "sites" / "funpay.json"
    fp.write_text('{"custom": true}', encoding="utf-8")
    assert sync_site_specs(target_home=tmp_path, force=False) == []
    assert json.loads(fp.read_text(encoding="utf-8")) == {"custom": True}

    # With force=True it refreshes from bundled specs.
    assert "funpay" in sync_site_specs(target_home=tmp_path, force=True)
    assert json.loads(fp.read_text(encoding="utf-8"))["name"] == "funpay"


def test_bridge_follows_more_pagination_and_funpay_parses_records():
    fake = _FakeApiClient(
        responses={
            ("funpay", "listTopUpOffers"): Result({
                "ok": True,
                "class": "ok",
                "data": [{
                    "url": "https://funpay.com/lots/offer?id=101",
                    "currency": "kzt",
                    "description": "Пополнение Steam KZT",
                    "priceText": "0.181 ₽",
                    "priceDataS": "0.1814",
                    "unit": "₽",
                    "seller": "SellerA",
                    "stock": "10 000",
                }],
                "more": {"resultId": "r1", "offset": 1},
            }),
        },
        pages={
            ("r1", 1): Result({
                "ok": True,
                "class": "ok",
                "data": [{
                    "url": "https://funpay.com/lots/offer?id=102",
                    "currency": "kzt",
                    "description": "Пополнение Steam KZT",
                    "priceText": "0.175 ₽",
                    "priceDataS": "0.1752",
                    "unit": "₽",
                    "seller": "SellerB",
                    "stock": "20 000",
                }],
            }),
        },
    )
    bridge = ApiAnythingBridge(client=fake, sync_specs=False)
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0, api_bridge=bridge)
    offers = source.fetch()
    assert len(offers) == 2
    assert offers[0].item_id == "101" and offers[0].effective_rate == 0.1814
    assert offers[1].item_id == "102" and offers[1].stock == 20000.0


def test_plati_uses_api_anything_batch():
    fake = _FakeApiClient(
        responses={
            ("plati", "searchOffers"): Result({
                "ok": True,
                "class": "ok",
                "data": [{"id": 3428221, "name": "Пополнение Steam KZT", "url": "https://plati.market/itm/3428221"}],
            }),
        },
        batch_responses=[{
            "ok": True,
            "class": "ok",
            "data": {
                "id": 3428221,
                "name": "АВТОПОПОЛНЕНИЕ STEAM КАЗАХСТАН Тенге",
                "is_available": 1,
                "collection": "unit",
                "currency": "RUB",
                "card_url": "https://plati.market/itm/3428221",
                "seller": {"name": "SjMarket"},
                "prices_unit": {"unit_name": "Тенге", "unit_amount": 19.99, "unit_currency": "RUR", "unit_cnt": 103, "unit_cnt_max": 250000},
                "units": {"desc": "1 Тенге", "price": 0.1941},
            },
        }],
    )
    bridge = ApiAnythingBridge(client=fake, sync_specs=False)
    source = PlatiSource({"currency": "KZT", "search_queries": ["steam kzt"]}, delay=0, api_bridge=bridge)
    offers = source.fetch()
    assert len(offers) == 1
    assert offers[0].seller == "SjMarket"
    assert offers[0].effective_rate == 0.1941


def test_ggsel_and_playerok_via_api_anything():
    fake = _FakeApiClient(
        responses={
            ("ggsel", "listCatalog"): Result({
                "ok": True,
                "class": "ok",
                "data": {
                    "queries": [{
                        "state": {
                            "data": [{
                                "id_goods": 9001,
                                "name": "Пополнение Steam KZT",
                                "unit_name": "KZT",
                                "price_wmr_for_one": 0.172,
                                "seller_name": "GGSeller",
                                "url": "/en/catalog/product/steam-kzt-9001",
                                "cnt_goods_available": 30000,
                            }]
                        }
                    }]
                },
            }),
            ("playerok", "listSteamItems"): Result({
                "ok": True,
                "class": "ok",
                "data": [{
                    "node.id": "p1",
                    "node.slug": "steam-5000-kzt-p1",
                    "node.name": "Пополнение Steam 5000 KZT",
                    "node.price": 850,
                    "node.status": "APPROVED",
                    "node.user.username": "PlayerokPro",
                }],
            }),
        },
    )
    bridge = ApiAnythingBridge(client=fake, sync_specs=False)

    gg = GGSelSource({"url": "https://ggsel.net/en/catalog/steam-kazakhstan-kzt", "currency": "KZT"}, delay=0, api_bridge=bridge)
    gg_offers = gg.fetch()
    assert len(gg_offers) == 1
    assert gg_offers[0].seller == "GGSeller"
    assert gg_offers[0].effective_rate == 0.172

    po = PlayerokSource({"url": "https://playerok.com/apps/steam/popolnenie", "currency": "KZT"}, delay=0, api_bridge=bridge)
    po_offers = po.fetch()
    assert len(po_offers) == 1
    assert po_offers[0].seller == "PlayerokPro"
    assert po_offers[0].denomination == 5000.0
    assert po_offers[0].url == "https://playerok.com/products/steam-5000-kzt-p1"


def test_bridge_chunks_batches_over_20_items():
    seen_chunk_sizes = []

    class _ChunkingClient:
        def batch(self, calls, concurrency=4):
            seen_chunk_sizes.append(len(calls))
            return BatchResult({"ok": True, "results": [{"ok": True, "class": "ok", "data": i} for i in range(len(calls))]})

    bridge = ApiAnythingBridge(client=_ChunkingClient(), sync_specs=False)
    calls = [("plati", "getProduct", {"productId": str(i)}) for i in range(45)]
    results = bridge.batch(calls)
    assert len(results) == 45
    assert seen_chunk_sizes == [20, 20, 5]
