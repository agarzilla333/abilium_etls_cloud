"""Synthetic smoke test for the transforms — no GCP/Shopify needed.

Run: python -m tests.smoke
Validates the ported sales + inventory logic against a tiny hand-checkable frame.
"""
import pandas as pd

from core import config, oauth, queries, tokens
from core.transforms import inventory_by_location, sales_by_location


def test_queries():
    q = queries.build("sales", ["Kick Pleat Austin", "Kick Pleat Dallas"])
    assert "FROM sales" in q
    assert "WHERE" not in q  # sales is store-wide (includes online)
    assert "DURING last_month" in q
    assert "LIMIT 1000000" in q
    assert "VISUALIZE" not in q and "WITH TOTALS" not in q

    inv = queries.build("inventory", ["Austin Store"])
    assert "FROM inventory_by_location" in inv
    assert "WHERE inventory_location_name IN ('Austin Store')" in inv
    assert "DURING today" in inv
    print("queries: OK")


def _assert_sections_tie(rep, tab):
    """Every parent row's value == the sum of its direct children (value is the
    last column: Total Sales for sales, Total Retail Value for inventory)."""
    df = rep.tabs[tab]
    levels = rep.sections[tab]
    totals = list(df.iloc[:, -1])
    for i in range(len(levels)):
        child_sum, has_child = 0.0, False
        for j in range(i + 1, len(levels)):
            if levels[j] <= levels[i]:
                break  # left this section
            if levels[j] == levels[i] + 1:
                child_sum += totals[j]
                has_child = True
        if has_child:
            assert abs(child_sum - totals[i]) < 1e-6, (tab, df.iloc[i, 0], child_sum, totals[i])


def test_sales():
    df = pd.DataFrame({
        "Product title at time of sale": ["Acme Tee", "Acme Tee", "Globex Mug", "Mystery Item"],
        "Product title": ["Acme Tee", "Acme Tee", "Globex Mug", "Acme special"],
        "Product vendor": ["Acme", None, "Globex", None],  # row 2 backfilled via title mode; row 4 via regex
        "Product type": ["Apparel", "Apparel", "Drinkware", "Apparel"],
        "Net sales": [10.0, 20.0, 5.0, 7.0],
        "Sales channel": ["Online", "Online", "POS", "POS"],
    })
    rep = sales_by_location(df)
    # Top-level (level-0) rows carry the headline totals; set_index hits them
    # since they're un-indented (children are prefixed with spaces).
    by_vendor = rep.tabs["By Vendor"].set_index("Vendor")
    # Acme: rows 1,2 (backfill) + row 4 (regex from "acme special") = 3 units, 37.0
    assert int(by_vendor.loc["acme", "Units"]) == 3, by_vendor
    assert abs(by_vendor.loc["acme", "Total Sales"] - 37.0) < 1e-9, by_vendor
    assert int(by_vendor.loc["globex", "Units"]) == 1
    assert set(rep.tabs) == {"By Vendor", "By Product", "By Channel"}

    # Sections: acme breaks down into one Apparel child summing to 37.0, and every
    # parent in every tab equals the sum of its children (channel goes 3 levels).
    assert "    Apparel" in list(rep.tabs["By Vendor"]["Vendor"])
    assert max(rep.sections["By Channel"]) == 2  # channel -> vendor -> product type
    for tab in ("By Vendor", "By Product", "By Channel"):
        _assert_sections_tie(rep, tab)
    print("sales: OK")


