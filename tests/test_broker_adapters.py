"""Unit tests verifying Kite, Groww, Fyers, Dhan, Alpaca, and CCXT broker adapter normalization cleanly with mocks."""

from trade_mind.brokers import create_broker
from trade_mind.brokers.alpaca_adapter import AlpacaBrokerAdapter
from trade_mind.brokers.ccxt_adapter import CcxtBrokerAdapter
from trade_mind.brokers.dhan_adapter import DhanBrokerAdapter
from trade_mind.brokers.fyers_adapter import FyersBrokerAdapter
from trade_mind.brokers.groww_adapter import GrowwBrokerAdapter
from trade_mind.brokers.kite_adapter import KiteBrokerAdapter
from trade_mind.cli import build_parser
from trade_mind.config import BrokerConfig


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


class _FakeAlpacaClient:
    def __init__(self):
        self.cancelled = []
        self.submitted = []

    def get_all_positions(self):
        return [
            {
                "symbol": "SPY",
                "exchange": "ARCA",
                "asset_class": "us_equity",
                "qty": "10",
                "side": "long",
                "unrealized_intraday_pl": "-125.50",
                "unrealized_pl": "-125.50",
                "current_price": "598.20",
                "asset_id": "alp-pos-1",
            }
        ]

    def get_orders(self, **kwargs):
        return [
            {
                "id": "ALP-ORD-1",
                "symbol": "SPY",
                "status": "new",
                "side": "buy",
                "asset_class": "us_equity",
                "qty": "10",
                "filled_qty": "0",
                "filled_avg_price": None,
                "order_class": "simple",
                "client_order_id": "manual-spy",
                "submitted_at": "2026-12-10T14:35:00Z",
            }
        ]

    def cancel_order_by_id(self, order_id):
        self.cancelled.append(order_id)

    def submit_order(self, order_data):
        self.submitted.append(order_data)
        return {"id": "ALP-EXIT-1"}

    def get_account(self):
        return {"buying_power": "25000.00", "cash": "12500.00"}


class _FakeCcxtClient:
    def __init__(self):
        self.cancelled = []
        self.created_orders = []

    def fetch_positions(self):
        return [
            {
                "id": "bybit-btc",
                "symbol": "BTC/USDT:USDT",
                "side": "long",
                "contracts": 0.25,
                "unrealizedPnl": -240.0,
                "realizedPnl": 0.0,
                "markPrice": 96000.0,
            }
        ]

    def fetch_open_orders(self):
        return [
            {
                "id": "CCXT-1",
                "symbol": "BTC/USDT:USDT",
                "status": "open",
                "side": "buy",
                "amount": 0.25,
                "filled": 0.0,
                "price": 95000.0,
                "type": "limit",
                "clientOrderId": "manual-revenge",
                "timestamp": 1796910000000,
            }
        ]

    def fetch_closed_orders(self, limit=50):
        return []

    def cancel_order(self, order_id, symbol):
        self.cancelled.append((order_id, symbol))

    def create_market_order(self, symbol, side, amount, params=None):
        self.created_orders.append((symbol, side, amount, params))
        return {"id": "CCXT-EXIT-1"}

    def fetch_balance(self):
        return {"free": {"USDT": 4200.0}, "total": {"USDT": 5000.0}}


def test_alpaca_adapter_normalization():
    fake = _FakeAlpacaClient()
    adapter = AlpacaBrokerAdapter("ak", "sk", paper=True, client=fake)
    positions = adapter.get_positions()
    orders = adapter.get_orders()
    assert len(positions) == 1
    assert positions[0].symbol == "SPY" and positions[0].quantity == 10
    assert positions[0].segment == "US_EQUITY" and positions[0].pnl == -125.5
    assert orders[0].status == "OPEN" and orders[0].order_id == "ALP-ORD-1"
    adapter.cancel_order(orders[0])
    assert fake.cancelled == ["ALP-ORD-1"]
    assert adapter.close_position(positions[0], 10, "SELL", 598.2) == "ALP-EXIT-1"
    assert adapter.get_available_cash() == 25000.0


def test_ccxt_adapter_fractional_crypto_normalization():
    fake = _FakeCcxtClient()
    adapter = CcxtBrokerAdapter("bybit", "k", "s", sandbox=True, default_type="swap", client=fake)
    positions = adapter.get_positions()
    orders = adapter.get_orders()
    assert len(positions) == 1
    assert positions[0].symbol == "BTC/USDT:USDT"
    assert positions[0].quantity == 0.25
    assert positions[0].segment == "CRYPTO"
    assert orders[0].status == "OPEN" and orders[0].quantity == 0.25
    adapter.cancel_order(orders[0])
    assert fake.cancelled == [("CCXT-1", "BTC/USDT:USDT")]
    assert adapter.close_position(positions[0], 0.25, "SELL", 96000.0) == "CCXT-EXIT-1"
    assert fake.created_orders == [("BTC/USDT:USDT", "sell", 0.25, {"reduceOnly": True})]
    assert adapter.get_available_cash() == 4200.0


