"""
Sample "customer application" with a deterministic, reproducible bug.

This stands in for the app under test. It is an intentionally small checkout
flow with a real defect: the shipping step computes sales tax by looking the
state up in a dict, and an unknown or blank state raises KeyError, which
surfaces as an HTTP 500. That is the bug the reproduction agent is supposed to
find, confirm, and pin down with a regression test.

Run standalone:  uvicorn target_app.app:app --port 8080
Everything is server-rendered HTML so a browser agent can click through it.
"""
from __future__ import annotations

import html
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI(title="ShopDemo (buggy)")

# In-memory "cart" keyed by a cookie-less single session. Fine for a demo.
STATE = {"in_cart": 0}

# Sales tax rates by US state code. Note: this table is incomplete on purpose.
# States not listed here (and a blank state) cause a KeyError -> HTTP 500.
TAX_RATES = {
    "CA": 0.0725,
    "NY": 0.04,
    "TX": 0.0625,
    "WA": 0.065,
    "FL": 0.06,
}

PRODUCT = {"name": "Aeropress Go", "price": 39.00}


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
 body {{ font-family: system-ui, sans-serif; max-width: 640px; margin: 40px auto; padding: 0 16px; color:#1f2933; }}
 h1 {{ font-size: 22px; }} label {{ display:block; margin:10px 0 4px; font-weight:600; }}
 input, button {{ font-size: 15px; padding: 8px 10px; }}
 button {{ background:#1f6feb; color:#fff; border:0; border-radius:6px; cursor:pointer; }}
 .card {{ border:1px solid #d0d7de; border-radius:10px; padding:16px; margin:16px 0; }}
 nav a {{ margin-right: 14px; }}
</style></head><body>
<nav><a href="/">Home</a><a href="/shop">Shop</a><a href="/cart">Cart</a></nav>
<h1>{html.escape(title)}</h1>
{body}
</body></html>"""


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return page("ShopDemo", '<div class="card">A tiny demo store. '
                '<a href="/shop">Start shopping</a>.</div>')


@app.get("/shop", response_class=HTMLResponse)
def shop() -> str:
    body = f"""
    <div class="card">
      <h2>{PRODUCT['name']}</h2>
      <p>${PRODUCT['price']:.2f}</p>
      <form method="post" action="/cart/add">
        <button id="add-to-cart" type="submit">Add to cart</button>
      </form>
    </div>"""
    return page("Shop", body)


@app.post("/cart/add")
def cart_add() -> RedirectResponse:
    STATE["in_cart"] += 1
    return RedirectResponse("/cart", status_code=303)


@app.get("/cart", response_class=HTMLResponse)
def cart() -> str:
    n = STATE["in_cart"]
    if n == 0:
        return page("Cart", '<div class="card">Your cart is empty. '
                    '<a href="/shop">Go shopping</a>.</div>')
    subtotal = n * PRODUCT["price"]
    body = f"""
    <div class="card">
      <p>{n} x {PRODUCT['name']} = ${subtotal:.2f}</p>
      <a href="/checkout"><button id="go-checkout" type="button">Checkout</button></a>
    </div>"""
    return page("Cart", body)


@app.get("/checkout", response_class=HTMLResponse)
def checkout() -> str:
    body = """
    <form method="post" action="/checkout/shipping" class="card">
      <label for="name">Full name</label>
      <input id="name" name="name" type="text" required>
      <label for="address">Address</label>
      <input id="address" name="address" type="text" required>
      <label for="city">City</label>
      <input id="city" name="city" type="text" required>
      <label for="state">State (2-letter code)</label>
      <input id="state" name="state" type="text" maxlength="2">
      <label for="zip">ZIP</label>
      <input id="zip" name="zip" type="text" required>
      <div style="margin-top:14px">
        <button id="continue" type="submit">Continue to payment</button>
      </div>
    </form>"""
    return page("Shipping", body)


@app.post("/checkout/shipping", response_class=HTMLResponse)
def checkout_shipping(
    name: str = Form(...),
    address: str = Form(...),
    city: str = Form(...),
    state: str = Form(""),
    zip: str = Form(...),
) -> str:
    subtotal = STATE["in_cart"] * PRODUCT["price"]

    # BUG: unknown or blank state raises KeyError -> FastAPI returns HTTP 500.
    # A correct implementation would validate the state or default the rate.
    tax = subtotal * TAX_RATES[state.strip().upper()]

    total = subtotal + tax
    body = f"""
    <div class="card" id="payment-step">
      <h2>Payment</h2>
      <p>Shipping to {html.escape(name)}, {html.escape(city)} {html.escape(state)}</p>
      <p>Subtotal: ${subtotal:.2f}</p>
      <p>Tax: ${tax:.2f}</p>
      <p><strong>Total: ${total:.2f}</strong></p>
      <button id="pay" type="button">Pay now</button>
    </div>"""
    return page("Payment", body)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}
