from ripple.store import connect


def test_node_survives_reopen(tmp_path):
    path = tmp_path / "hello.rl"

    with connect(path) as conn:
        conn.execute("CREATE (:Function {qualname: $q})", {"q": "shop.pricing.calculate_total"})

    assert path.exists()

    with connect(path, read_only=True) as conn:
        row = conn.execute("MATCH (f:Function) RETURN f.qualname AS q, count(*) AS n").single()

    assert row["q"] == "shop.pricing.calculate_total"
    assert row["n"] == 1
