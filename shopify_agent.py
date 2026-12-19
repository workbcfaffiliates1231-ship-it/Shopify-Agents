#!/usr/bin/env python3
"""
Free Shopify agent (no paid tools, only `pip install requests`).

  python shopify_agent.py setup     # one-time store setup
  python shopify_agent.py publish   # add the next popular products (run daily)

Env vars:
  SHOPIFY_STORE   store handle, e.g. my-store  (my-store.myshopify.com)
  SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET
                  from your Dev Dashboard app > Settings (token is fetched automatically)
  PRODUCTS_PER_RUN  optional, default 3

Required Admin API scopes: write_products, write_content,
write_legal_policies, write_publications (+ read_ versions).

Free scheduling: run `publish` daily from a GitHub Actions cron workflow.
"""
import os
import sys
import requests

SHOP = os.environ["SHOPIFY_STORE"]
CLIENT_ID = os.environ["SHOPIFY_CLIENT_ID"]
CLIENT_SECRET = os.environ["SHOPIFY_CLIENT_SECRET"]


def get_token():
    """Dev Dashboard apps: exchange client ID + secret for a 24h access token."""
    r = requests.post(
        f"https://{SHOP}.myshopify.com/admin/oauth/access_token",
        data={
            "grant_type": "client_credentials",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["access_token"]


TOKEN = get_token()
PER_RUN = int(os.getenv("PRODUCTS_PER_RUN", "3"))
URL = f"https://{SHOP}.myshopify.com/admin/api/2025-01/graphql.json"


def gql(query, variables=None):
    r = requests.post(
        URL,
        json={"query": query, "variables": variables or {}},
        headers={"X-Shopify-Access-Token": TOKEN},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    if "errors" in data:
        raise RuntimeError(data["errors"])
    return data["data"]


def ok(result):
    """Raise if Shopify returned userErrors."""
    if result.get("userErrors"):
        raise RuntimeError(result["userErrors"])
    return result


def online_store_id():
    nodes = gql("{ publications(first:20){ nodes{ id name } } }")["publications"]["nodes"]
    return next(n["id"] for n in nodes if n["name"] == "Online Store")


def publish(resource_id, pub_id):
    ok(gql(
        "mutation($id:ID!,$i:[PublicationInput!]!){publishablePublish(id:$id,input:$i)"
        "{userErrors{field message}}}",
        {"id": resource_id, "i": [{"publicationId": pub_id}]},
    )["publishablePublish"])


# ------------------------------------------------------------------ SETUP
PAGES = {
    "About us": "<p>We curate popular, well-reviewed products at fair prices.</p>",
    "Contact": "<p>Questions? Email us and we reply within 1 business day.</p>",
    "FAQ": "<p><b>Shipping time?</b> 5-10 business days.<br><b>Returns?</b> 30 days.</p>",
}
POLICIES = {
    "REFUND_POLICY": "Returns accepted within 30 days of delivery in original condition.",
    "SHIPPING_POLICY": "Orders ship within 3 business days. Delivery takes 5-10 business days.",
    "PRIVACY_POLICY": "We only collect data needed to process orders and never sell it.",
    "TERMS_OF_SERVICE": "By ordering you agree to our shipping and refund policies.",
}
COLLECTIONS = ["Best Sellers", "New Arrivals"]


def setup():
    pub = online_store_id()
    for title, body in PAGES.items():
        found = gql("query($q:String!){pages(first:1,query:$q){nodes{id}}}", {"q": f'title:"{title}"'})["pages"]["nodes"]
        if found:
            print("page exists, skipped:", title)
            continue
        ok(gql(
            "mutation($p:PageCreateInput!){pageCreate(page:$p){page{id} userErrors{field message}}}",
            {"p": {"title": title, "body": body, "isPublished": True}},
        )["pageCreate"])
        print("page:", title)
    for kind, body in POLICIES.items():
        try:
            ok(gql(
                "mutation($p:ShopPolicyInput!){shopPolicyUpdate(shopPolicy:$p){userErrors{field message}}}",
                {"p": {"type": kind, "body": body}},
            )["shopPolicyUpdate"])
            print("policy:", kind)
        except RuntimeError as e:
            print("policy skipped (managed by Shopify):", kind, e)
    for title in COLLECTIONS:
        found = gql("query($q:String!){collections(first:1,query:$q){nodes{id}}}", {"q": f'title:"{title}"'})["collections"]["nodes"]
        if found:
            print("collection exists, skipped:", title)
            continue
        res = ok(gql(
            "mutation($i:CollectionInput!){collectionCreate(input:$i)"
            "{collection{id} userErrors{field message}}}",
            {"i": {"title": title}},
        )["collectionCreate"])
        publish(res["collection"]["id"], pub)
        print("collection:", title)
    print("Setup done. Still manual: pick a free theme (Dawn), add a payment gateway, set shipping rates.")


# --------------------------------------------------------------- PUBLISH
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ShopifyAgent/1.0)", "Accept": "application/json"}


def _get_json(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()


def popular_products():
    """Free sources, no API key. Tries DummyJSON first, then FakeStore.
    Returns items sorted by popularity. Swap in your own supplier/CSV here."""
    try:
        data = _get_json("https://dummyjson.com/products?limit=100&sortBy=rating&order=desc")
        return [
            {
                "id": f"dj{p['id']}",
                "title": p["title"],
                "description": p.get("description", ""),
                "category": p.get("category", ""),
                "price": p["price"],
                "image": (p.get("images") or [p.get("thumbnail")])[0],
            }
            for p in data["products"]
        ]
    except Exception as e:
        print("DummyJSON failed, trying FakeStore:", e)
    items = _get_json("https://fakestoreapi.com/products")
    items.sort(key=lambda p: p["rating"]["rate"] * p["rating"]["count"], reverse=True)
    return [{**p, "id": f"fs{p['id']}"} for p in items]


def already_listed(src_id):
    q = f"tag:src-{src_id}"
    return bool(gql("query($q:String!){products(first:1,query:$q){nodes{id}}}", {"q": q})["products"]["nodes"])


def best_sellers_id():
    nodes = gql('{ collections(first:1, query:"title:Best Sellers"){ nodes{ id } } }')["collections"]["nodes"]
    return nodes[0]["id"] if nodes else None


def publish_products():
    pub = online_store_id()
    coll = best_sellers_id()
    added = 0
    for item in popular_products():
        if added >= PER_RUN:
            break
        if already_listed(item["id"]):
            continue
        res = ok(gql(
            "mutation($p:ProductCreateInput!,$m:[CreateMediaInput!]){productCreate(product:$p,media:$m)"
            "{product{id variants(first:1){nodes{id}}} userErrors{field message}}}",
            {
                "p": {
                    "title": item["title"],
                    "descriptionHtml": f"<p>{item['description']}</p>",
                    "productType": item["category"],
                    "vendor": SHOP,
                    "status": "ACTIVE",
                    "tags": ["auto-agent", f"src-{item['id']}"],
                },
                "m": [{"originalSource": item["image"], "mediaContentType": "IMAGE", "alt": item["title"]}],
            },
        )["productCreate"])
        product = res["product"]
        ok(gql(
            "mutation($id:ID!,$v:[ProductVariantsBulkInput!]!){productVariantsBulkUpdate(productId:$id,variants:$v)"
            "{userErrors{field message}}}",
            {"id": product["id"], "v": [{"id": product["variants"]["nodes"][0]["id"], "price": str(item["price"])}]},
        )["productVariantsBulkUpdate"])
        publish(product["id"], pub)
        if coll:
            ok(gql(
                "mutation($id:ID!,$p:[ID!]!){collectionAddProducts(id:$id,productIds:$p)"
                "{userErrors{field message}}}",
                {"id": coll, "p": [product["id"]]},
            )["collectionAddProducts"])
        print("published:", item["title"])
        added += 1
    print(f"{added} new product(s) live.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "setup":
        setup()
    elif cmd == "publish":
        publish_products()
    else:
        sys.exit("usage: shopify_agent.py [setup|publish]")
