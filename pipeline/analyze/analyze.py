from .call_graph import SpecialType, extract_callgraph, extract_information, generate, information_to_json, Scopes, information_to_dict
from pycparser import c_parser
from pathlib import Path

import networkx as nx
import matplotlib.pyplot as plt
import json
import os

def draw_graph(graph, output_file):
    G = nx.DiGraph(graph)
    pos = nx.shell_layout(G)
    nx.draw(G, pos, with_labels=True, node_size=1500,
            node_color="skyblue", font_size=10, arrowsize=20)
    plt.savefig(output_file)


def analyze_code(source: str, output: Path):
    parser = c_parser.CParser()
    ast = parser.parse(source)

    if not os.path.exists(output):
        os.makedirs(output)

    calls = extract_callgraph(ast)
    draw_graph(calls, output/"calls.png")

    info = json.dumps(information_to_json(analyze_stage(ast)), indent=4)
    with open(output/"info.json", "w") as file:
        file.write(info)


def analyze_dict(ast):
    return information_to_dict(extract_information(ast))


def analyze_stage(ast, path=None):
    return extract_information(ast)


def merge_info(linfo, rinfo, path):
    assert rinfo is not None, "rinfo cannot be None"

    if linfo == None:
        for item in rinfo.functions:
            if item._definition:
                item._path = path
            if item._name == "main":
                item._name = f"{item._name}#{path}"
        return rinfo

    result = Scopes()
    unique_items = {}
    for item in linfo.special_types + rinfo.special_types:
        if item._definition:
            unique_items[item._names[0]] = item
        for n in item._names_def:
            if n.name and not(n.name in unique_items):
                if item._definition and generate(n) == generate(item._definition):
                    continue
                sp = SpecialType()
                sp._definition = n
                sp._type = item._type
                sp._names.append(n.name)
                sp._inner = Scopes()
                sp._inner.special_types.append(item)
                unique_items[n.name] = sp


    result.special_types = list(unique_items.values())

    result.global_variables = list(
        {item._name: item for item in linfo.global_variables + rinfo.global_variables}.values())

    seen_names = set()
    for item in linfo.functions + rinfo.functions:
        if item._name == "main":
            item._name = f"{item._name}#{path}"
        if item._definition and item._name not in seen_names:
            if item._path == None:
                item._path = path
            result.functions.append(item)
            seen_names.add(item._name)

    result.special_names = list(
        {item._name: item for item in linfo.special_names + rinfo.special_names}.values())
    return result
