from datetime import datetime, time
from decimal import Decimal

import pytest

from order_agent.model.brief import OrderBrief, WantedLine


@pytest.fixture(autouse=True)
def _no_real_env_file(monkeypatch):
    """Tests never read the developer's .env (CI has none): load_settings() would put its keys in os.environ for every
    later test, so a test could pass here only because an earlier one loaded a real key (spec 014). A test about .env
    reading patches load_dotenv itself."""
    monkeypatch.setattr("order_agent.config.load_dotenv", lambda *a, **k: False)


def _make_brief(**overrides) -> OrderBrief:
    data = dict(
        customer_name="Ali Raza",
        callback_number="0300-0000000",
        delivery_address="House 12, Street 4, F-7/2, Islamabad",
        wanted=[
            WantedLine(
                item="chicken biryani",
                quantity=2,
                substitutes=["chicken karahi", "chicken pulao"],
            ),
            WantedLine(item="raita", quantity=1, optional=True),
        ],
        budget_pkr=Decimal("2500"),
        never={"seafood": ["seafood", "fish", "prawn", "jhinga"], "beef": ["beef"]},
        deliver_by=time(21, 0),
        call_time=datetime(2026, 11, 23, 19, 30),
        notes="Less spicy if possible.",
    )
    data.update(overrides)
    return OrderBrief(**data)


@pytest.fixture
def brief() -> OrderBrief:
    return _make_brief()


@pytest.fixture
def make_brief():
    return _make_brief
