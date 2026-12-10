# Contract: Job page data (pre-call panel)

`GET /api/livekit/jobs` → list of jobs with the data the page shows before the call. The page renders this
generically, so a new job (Stage 2 help line) needs no page change (SC-004).

```json
[{
  "job_id": "restaurant_order",
  "title": "Order from a restaurant",
  "help": "You play the restaurant. The agent calls to order.",
  "choices": [{
    "id": "bundu_khan", "name": "Bundu Khan", "subtitle": "BBQ",
    "label": "Sample menu, not the restaurant's real menu or prices",
    "sections": [{"name": "BBQ", "items": [{"name": "Malai Boti", "price_pkr": "900"}]}],
    "facts": [{"label": "Delivery fee", "value": "Rs 150"}, {"label": "Minimum order", "value": "Rs 1,000"}]
  }],
  "fields": [
    {"name": "what", "label": "What to order", "type": "text", "max": 300, "default_from": "choice"},
    {"name": "budget_pkr", "label": "Budget (Rs)", "type": "number", "max": 100000},
    {"name": "avoid", "label": "Avoid", "type": "list", "max_items": 10, "max_length": 40},
    {"name": "deliver_by", "label": "Deliver by", "type": "time"}
  ],
  "defaults": {"bundu_khan": {"what": "...", "budget_pkr": "2500", "avoid": [], "deliver_by": "22:30"}}
}]
```

- Amounts are strings; field limits equal the server's validators (`GoalInput` for the restaurant job).
- `fields` may be empty (help line: pick a restaurant, see its menu, press Call).
- Field `type` is one of `text`, `number`, `list`, `time`; unknown types are shown as text.
- The restaurant job builds this from `restaurant_for_page()` (moved to `jobs/restaurant_order/page.py`, unchanged output;
  `heads/voice/page_routes.py` re-exports it, since a job may not import a head), so the
  Pipecat page's `/api/restaurants` keeps its exact shape.
