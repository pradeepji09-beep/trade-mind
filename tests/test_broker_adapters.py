"""Unit tests verifying Kite, Groww, and Fyers broker adapter normalization cleanly with mocks."""

from trade_mind.brokers.fyers_adapter import FyersBrokerAdapter
from trade_mind.brokers.groww_adapter import GrowwBrokerAdapter
from trade_mind.brokers.kite_adapter import KiteBrokerAdapter


class _FakeKiteClient:
    def __init__(self):
        self.cancelled = []
        self.placed = []

    def positions(self):
        return {
            "net": [
                {
                    "tradingsymbol": "NIFTY26DECFUT",
                    "exchange": "NFO",
                    "product": "NRML",
                    "quantity": 65,
                    "pnl": -1200.0,
                    "realised": 0.0,
                    "unrealised": -1200.0,
                    "last_price": 25800.0,
                    "overnight_quantity": 0,
                    "day_buy_quantity": 65,
                    "day_sell_quantity": 0,
                    "instrument_token": 12345,
                }
            ]
        }

    def orders(self):
        return [
            {
                "order_id": "K1",
                "tradingsymbol": "NIFTY26DECFUT",
                "exchange": "NFO",
                "status": "OPEN",
                "transaction_type": "BUY",
                "quantity": 65,
                "filled_quantity": 0,
                "average_price": 0.0,
                "variety": "regular",
                "tag": "",
            }
        ]

    def cancel_order(self, variety, order_id, parent_order_id=None):
        self.cancelled.append((variety, order_id, parent_order_id))

    def place_order(self, **kwargs):
        self.placed.append(kwargs)
        return "K_EXIT_1"

    def margins(self, segment="equity"):
        return {"available": {"live_balance": 45000.0}}


class _FakeGrowwClient:
    def __init__(self):
        self.cancelled = []
        self.placed = []

    def get_positions_for_user(self, segment=None):
        if segment != "FNO":
            return {"positions": []}
        return {
            "positions": [
                {
                    "trading_symbol": "NIFTY26D1525800CE",
                    "exchange": "NFO",
                    "product": "NRML",
                    "quantity": -65,
                    "realised_pnl": 0.0,
                    "unrealised_pnl": 500.0,
                    "ltp": 110.0,
                    "net_carry_forward_quantity": 0,
                    "credit_quantity": 0,
                    "debit_quantity": 65,
                }
            ]
        }

    def get_order_list(self, page=0, page_size=25, segment=None):
        if segment == "FNO" and page == 0:
            return {
                "order_list": [
                    {
                        "groww_order_id": "G1",
                        "trading_symbol": "NIFTY26D1525800CE",
                        "exchange": "NFO",
                        "order_status": "PENDING",
                        "transaction_type": "SELL",
                        "quantity": 65,
                        "filled_quantity": 0,
                        "average_fill_price": 0.0,
                        "order_reference_id": "MANUAL123",
                        "segment": "FNO",
                    }
                ]
            }
        return {"order_list": []}

    def cancel_order(self, groww_order_id, segment):
        self.cancelled.append((groww_order_id, segment))
        return {"status": "CANCELLED"}

    def place_order(self, **kwargs):
        self.placed.append(kwargs)
        return {"groww_order_id": "G_EXIT_1"}

    def get_available_margin_details(self):
        return {"clear_cash": 62000.0}


class _FakeFyersClient:
    def __init__(self):
        self.cancelled = []
        self.exited = []

    def positions(self):
        return {
            "netPositions": [
                {
                    "id": "NSE:NIFTY26D1525800PE-INTRADAY",
                    "symbol": "NSE:NIFTY26D1525800PE",
                    "productType": "INTRADAY",
                    "netQty": 65,
                    "pl": -800.0,
                    "realized_profit": 0.0,
                    "unrealized_profit": -800.0,
                    "ltp": 95.0,
                    "dayBuyQty": 65,
                    "daySellQty": 0,
                }
            ]
        }

    def orderbook(self):
        return {
            "orderBook": [
                {
                    "id": "F1",
                    "symbol": "NSE:NIFTY26D1525800PE",
                    "status": 6,
                    "side": 1,
                    "qty": 65,
                    "filledQty": 0,
                    "tradedPrice": 0.0,
                    "orderTag": "",
                }
            ]
        }

    def cancel_order(self, data):
        self.cancelled.append(data["id"])
        return {"s": "ok"}

    def exit_positions(self, data):
        self.exited.append(data["id"])
        return {"s": "ok", "id": "F_EXIT_1"}

    def funds(self):
        return {"fund_limit": [{"id": 10, "title": "Available Balance", "equityAmount": 75000.0}]}


def test_kite_adapter_normalization():
    fake = _FakeKiteClient()
    adapter = KiteBrokerAdapter("k", "t", client=fake)
    positions = adapter.get_positions()
    orders = adapter.get_orders()
    assert len(positions) == 1 and positions[0].quantity == 65
    assert orders[0].status == "OPEN"
    adapter.cancel_order(orders[0])
    assert fake.cancelled == [("regular", "K1", None)]
    assert adapter.close_position(positions[0], 65, "SELL", 25800.0) == "K_EXIT_1"
    assert adapter.get_available_cash() == 45000.0


def test_groww_adapter_normalization():
    fake = _FakeGrowwClient()
    adapter = GrowwBrokerAdapter("tok", segments=["FNO", "CASH"], client=fake)
    positions = adapter.get_positions()
    orders = adapter.get_orders()
    assert len(positions) == 1 and positions[0].quantity == -65 and positions[0].segment == "FNO"
    assert orders[0].status == "OPEN" and orders[0].order_id == "G1"
    adapter.cancel_order(orders[0])
    assert fake.cancelled == [("G1", "FNO")]
    assert adapter.close_position(positions[0], 65, "BUY", 110.0) == "G_EXIT_1"
    assert adapter.get_available_cash() == 62000.0


def test_fyers_adapter_normalization():
    fake = _FakeFyersClient()
    adapter = FyersBrokerAdapter("cid", "tok", client=fake)
    positions = adapter.get_positions()
    orders = adapter.get_orders()
    assert len(positions) == 1 and positions[0].exchange == "NSE"
    assert orders[0].status == "OPEN" and orders[0].transaction_type == "BUY"
    adapter.cancel_order(orders[0])
    assert fake.cancelled == ["F1"]
    assert adapter.close_position(positions[0], 65, "SELL", 95.0) == "F_EXIT_1"
    assert fake.exited == ["NSE:NIFTY26D1525800PE-INTRADAY"]
    assert adapter.get_available_cash() == 75000.0


def test_fyers_prefers_official_sdk_over_rest_fallback(monkeypatch):
    import sys
    import types

    created = []

    class _MockFyersModel:
        def __init__(self, client_id, token, is_async=False, log_path=""):
            created.append((client_id, token))

        def funds(self):
            return {"fund_limit": [{"id": 10, "equityAmount": 99000.0}]}

    mod_fyers = types.ModuleType("fyers_apiv3")
    mod_model = types.ModuleType("fyers_apiv3.fyersModel")
    mod_model.FyersModel = _MockFyersModel
    mod_fyers.fyersModel = mod_model
    monkeypatch.setitem(sys.modules, "fyers_apiv3", mod_fyers)
    monkeypatch.setitem(sys.modules, "fyers_apiv3.fyersModel", mod_model)

    adapter = FyersBrokerAdapter("APP123-100", "TOK_XYZ")
    assert adapter.using_official_sdk is True
    assert created == [("APP123-100", "TOK_XYZ")]
    assert adapter.get_available_cash() == 99000.0
