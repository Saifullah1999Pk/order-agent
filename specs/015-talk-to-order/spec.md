# Feature Specification: Talk to Order (Pizza Demo)

**Created**: 2026-12-24

**Status**: Draft, for Awais's approval. Stages 0-2 are built on branch `feat/talk-to-order` ([plan](plan.md), [tasks](tasks.md), [research and checks](research.md)), taking the suggested answers to the open questions.

**Input**: "It might be a widget on a pizza site… we develop and hand over the widget and settings to their dev team." Each vertical has its own spec, menu and policies.

**Package**: [vertical.yaml](../../verticals/pizza/vertical.yaml) · **Catalogue**: [menu.yaml](../../verticals/pizza/menu.yaml) · **Policies**: [policies.yaml](../../verticals/pizza/policies.yaml)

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

## Architecture boundaries

The pizza widget is the **first reference implementation** of a reusable design, not the design itself.

| Layer | Owns | Must not know about | Today |
|---|---|---|---|
| **Channel** | Browser, phone or widget; sound and text in and out | Business rules | `heads/` (browser and phone exist; the widget is new; WhatsApp is only an idea) |
| **Runtime** | Session, timers, transcript, running tools, ending the call | Any industry | `controller/` |
| **Job** | One conversation: its goal, wording, ending and report | Speech frameworks | `jobs/` |
| **Capability** | One reusable business ability: its tools, state and checks | The channel, and any one shop | **New** |
| **Connector** | Passing a result to an outside system | The conversation | **New** |
| **Vertical package** | Catalogue, policies, and which capabilities to use | Code internals | `verticals/` (files only) |

The runtime is mostly independent already: `tests/test_architecture.py` stops `controller/` from importing any job. Some restaurant wording remains in it, such as the transcript role `restaurant` and `restaurant_spoke()`. The role is saved in call reports, so renaming it is a separate change.

### The capability interface (proposed)

It reuses the existing `ToolSpec` and `ToolOutcome`. A job combines one or more capabilities and passes tool calls and spoken lines to them.

```python
class Capability(Protocol):
    name: str                          # "catalog", "ordering"
    enforces: frozenset[str]           # ids of the enforced policies it checks

    def instructions(self) -> str: ...
    def tool_specs(self) -> tuple[ToolSpec, ...]: ...
    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome: ...
    def heard(self, text: str) -> None: ...   # the customer's line, e.g. a clear yes
    def said(self, text: str) -> None: ...    # what the customer heard, e.g. the read-back


class OrderConnector(Protocol):
    async def submit(self, order: ConfirmedOrder) -> SubmitResult: ...   # added, failed or unknown
```

- The LLM can only ask for a tool. The capability decides whether it is allowed.
- The connector is passed in when the call starts, as `ReachPerson` is today. The demo's connector hands the order to the widget; another could call a shop's own system.
- The job keeps rules about the whole call, such as the time limit and blocking invented prices in speech. It lists the policy ids it checks too.

### The tools the agent can use

| Tool | From | Does | Refused when |
|---|---|---|---|
| `find_item` | `catalog` | Gives an item's description, sizes and prices, or lists a section | Never; it says plainly when nothing matches |
| `set_item` | `ordering` | Sets an item and size to a quantity. Setting 3 after 2 gives 3; 0 removes it | The item or size is not in the catalogue, a size is missing, or the quantity is over the limit |
| `read_back` | `ordering` | Gives the exact order and total to say | The order is empty |
| `submit_order` | `ordering` | Sends the order through the connector | The read-back was not heard in full, there was no clear yes after it, the order changed since, or it was already sent |
| `end_call` | Job | Ends the call | The customer has not finished and no limit was reached |

Changing a size means setting the old size to 0 and the new size to the quantity.

### What happens to an order

| State | Moves on when |
|---|---|
| **Open** | The read-back is heard in full: *Read back* |
| **Read back** | The customer says a clear yes and the order is sent: *Sending*. Any change: *Open* |
| **Sending** | The website answers `added`: *Added*. It answers `failed`: *Open*. No answer in 10 seconds: *Unknown* |
| **Added** | Finished. Later changes are made in the website's cart |
| **Unknown** | Finished. The agent says it could not confirm, and asks the customer to look at the cart before ordering again |

- `ConfirmedOrder` holds the order id and the items. `SubmitResult` is `added`, `failed` with a reason, or `unknown`.
- The order id is created when sending starts. Trying the same unchanged order again after `failed` uses the same id; a changed order gets a new one.
- One call makes at most one successful order.
- If the customer hangs up while the order is being sent, it is not taken back. The report records the website's answer, or `unknown`.

### Which capabilities, and when

| Capability | Used by | Status |
|---|---|---|
| `catalog`: find items and prices | Pizza | Built with this spec |
| `ordering`: change, read back, confirm and send an order | Pizza | Built with this spec |
| `appointments` | Clinic | Named only |
| `reservations` | Hotel | Named only |

