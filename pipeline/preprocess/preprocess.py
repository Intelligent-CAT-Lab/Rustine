import sys
import subprocess
import os
from pathlib import Path


def get_deps(source_code: Path, flags):
    cmd = [
        "cc",
        "-MM",
    ] + flags + [source_code]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True
        )

        deps = result.stdout.split('\\')[1:]
        dependencies = []
        for dep in deps:
            if Path(dep.strip()).suffix not in [".h", ".hpp"]:
                dependencies.append(Path(dep.strip()))
        return dependencies

    except subprocess.CalledProcessError as e:
        print("Error during preprocessing", e)
        print("Compiler output", e.stderr)
        return None
    except Exception as e:
        print("An unexpected error occurred", e)
        return None


def get_includes(source_code: Path, flags):
    fake_libc_path = f"{os.path.dirname(__file__)}/fake_libc_include"
    cmd = [
        "cc",
        "-nostdinc",
        "-M",
        "-D__attribute__(x)=",
        f"-I{fake_libc_path}",
    ] + flags + [source_code]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True
        )

        deps = result.stdout.split('\\')[1:]
        dependencies = []
        for dep in deps:
            inc = dep.split("/")[-1].strip()
            if inc not in ["_fake_typedefs.h", "_fake_defines.h"]:
                dependencies.append(f"#include <{inc}>\n")
        return dependencies

    except subprocess.CalledProcessError as e:
        print("Error during preprocessing", e)
        print("Compiler output", e.stderr)
        return None
    except Exception as e:
        print("An unexpected error occurred", e)
        return None


def resolve_preprocessors(source_codes: list[Path], flags):
    deps = []
    for source in source_codes:
        deps += get_deps(source, flags)
    deps = list(set(deps))

    fake_libc_path = f"{os.path.dirname(__file__)}/fake_libc_include"
    cmd = [
        "cc",
        "-nostdinc",
        "-E",
        "-D__attribute__(x)=",
        f"-I{fake_libc_path}",
    ] + flags + source_codes + deps

    result = None
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True
        )

        return result.stdout

    except subprocess.CalledProcessError as e:
        print("Error during preprocessing", e)
        print("Compiler output", e.stderr)
        return None
    except Exception as e:
        print("An unexpected error occurred", e)
        return None


def preprocess_code(source_codes: list[Path], result: Path, flags=[]):
    source, includes = preprocess_stage(source_codes, flags)

    if not os.path.exists(result):
        os.makedirs(result)

    with open(result/f"{source_codes[0].stem}.c", "w") as file:
        file.write(source)

    with open(result/f"{source_codes[0].stem}_includes.txt", "w") as file:
        file.write(''.join(includes))


def preprocess_stage(source_codes: list[Path], flags=[]):
    source = resolve_preprocessors(source_codes, flags)

    includes = []
    for source_code in source_codes:
        includes += get_includes(source_code, flags)

    return source, sorted(set(includes))
