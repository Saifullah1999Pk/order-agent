# Verticals

A vertical is one kind of business the voice agent can work for. Each has a spec, a catalogue and policies, and a small `vertical.yaml` that names its files and the capabilities it uses ([pizza/vertical.yaml](pizza/vertical.yaml)):

| Part | Answers | Pizza |
|---|---|---|
| **Spec** | What does the agent do, and when is it finished? | [specs/015-talk-to-order/spec.md](../specs/015-talk-to-order/spec.md) |
| **Catalogue** | What does it know? | [pizza/menu.yaml](pizza/menu.yaml) |
| **Policies** | What must it always or never do? | [pizza/policies.yaml](pizza/policies.yaml) |

**Status:** pizza is used by the talk-to-order job ([spec 015](../specs/015-talk-to-order/spec.md), stages 0-2), read by `order_agent/model/vertical.py`. Clinic and school are ideas only.

A vertical does not contain its own voice agent. It combines shared **capabilities**: pizza uses `catalog` and `ordering`, a clinic would use `appointments`, and a hotel `reservations`. Only the pizza ones are designed so far, in [spec 015](../specs/015-talk-to-order/spec.md#architecture-boundaries).

## Two kinds of policy

- **`enforced`**: must never be broken, so Python checks it. The agent cannot talk its way past it.
- **`guidance`**: how the agent should speak or react. It goes into the agent's instructions, and the agent can get it wrong.

Anything about prices, money, consent or safety belongs in `enforced` wherever code can check it.

## Another pizza shop

Copy `pizza/`, then change the id, menu and policies. This should need no new code.

## Another kind of business

This needs a new spec, catalogue, policies, **and** code for any capability that does not exist yet. For example:

| | Clinic | School |
|---|---|---|
| Finished when | An appointment request is sent | An enquiry is sent |
| Catalogue | Doctors, services, hours | Classes, fees, dates |
| Key policies | No medical advice; emergencies are told to call emergency services | No admission promises; as little data about children as possible |

Privacy rules for clinics and schools must be agreed before either is used with real people.