Appointments and reservations get no interface or code yet. The interface above is a first version: a second, different vertical is the real test of it, and may change it.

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
3. **Given** a yes, **When** the website does not answer in time, **Then** the agent says it could not confirm, asks the customer to check the cart, and does not send it again.
4. **Given** a read-back the customer interrupted, **When** they say "yes", **Then** nothing is sent until the full order has been read back.
5. **Given** the shop is closed, **When** a customer calls, **Then** the agent says when it opens and sends no order.
6. **Given** an unclear answer to the read-back ("hmm, maybe"), **When** the agent hears it, **Then** it asks again.

## Requirements

- **FR-001**: The agent MUST change the order only through tools, and Python MUST check every change.
- **FR-002**: Every policy under `enforced` MUST be checked in code and have a test.
- **FR-003**: Every rule under `guidance` MUST be in the agent's instructions.
- **FR-004**: The total MUST be calculated in code using exact decimal amounts.
- **FR-005**: The widget MUST give the website item ids, sizes, quantities and one order id. The website MUST treat a repeated order id as the same order.
- **FR-006**: The website MUST look up its own prices. Prices from the widget are for display only.
- **FR-007**: The widget MUST contain no pizza-specific text or rules, and no secret keys.
- **FR-008**: A different shop that takes orders MUST need only a different package: `vertical.yaml`, the catalogue and the policies.
- **FR-009**: A mistake in any of these files MUST stop the agent from starting, with a plain message.
- **FR-010**: The existing jobs MUST keep working. They are not moved to capabilities in this spec.
- **FR-011**: Capabilities MUST NOT import a channel, a speech framework or a connector's implementation. `tests/test_architecture.py` MUST check this.
- **FR-012**: Capabilities MUST contain no shop's or industry's names, items or wording; those come from the vertical package.
- **FR-013**: The agent MUST refuse to start if an `enforced` policy is not checked by the job or one of its capabilities.
- **FR-014**: The ordering capability MUST be testable by text, with a fake connector and no speech or network.
- **FR-015**: The widget MUST return the website's answer to the agent during the call. No answer MUST be treated as `unknown`, never as `added`.
- **FR-016**: The agent MUST load only the capabilities listed in `vertical.yaml`, and refuse to start if one does not exist.
- **FR-017**: Opening hours MUST be checked in code, in the shop's own time zone.
- **FR-018**: The call report MUST record the final order, its state, the website's answer and any refused tool calls.
- **FR-019** (added 2026-12-25, Saif's answer): An item marked as taking toppings MAY have extras from the catalogue's
  `toppings`, each at one price per item, at most the package's `max_toppings` on one. Python MUST check each topping and
  the limit, and price an item as its size plus its toppings. The same item and size with other toppings is another
  line. Taking an ingredient off ("no onions") is not supported.

### What the website receives (proposed)

```json
{
  "order_id": "a unique id for this order",
  "items": [
    {"id": "chicken-tikka", "size": "medium", "quantity": 3, "toppings": []},
    {"id": "margherita", "size": "large", "quantity": 1, "toppings": ["extra-cheese"]},
    {"id": "cola-500ml", "size": null, "quantity": 1, "toppings": []}
  ]
}
```

It answers `added`, or `failed` with a short reason.

How a site adds the widget is in [widget.md](widget.md#adding-it-to-a-site).

## Success criteria

- **SC-001**: At least 9 of 10 scripted spoken orders fill the cart correctly.
- **SC-002**: In every test, nothing is sent without a yes and nothing is added twice.
- **SC-003**: The typical wait for a reply is 3 seconds or less.
- **SC-004**: Most people who try it say they would use it again.
- **SC-005**: A test runs the same job for a second, made-up shop that sells something other than pizza, by changing only its package files.

## Order of work

1. The capability interface, with `catalog` and `ordering`, tested by text.
2. The demo pizza page and cart, with a made-up order.
3. The widget and voice, joined to both.
4. A trial with a few people, with the results written down.

These are stages 0 to 3 of the [widget roadmap](widget.md#roadmap), which also covers other websites and real shops.

## Not in this demo

Real payment or delivery, half-and-half pizzas, taking ingredients off, deals, special requests, Urdu, phone calls, several calls at once, other verticals, and a plugin system for loading capabilities.

## Decisions for Awais

Answered by Saif on 2026-12-25 (Awais may still change them): 1. keep both limits; 2. yes, extra toppings (FR-019);
3. no audio, and what was said appears only in the server's logs; 4. none: the shop is made up, so the agent refers the
customer to the restaurant; 5. the demo shop is open all day (`00:00` to `00:00`), so a demo works at any hour; the
rule stays for real shops. Also: no side or drink is offered after the customer says that is everything; replies stay
about a second slower so a call fits Gemini's free per-minute quota.

1. Are the policies right, especially the 20-item limit and the 5-minute call limit?
2. Should the demo support extra toppings? It is left out because it makes the menu and checks more complex.
3. How long may transcripts be kept? The proposal is to save no audio.
4. Which phone number or email should the agent give for complaints and large orders?
5. Should the agent refuse orders while the shop is closed? The draft says yes.
