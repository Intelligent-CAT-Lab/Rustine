from pathlib import Path
import json
import os
import toml


def get_raw_cargo():
    cargo_str = """
    [package]
    name = ""
    version = "0.1.0"
    edition = "2021"

    [dependencies]
    """
    cargo = toml.loads(cargo_str)
    return cargo


def generate_code(source: Path, output: Path, test_path, example_path):
    tests = [p.stem for p in test_path]
    examples = [p.stem for p in example_path]

    with open(source, 'r') as f:
        commands = json.load(f)
    files = [Path(command["file"]).name for command in commands]

    if os.path.exists(output):
        print(f"Error, Folder {output} exist")
        return
    os.makedirs(output)
    os.makedirs(output/"src")
    Path(output/"src/lib.rs").touch()

    cargo = get_raw_cargo()
    cargo["package"]["name"] = output.name

    if examples:
        cargo["example"] = []
        os.makedirs(output/"examples")
        for example in examples:
            ex = {}
            ex["name"] = example
            ex["path"] = f"examples/{example}/{example}.rs"
            cargo["example"].append(ex)
            os.makedirs(output/"examples"/example)
            Path(output/f"examples/{example}/{example}.rs").touch()

    if tests:
        os.makedirs(output/"tests")
        for test in tests:
            Path(output/f"tests/{test}.rs").touch()

    with open(output/"Cargo.toml", 'w') as f:
        f.write(toml.dumps(cargo))


def generate_stage(source: Path, output: Path):
    pass
