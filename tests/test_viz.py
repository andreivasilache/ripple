import json
import re

import relate

from ripple.cli import main
from ripple.ingest import write_graph
from ripple.model import CallEdge, CodeIndex, FunctionInfo, ModuleInfo
from ripple.viz import graph_data, render_html, write_viz


def _conn():
    index = CodeIndex(
        modules=[ModuleInfo("shop.money", "shop/money.py", False, 10)],
        functions=[
            FunctionInfo("shop.money.a", "a", "shop.money", None, 1, 3, False),
            FunctionInfo("shop.money.b", "b", "shop.money", None, 5, 7, False),
        ],
        calls=[CallEdge("shop.money.b", "shop.money.a", 6)],
    )
    c = relate.connect(":memory:")
    write_graph(c, repo_name="shop", head_sha=None, index=index)
    return c


def test_graph_data_has_nodes_and_edges():
    with _conn() as c:
        data = graph_data(c)
    assert {n["label"] for n in data["nodes"]} == {"Repo", "Module", "Function"}
    calls = [e for e in data["edges"] if e["type"] == "CALLS"]
    assert len(calls) == 1
    ids = {n["id"]: n["name"] for n in data["nodes"]}
    assert (ids[calls[0]["s"]], ids[calls[0]["t"]]) == ("shop.money.b", "shop.money.a")


def test_html_embeds_valid_json_and_escapes_script_end():
    html = render_html({"nodes": [{"id": "1", "label": "Function", "name": "</script>x", "short": "x", "props": {}}], "edges": []})
    payload = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1)
    assert json.loads(payload.replace("<\\/", "</"))["nodes"][0]["name"] == "</script>x"


def test_write_viz_and_cli(tmp_path, capsys):
    store = tmp_path / "s.rl"
    with relate.connect(str(store)) as c:
        write_graph(c, repo_name="shop", head_sha=None, index=CodeIndex(modules=[ModuleInfo("m", "m.py", False, 1)]))
    out = tmp_path / "g.html"
    assert main(["--store", str(store), "viz", "--out", str(out)]) == 0
    assert out.read_text().startswith("<!doctype html>")
    assert "2 nodes" in capsys.readouterr().out
