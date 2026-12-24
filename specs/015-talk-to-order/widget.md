# The widget: adding it to a site, and its roadmap

**Status**: proposal, part of [spec 015](spec.md). Nothing here is built. Names and code may change.

## How it works

1. The customer presses "Talk to order" and allows the microphone.
2. The widget asks our server for a call and joins it.
3. The customer talks to the agent, which checks everything against the shop's menu and policies.
4. After a clear yes, the widget gives the order to the site's own code.
5. The site adds it to the cart and answers `added` or `failed`. The agent tells the customer which. If no answer comes within 10 seconds, the agent asks the customer to check the cart.

## Adding it to a site

```html
<script src="https://OUR-SERVER/widget.js"></script>
<script>
  TalkToOrder.start({
    shop: "demo_pizza",
    onOrder: async (order) => {
      // The site's own cart code goes here.
      const ok = await addToCart(order.order_id, order.items);
      return ok ? { status: "added" }
                : { status: "failed", reason: "Item unavailable" };
    },
  });
</script>
```

The order's format is in [the spec](spec.md#what-the-website-receives-proposed).

| We provide | The site's developers do |
|---|---|
| The widget, and the server or help running it | Add the code above |
| The menu and policies files, and a checker for them | Give us the menu, using the item ids their cart uses |
| A list of websites allowed to use each shop | Tell us their website addresses |
| A test page | Connect `onOrder` to their cart |
| | Look up their own prices, and ignore a repeated `order_id` |

The site also needs:

- **HTTPS.** Browsers block the microphone without it.
- **Permission for our script, our server, the LiveKit server and the microphone**, if its security headers (`Content-Security-Policy`, `Permissions-Policy`) restrict them.
- **A way to add to the cart from JavaScript.** Shopify and WooCommerce would each need their own connector.

No secret goes in the page. The shop id is public, so it protects nothing by itself.

## What exists and what is missing

| Needed | Today |
|---|---|
| Browser voice call with live text | Exists on the `/livekit` page |
| Sending a result from the agent to the browser | Exists (`order-agent.call_result`), sent at the end of a call |
| Sending the site's answer back to the agent | Missing. A caller's join pass does not allow sending data |
| Starting a call from another website | Missing. The server refuses it on purpose, so an allowed-sites list is needed |
| A widget separate from our own page | Missing |
| Several calls at once | Missing. One call at a time |
| Limits on how many calls a visitor can start | Missing |

## Roadmap

Each stage is useful by itself, and the next one starts only when its check passes. There are no dates yet.

| Stage | What is built | Done when |
|---|---|---|
| **0. Ordering by text** | `catalog` and `ordering` capabilities; no widget | Scripted text orders are correct, and nothing is sent without a yes |
| **1. Demo page** | Pizza page and cart on our own server; a button sends a made-up order through `onOrder` | The cart fills correctly, and a repeated order id adds nothing |
| **2. Voice widget** | `widget.js` on the demo page, with the site's answer sent back to the agent | At least 9 of 10 spoken orders are correct, with typical replies in 3 seconds or less |
| **3. Trial** | A few people try the demo; results are written down | We decide whether to continue |
| **4. Another website** | Allowed-sites list, limits on starting calls, integration guide, test page | A page on a different address works using only the guide, and a site not on the list is refused |
| **5. First real shop** | Online server, several calls at once, monitoring, privacy notice, agreed transcript retention | One shop's developers add it to their test site, then go live |
| **6. More sites** | Shopify and WooCommerce connectors, a form for editing the menu, self-run or managed by us | Decided after stage 5 |

**The pizza demo is stages 0 to 3.** Stages 4 to 6 are later work and need their own approval.

The project has no licence yet. That must be settled before code is given to anyone else (stage 5).
