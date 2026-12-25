// The demo shop's own code (spec 015 stage 1): what any shop's developers would write. It renders the menu, keeps the
// cart in this browser, and connects the widget's onOrder to the cart. It looks up its own prices (FR-006) and treats a
// repeated order id as the same order (FR-005). Text from the server goes onto the page with textContent only.

(function () {
  "use strict";

  const shopId = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
  const cartKey = "shop-cart:" + shopId;
  let shop = null;
  let cart = load();

  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem(cartKey));
      if (saved && Array.isArray(saved.lines) && Array.isArray(saved.orders)) return saved;
    } catch {
      // a broken saved cart starts empty
    }
    return { lines: [], orders: [] };
  }

  function save() {
    localStorage.setItem(cartKey, JSON.stringify(cart));
  }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function findItem(id) {
    for (const section of shop.sections) for (const item of section.items) if (item.id === id) return item;
    return null;
  }

  function priceOf(item, size) {
    if (item.sizes) return size && Object.prototype.hasOwnProperty.call(item.sizes, size) ? item.sizes[size] : null;
    return size ? null : item.price;
  }

  function findTopping(id) {
    return (shop.toppings || []).find((t) => t.id === id) || null;
  }

  // One item's price in hundredths: its size's price plus its toppings'; null for anything this shop does not sell.
  function unitPrice(item, size, toppings) {
    const price = priceOf(item, size);
    if (price === null) return null;
    let total = cents(price);
    for (const id of toppings) {
      const topping = findTopping(id);
      if (!topping || !item.toppings) return null;
      total += cents(topping.price);
    }
    return total;
  }

  function toppingsOf(line) {
    return Array.isArray(line.toppings) ? line.toppings : [];
  }

  // Money in whole and decimal units as strings from the server; added up in hundredths to avoid float drift.
  function cents(amount) {
    const [whole, part = ""] = String(amount).split(".");
    return Number(whole) * 100 + Number((part + "00").slice(0, 2));
  }

  function money(hundredths) {
    const whole = Math.floor(hundredths / 100);
    const part = hundredths % 100;
    return whole.toLocaleString("en") + (part ? "." + String(part).padStart(2, "0") : "") + " " + shop.currency;
  }

  function add(id, size, quantity, toppings) {
    const key = [...toppings].sort().join(",");
    const found = cart.lines.find((l) => l.id === id && l.size === size && [...toppingsOf(l)].sort().join(",") === key);
    if (found) found.quantity += quantity;
    else cart.lines.push({ id, size, quantity, toppings: [...toppings] });
  }

  // The site's cart code, as onOrder calls it. A repeated order id is the same order: nothing more is added.
  function addOrder(order) {
    if (!order || typeof order.order_id !== "string" || !Array.isArray(order.items) || !order.items.length) {
      return { status: "failed", reason: "The order is empty or not readable" };
    }
    if (cart.orders.includes(order.order_id)) return { status: "added" };
    for (const line of order.items) {
      const item = findItem(line.id);
      if (!item) return { status: "failed", reason: "Item unavailable: " + String(line.id) };
      if (priceOf(item, line.size || null) === null) return { status: "failed", reason: "Size unavailable: " + item.name };
      if (!Number.isInteger(line.quantity) || line.quantity < 1) return { status: "failed", reason: "Bad quantity" };
      if (line.toppings !== undefined && !Array.isArray(line.toppings)) return { status: "failed", reason: "Bad toppings" };
      if (unitPrice(item, line.size || null, toppingsOf(line)) === null) {
        return { status: "failed", reason: "Topping unavailable on " + item.name };
      }
    }
    for (const line of order.items) add(line.id, line.size || null, line.quantity, toppingsOf(line));
    cart.orders.push(order.order_id);
    save();
    render();
    note("Added to your cart by the assistant.");
    return { status: "added" };
  }

  function note(text) {
    document.getElementById("cart-note").textContent = text;
  }

  function renderMenu() {
    const menu = document.getElementById("menu");
    menu.textContent = "";
    for (const section of shop.sections) {
      const block = make("div", "section");
      block.append(make("h2", null, section.name));
      for (const item of section.items) {
        const row = make("div", "item");
        const text = make("div");
        text.append(make("p", null, item.name));
        if (item.description) text.append(make("p", "desc", item.description));
        const buy = make("div", "buy");
        const choices = item.sizes ? Object.entries(item.sizes) : [[null, item.price]];
        for (const [size, price] of choices) {
          const button = make("button", null, (size ? size + " " : "Add ") + money(cents(price)));
          button.type = "button";
          button.addEventListener("click", () => {
            add(item.id, size, 1, []);
            save();
            render();
            note("");
          });
          buy.append(button);
        }
        row.append(text, buy);
        block.append(row);
      }
      if (shop.toppings && shop.toppings.length && section.items.some((item) => item.toppings)) {
        const names = shop.toppings.map((t) => t.name + " " + money(cents(t.price))).join(", ");
        block.append(make("p", "desc", "Toppings (ask the assistant): " + names));
      }
      menu.append(block);
    }
  }

  function render() {
    const list = document.getElementById("cart-lines");
    list.textContent = "";
    let total = 0;
    for (const line of cart.lines) {
      const item = findItem(line.id);
      const toppings = toppingsOf(line);
      const each = item ? unitPrice(item, line.size, toppings) : null;
      if (each === null) continue;
      const amount = each * line.quantity;
      total += amount;
      const names = toppings.map((id) => findTopping(id).name);
      const extra = names.length ? " with " + names.join(", ") : "";
      const row = make("li");
      row.append(make("span", null, line.quantity + " × " + (line.size ? line.size + " " : "") + item.name + extra),
                 make("span", null, money(amount)));
      list.append(row);
    }
    document.getElementById("cart-empty").hidden = cart.lines.length > 0;
    document.getElementById("cart-total").textContent = cart.lines.length ? "Total: " + money(total) : "";
  }

  async function start() {
    const response = await fetch("/api/shop/" + encodeURIComponent(shopId));
    if (!response.ok) {
      document.getElementById("shop-name").textContent = "This shop is not available.";
      return;
    }
    shop = await response.json();
    document.title = shop.name;
    document.getElementById("shop-name").textContent = shop.name;
    document.getElementById("shop-label").textContent = shop.label || "";
    document.getElementById("shop-facts").textContent = shop.facts.map((f) => f.label + ": " + f.value).join(" · ");
    renderMenu();
    render();
    document.getElementById("checkout").addEventListener("click", () => note("This is a demo: there is no checkout."));
    document.getElementById("clear-cart").addEventListener("click", () => {
      cart = { lines: [], orders: [] };
      save();
      render();
      note("");
    });
    document.getElementById("sample-order").addEventListener("click", () => {
      const first = shop.sections[0].items[0];
      const size = first.sizes ? Object.keys(first.sizes)[0] : null;
      const answer = addOrder({ order_id: "made-up-order-1", items: [{ id: first.id, size, quantity: 1 }] });
      note("onOrder answered: " + answer.status + (answer.reason ? " (" + answer.reason + ")" : ""));
    });
    window.TalkToOrder.start({ shop: shopId, onOrder: async (order) => addOrder(order) });
  }

  start().catch(() => {
    document.getElementById("shop-name").textContent = "This shop could not be loaded.";
  });
})();