class _FakeDhanClient:
    def __init__(self):
        self.cancelled = []
        self.placed = []

    def get_positions(self):
        return {
            "status": "success",
            "remarks": "",
            "data": [
                {
                    "dhanClientId": "1000000132",
                    "tradingSymbol": "NIFTY 17 DEC 25900 CE",
                    "securityId": "51234",
                    "positionType": "SHORT",
                    "exchangeSegment": "NSE_FNO",
                    "productType": "MARGIN",
                    "buyAvg": 0.0,
                    "buyQty": 0,
                    "costPrice": 115.0,
                    "sellAvg": 115.0,
                    "sellQty": 65,
                    "netQty": -65,
                    "realizedProfit": 0.0,
                    "unrealizedProfit": -325.0,
                    "carryForwardBuyQty": 0,
                    "carryForwardSellQty": 0,
                    "dayBuyQty": 0,
                    "daySellQty": 65,
                },
                {
                    "dhanClientId": "1000000132",
                    "tradingSymbol": "RELIANCE",
                    "securityId": "2885",
                    "positionType": "LONG",
                    "exchangeSegment": "NSE_EQ",
                    "productType": "CNC",
                    "costPrice": 1250.0,
                    "netQty": 10,
                    "realizedProfit": 0.0,
                    "unrealizedProfit": 50.0,
                    "carryForwardBuyQty": 10,
                    "carryForwardSellQty": 0,
                    "dayBuyQty": 0,
                    "daySellQty": 0,
                },
            ],
        }

    def ticker_data(self, securities):
        return {
            "status": "success",
            "data": {
                "data": {
                    "NSE_FNO": {"51234": {"last_price": 120.0}},
                }
            },
        }

    def get_order_list(self):
        return {
            "status": "success",
            "data": [
                {
                    "orderId": "DH1",
                    "correlationId": "TM_ALGO_1",
                    "transactionType": "SELL",
                    "exchangeSegment": "NSE_FNO",
                    "tradingSymbol": "NIFTY 17 DEC 25900 CE",
                    "securityId": "51234",
                    "quantity": 65,
                    "remainingQuantity": 65,
                    "filledQty": 0,
                    "price": 122.0,
                    "avgTradedPrice": 0.0,
                    "orderStatus": "PENDING",
                    "createTime": "2026-12-11 10:15:30",
                    "exchangeTime": "0001-01-01 00:00:00",
                }
            ],
        }

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        return {"status": "success", "data": {"orderId": order_id, "orderStatus": "CANCELLED"}}

    def place_order(self, **kwargs):
        self.placed.append(kwargs)
        return {"status": "success", "data": {"orderId": "DH_EXIT_1", "orderStatus": "TRANSIT"}}

    def get_fund_limits(self):
        return {"status": "success", "data": {"availabelBalance": 84500.25}}


def test_dhan_adapter_normalization():
    fake = _FakeDhanClient()
    adapter = DhanBrokerAdapter("1000000132", "tok", client=fake)
    positions = adapter.get_positions()
    assert len(positions) == 2
    fno_pos, eq_pos = positions[0], positions[1]
    assert fno_pos.symbol == "NIFTY 17 DEC 25900 CE"
    assert fno_pos.exchange == "NSE_FNO"
    assert fno_pos.segment == "FNO"
    assert fno_pos.quantity == -65
    assert fno_pos.last_price == 120.0
    assert fno_pos.instrument_token == "51234"
    assert eq_pos.overnight_quantity == 10
    assert eq_pos.day_buy_quantity == 0 and eq_pos.day_sell_quantity == 0
    assert eq_pos.last_price == 1255.0

    orders = adapter.get_orders()
    assert len(orders) == 1
    assert orders[0].order_id == "DH1"
    assert orders[0].status == "OPEN"
    assert orders[0].tag == "TM_ALGO_1"
    assert orders[0].timestamp is not None and orders[0].timestamp.year == 2026

    adapter.cancel_order(orders[0])
    assert fake.cancelled == ["DH1"]

    exit_id = adapter.close_position(fno_pos, 65, "BUY", 120.0)
    assert exit_id == "DH_EXIT_1"
    assert fake.placed == [
        {
            "security_id": "51234",
            "exchange_segment": "NSE_FNO",
            "transaction_type": "BUY",
            "quantity": 65,
            "order_type": "MARKET",
            "product_type": "MARGIN",
            "price": 0.0,
        }
    ]
    assert adapter.get_available_cash() == 84500.25


def test_dhan_factory_routing_with_official_sdk():
    broker = create_broker(
        BrokerConfig(
            provider="dhan",
            dry_run=False,
            dhan={"client_id": "1000000132", "access_token": "jwt_tok"},
        )
    )
    assert isinstance(broker, DhanBrokerAdapter)
    assert broker.context.get_client_id() == "1000000132"
    assert broker.context.get_access_token() == "jwt_tok"
    ns = build_parser().parse_args(["run", "--broker", "dhan", "--once"])
    assert ns.broker == "dhan" and ns.once is True


def test_dhan_api_failure_raises():
    class _FailingDhan(_FakeDhanClient):
        def get_positions(self):
            return {"status": "failure", "remarks": {"error_code": "DH-901", "error_message": "Invalid token"}, "data": ""}

    adapter = DhanBrokerAdapter("1000000132", "bad", client=_FailingDhan())
    try:
        adapter.get_positions()
        assert False, "Expected RuntimeError on Dhan API failure"
    except RuntimeError as exc:
        assert "DH-901" in str(exc)
