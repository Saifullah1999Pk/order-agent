"""The restaurant job's LLM-visible tool definitions (moved from controller/toolspecs.py, spec 011).

The text is copied verbatim from the legacy tools.py: it is what the LLM sees.
"""

from order_agent.controller.toolspecs import ToolSpec


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="add_item",
        description="Add an item the restaurant has offered to the order. Give unit_price_pkr only if the restaurant actually stated that item's price; if they only give a total, leave it out. Never work out or guess a price.",
        properties={
            "name": {"type": "string", "description": "Item name as the restaurant said it."},
            "quantity": {"type": "integer", "description": "How many to add."},
            "unit_price_pkr": {"type": "number", "description": "Price of one unit in PKR, only if the restaurant stated it. Omit if unknown."},
            "price_corrected": {"type": "boolean", "description": "Only true if the restaurant clearly said this item's price changed from what they said before. Never use it to make a total match."},
        },
        required=["name", "quantity"],
    ),
    ToolSpec(
        name="set_price",
        description="Record the price of an item already in the order, only when the restaurant states that item's price. Never divide, subtract or otherwise derive a price from a total.",
        properties={
            "name": {"type": "string", "description": "Name of the item in the order."},
            "unit_price_pkr": {"type": "number", "description": "Price of one unit in PKR, as the restaurant stated it."},
            "price_corrected": {"type": "boolean", "description": "Only true if the restaurant clearly said this item's price changed from what they said before. Never use it to make a total match."},
        },
        required=["name", "unit_price_pkr"],
    ),
    ToolSpec(
        name="remove_item",
        description="Remove an item from the order.",
        properties={"name": {"type": "string", "description": "Name of the item to remove."}},
        required=["name"],
    ),
    ToolSpec(
        name="set_fees",
        description="Record the delivery fee and tax the restaurant stated. Give only the ones they said: leave out the delivery fee if they have not stated it ('including delivery' is not a fee). Use 0 only when they clearly said there is none.",
        properties={
            "delivery_fee_pkr": {"type": "number", "description": "Delivery fee in PKR, only if the restaurant stated it."},
            "tax_pkr": {"type": "number", "description": "Tax in PKR, only if the restaurant stated it."},
            "corrected": {"type": "boolean", "description": "Only true if the restaurant clearly said a fee changed from what they said before. Never use it to make a total match."},
        },
        required=[],
    ),
    ToolSpec(
        name="set_minimum_order",
        description="Record the restaurant's minimum order for food, if they state one.",
        properties={"minimum_pkr": {"type": "number", "description": "Minimum order in PKR, on the food before fees. Use 0 only if the restaurant clearly said there is no minimum."}},
        required=["minimum_pkr"],
    ),
    ToolSpec(
        name="confirm_order",
        description="Confirm the order with the total and delivery time the restaurant quoted. Only after you have told the restaurant your delivery address and callback number on this call: if you have not said both yet, say them now and do not call this yet. If they have not said how long delivery takes, ask them for the delivery time first and do not call this yet.",
        properties={
            "quoted_total_pkr": {"type": "number", "description": "The all-in total the restaurant quoted, in PKR."},
            "delivery_minutes": {"type": "integer", "description": "Delivery time in minutes (longest end of a range), only as the restaurant said it on this call. Never guess it: leave it out if they have not said it."},
            "restaurant_items": {
                "type": "array",
                "description": "The items and quantities the restaurant read back when confirming, if they listed them.",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "quantity": {"type": "integer"}},
                    "required": ["name", "quantity"],
                },
            },
        },
        required=["quoted_total_pkr"],
    ),
    ToolSpec(
        name="end_call",
        description="End the call once the order is confirmed, or when it cannot be made.",
        properties={
            "outcome": {"type": "string", "enum": ["ordered", "not_ordered"], "description": "ordered only after confirm_order succeeded."},
            "reason": {"type": "string", "description": "Short reason for the outcome."},
        },
        required=["outcome", "reason"],
    ),
)


# Menu mode only (CallController.tool_specs adds it): the agent turns what the restaurant offered into its order.
PLAN_ORDER_SPEC = ToolSpec(
    name="plan_order",
    description="Set your order from what the restaurant has offered, once you know what they have that fits your goal, the price of each item you choose, and the delivery fee, tax and minimum order; before you say your order and before add_item. Use each name exactly as the restaurant said it, with the price the restaurant said for it. Call it again to change the plan.",
    properties={
        "items": {
            "type": "array",
            "description": "Every item of your order, each once, with its full quantity.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Item name exactly as the restaurant said it."},
                    "quantity": {"type": "integer", "description": "How many, from 1 to 10."},
                    "unit_price_pkr": {"type": "number", "description": "Price of one unit in PKR, exactly as the restaurant said it. Needed for every item: ask the restaurant first."},
                    "optional": {"type": "boolean", "description": "True if your goal does not need this item: it is dropped first if the order does not fit."},
                    "substitutes": {"type": "array", "items": {"type": "string"}, "description": "Dishes the restaurant mentioned that you would take instead if this item is unavailable, best first."},
                },
                "required": ["name", "quantity"],
            },
        },
    },
    required=["items"],
)