def test_inventory():
    df = pd.DataFrame({
        "Product vendor": ["Jungmaven", "Jungmaven", "Hanky Panky", "Drop Me"],
        "Product type": ["Hemp", "Hemp", "Lingerie", "X"],
        "Product title": ["Hemp Tee", "Hemp Tee", "Signature Brief", "Dropped"],
        "Product variant title": ["S", "M", "One Size", "Y"],
        "Product variant SKU": ["JM1", "JM2", "HP1", "D1"],
        "Ending inventory units (at location)": [3, 2, 5, 0],          # last row dropped (units 0)
        "Ending inventory retail value (at location)": [30.0, 20.0, 50.0, 99.0],
    })
    rep = inventory_by_location(df)
    inv = rep.tabs["inventory"].set_index("Designers")
    # Top-level designer rows (un-indented) carry the rolled-up totals.
    assert abs(inv.loc["jungmaven", "Total Retail Value"] - 50.0) < 1e-9, inv
    assert int(inv.loc["jungmaven", "Units"]) == 5
    assert "drop me" not in inv.index  # units==0 filtered out
    # one granular tab per designer present, with the split title/size columns
    assert "jungmaven" in rep.tabs and "hanky panky" in rep.tabs
    assert list(rep.tabs["jungmaven"].columns) == [
        "Product Type", "Product Title", "Size", "Units", "Total Retail Value"
    ]
    jm = rep.tabs["jungmaven"]
    assert set(jm["Product Title"]) == {"Hemp Tee"}
    assert set(jm["Size"]) == {"S", "M"}
    # sectioned: jungmaven expands into its Hemp child summing back to 50.0, and
    # every parent equals the sum of its children on both sectioned tabs.
    assert "    Hemp" in list(rep.tabs["inventory"]["Designers"])
    for tab in ("inventory", "by product"):
        _assert_sections_tie(rep, tab)
    print("inventory: OK")


def test_tokens():
    from unittest import mock

    client = config.get_client("prefontaine")
    now = 1_000_000
    grant = {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600}

    # Permanent tokens stay a raw string and never refresh.
    assert tokens.encode({"access_token": "perm"}) == "perm"
    assert not tokens.needs_refresh(tokens.decode("perm\n"))
    assert tokens.decode("perm\n")["access_token"] == "perm"

    bundle = tokens.decode(tokens.encode(grant, now=now))
    assert not tokens.needs_refresh(bundle, now=now + 60)
    assert tokens.needs_refresh(bundle, now=now + 3590)

    # The code exchange must ask for an expiring token.
    with mock.patch.object(oauth, "get_oauth_client_id", return_value="id"), \
         mock.patch.object(oauth, "get_oauth_client_secret", return_value="s"), \
         mock.patch.object(oauth.requests, "post") as post:
        post.return_value.json.return_value = grant
        assert tokens.decode(oauth.exchange_code(client, "c"))["refresh_token"] == "r1"
        assert post.call_args.kwargs["data"]["expiring"] == "1"

    def resolve(secret_reads, refresh):
        with mock.patch.dict("os.environ", {"GCP_PROJECT": "p"}), \
             mock.patch.object(config, "_read_token_secret", side_effect=secret_reads), \
             mock.patch.object(config, "get_oauth_client_id", return_value="id"), \
             mock.patch.object(config, "get_oauth_client_secret", return_value="s"), \
             mock.patch.object(config, "store_token") as store, \
             mock.patch.object(tokens, "refresh", side_effect=refresh) as ref:
            return config.get_token(client), store, ref

    expired, fresh = tokens.encode(grant, now=0), tokens.encode({**grant, "access_token": "a2"})
    assert resolve(["perm"], [])[0] == "perm"
    assert resolve([fresh], [])[0] == "a2"

    # Expired: refresh once, and persist the rotated refresh token.
    token, store, ref = resolve([expired, expired], [{"access_token": "a3", "refresh_token": "r3", "expires_in": 3600}])
    assert token == "a3" and ref.call_args.args[-1] == "r1"
    assert tokens.decode(store.call_args.args[1])["refresh_token"] == "r3"

    # Lost a race with another instance: use the token it stored.
    token, store, _ = resolve([expired, expired, fresh], tokens.TokenRefreshError("invalid_grant"))
    assert token == "a2" and not store.called
    print("tokens: OK")


if __name__ == "__main__":
    test_tokens()
    test_queries()
    test_sales()
    test_inventory()
    print("\nAll smoke checks passed.")
