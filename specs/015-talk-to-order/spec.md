# Feature Specification: Talk to Order (Pizza Demo)

**Created**: 2026-12-24

**Status**: Draft, for Awais's approval. Nothing is built.

**Input**: "It might be a widget on a pizza site… we develop and hand over the widget and settings to their dev team." Each vertical has its own spec, menu and policies.

**Catalogue**: [menu.yaml](../../verticals/pizza/menu.yaml) · **Policies**: [policies.yaml](../../verticals/pizza/policies.yaml)

## Summary

A customer on a pizza website presses "Talk to order" and says what they want. The agent checks it against the menu, reads it back, and after a clear yes puts the items in the website's cart. The customer checks out on the website as usual.

This is the reverse of the existing ordering job, where the agent is the customer and phones a restaurant.

## Who does what

| Part | Does |
|---|---|
| Agent (LLM) | Talks, and asks for what is missing |
| Python code | Checks items, sizes, quantities, prices, total and the yes |
| Widget | Shows the button and call, and hands over the order |
| Website | Cart, address, payment, and sending the order to the kitchen |

## Example call

Illustrative; the wording will vary.

> **Agent:** Hi, I'm Demo Pizza's automated assistant. What would you like?<br>
> **Customer:** Two chicken tikkas and a coke.<br>
> **Agent:** What size for the chicken tikkas: small, medium or large?<br>
> **Customer:** Medium. Actually, make it three.<br>
> **Agent:** That's three medium Chicken Tikka and one Cola: 4,500 rupees, plus 150 delivery. Shall I add it to your cart?<br>
> **Customer:** Yes, please.<br>
> **Agent:** Done, it's in your cart. You can check out on the page. Goodbye!

## User scenarios

### 1. Order by voice (P1)

1. **Given** the menu, **When** the customer names an item, size and quantity, **Then** it is added at the menu price.
2. **Given** a pizza without a size, **When** the customer orders it, **Then** the agent asks for the size and adds nothing yet.
3. **Given** a complete order, **When** the agent has read it back and the customer says yes, **Then** the cart receives exactly those items, once.

### 2. Change your mind (P1)

1. **Given** two pizzas, **When** the customer says "make it three", **Then** the order holds three, not five.
2. **Given** an item in the order, **When** the customer says "no fries", **Then** the fries are removed.
3. **Given** a read-back, **When** the customer changes anything, **Then** a new read-back and a new yes are needed.

### 3. Ask about the menu (P2)

1. **Given** a price question, **When** the item is on the menu, **Then** the agent gives the menu price.
2. **Given** something not on the menu, **When** the customer asks for it, **Then** the agent says so and gives no price.
3. **Given** an allergy question, **When** the customer asks if a dish is safe, **Then** the agent makes no promise and refers them to the restaurant.

### 4. When something goes wrong (P2)

1. **Given** a yes, **When** the website cannot add the items, **Then** the agent says so and does not claim success.
2. **Given** no yes, **When** the customer hangs up or the time limit is reached, **Then** nothing is sent.
3. **Given** an unclear answer to the read-back ("hmm, maybe"), **When** the agent hears it, **Then** it asks again.

## Requirements

- **FR-001**: The agent MUST change the order only through tools, and Python MUST check every change.
- **FR-002**: Every policy under `enforced` MUST be checked in code and have a test.
- **FR-003**: Every rule under `guidance` MUST be in the agent's instructions.
- **FR-004**: The total MUST be calculated in code using exact decimal amounts.
- **FR-005**: The widget MUST give the website item ids, sizes, quantities and one order id. The website MUST treat a repeated order id as the same order.
- **FR-006**: The website MUST look up its own prices. Prices from the widget are for display only.
- **FR-007**: The widget MUST contain no pizza-specific text or rules, and no secret keys.
- **FR-008**: A different pizza shop MUST need only a different menu and policies file.
- **FR-009**: A mistake in either file MUST stop the agent from starting, with a plain message.
- **FR-010**: The existing jobs MUST keep working.

### What the website receives (proposed)

```json
{
  "order_id": "a unique id for this order",
  "items": [
    {"id": "chicken-tikka", "size": "medium", "quantity": 3},
    {"id": "cola-500ml", "size": null, "quantity": 1}
  ]
}
```

It answers `added`, or `failed` with a short reason.

## Success criteria

- **SC-001**: At least 9 of 10 scripted spoken orders fill the cart correctly.
- **SC-002**: In every test, nothing is sent without a yes and nothing is added twice.
- **SC-003**: The typical wait for a reply is 3 seconds or less.
- **SC-004**: Most people who try it say they would use it again.

## Not in this demo

Real payment or delivery, half-and-half pizzas, extra toppings, deals, special requests, Urdu, phone calls, several calls at once, and other verticals.

## Decisions for Awais

1. Are the policies right, especially the 20-item limit and the 5-minute call limit?
2. Should the demo support extra toppings? It is left out because it makes the menu and checks more complex.
3. How long may transcripts be kept?
