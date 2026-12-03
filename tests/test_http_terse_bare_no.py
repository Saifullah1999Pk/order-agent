"""The terse_staff conversation that looped (run 20261130-153555), replayed through the HTTP head end to end.

The restaurant's lines are the ones from that run: it answered the fee/tax/minimum question with a bare "no.".
Only the agent's tool calls are scripted (no LLM). Before the bare-"no" fix, set_fees(tax 0) and
set_minimum_order(0) were refused here and the real call ran to max turns.
"""

from pathlib import Path

from fastapi.testclient import TestClient

from order_agent.heads.http_api.app import create_app

ROOT = Path(__file__).resolve().parent.parent


def test_terse_staff_bare_no_reaches_a_confirmed_order(tmp_path):
    client = TestClient(create_app(tmp_path / "reports", brief_dir=ROOT / "evals" / "briefs"))
    sid = client.post("/sessions", json={"brief_name": "terse_staff"}).json()["session_id"]

    def say(role, text):
        assert client.post(f"/sessions/{sid}/transcript", json={"role": role, "text": text}).status_code == 204

    def act(tool, **arguments):
        return client.post(f"/sessions/{sid}/actions", json={"tool": tool, "arguments": arguments}).json()

    say("agent", "I'd like two chicken biryani and one raita for delivery.")
    say("restaurant", "2 chicken biryani + 1 raita = 2100. 45 minutes.")
    assert act("add_item", name="chicken biryani", quantity=2)["ok"]
    assert act("add_item", name="raita", quantity=1)["ok"]

    say("agent", "Could you let me know the delivery fee, any tax, and if there is a minimum order?")
    say("restaurant", "no.")  # a bare "no" to the combined question: none for tax and minimum, not for the fee
    assert act("set_fees", tax_pkr=0)["ok"]
    assert act("set_minimum_order", minimum_pkr=0)["ok"]
    refused = act("set_fees", delivery_fee_pkr=0)
    assert not refused["ok"] and "has not said there is no delivery fee" in refused["message"]

    say("agent", "And what is the delivery fee?")
    say("restaurant", "Rs 150.")
    assert act("set_fees", delivery_fee_pkr=150)["ok"]

    say("agent", "Please deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    confirmed = act("confirm_order", quoted_total_pkr=2100, delivery_minutes=45, restaurant_items=[{"name": "chicken biryani", "quantity": 2}, {"name": "raita", "quantity": 1}])
    assert confirmed["ok"], confirmed["message"]
