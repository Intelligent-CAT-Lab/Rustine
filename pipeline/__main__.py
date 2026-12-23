from analyze import *
from collections import Counter
from collections import defaultdict
from decompose import *
from generate_structure import *
from pathlib import Path
from preprocess import *
from refactor import *
from translation import *
from translation.translate import print_final_statistics
from translation.llm_config import configure_llm
from post_translation_refactor import copy_and_refactor_project, refactor_project
from translation.translate import (
    translate_with_llm,
    extract_rust_components,
    get_all_rs_files,
    read_file_content_helper,
    extract_use_block,
    llm_rewrite_use_block,
    fix_missing_dependencies,
    parse_unresolved_imports,
    fix_translation,
    parse_rustc_errors,
    retrieve_icl_example,
    EMB_TOKENIZER,
    EMB_MODEL,
    EMB_DEVICE,
    rewrite_single_file,
)
from generate_structure import *
from decompose import *
#from retranslation import *
from pathlib import Path
from tree_sitter import Language, Parser
from typing import Optional
import json
import os
import re
import shutil
import subprocess
import sys
import time
import toml
import tree_sitter_rust
import typer


app = typer.Typer(name="pipeline", add_completion=False)

def setup_parser():
    """Set up the tree-sitter parser for Rust."""
    parser = Parser()
    rust_language = Language(tree_sitter_rust.language())
    parser.language = rust_language
    return parser

def instrument_function(content, new_content_idx, node):
    """Add println! statement at the start of a function's block."""
    # Get the function name
    fn_name_node = node.child_by_field_name("name")
    if not fn_name_node:
        return new_content_idx, False
    fn_name = content[fn_name_node.start_byte+new_content_idx:fn_name_node.end_byte+new_content_idx].decode("utf-8")
    #print("func:", fn_name)

    # Get the function body (block)
    body_node = node.child_by_field_name("body")
    if not body_node or body_node.type != "block":
        return new_content_idx, False

    # Find the opening brace of the function body
    start_byte = body_node.start_byte+new_content_idx
    end_byte = body_node.end_byte+new_content_idx
    body_content = content[start_byte:end_byte].decode("utf-8")
    # Insert println! after the opening brace
    insert_pos = start_byte + 1  # After the '{'
    println_stmt = f'\n\tprintln!("* {fn_name}");'
    content = content[:insert_pos] + println_stmt.encode("utf-8") + content[insert_pos:]
    
    return content, new_content_idx+len(println_stmt.encode("utf-8")), True

def process_file(file_path, parser):
    """Process a single Rust file."""
    # Read the file
    with open(file_path, "rb") as f:
        content = f.read()

    # Parse the file
    tree = parser.parse(content)
    cursor = tree.walk()
    modified = False
    new_content_idx = 0

    # Traverse the AST to find function declarations
    def traverse(node):
        nonlocal new_content_idx, modified, content
        if node.type == "function_item":
            content, new_content_idx, was_modified = instrument_function(content, new_content_idx, node)
            if was_modified:
                modified = True
        for child in node.children:
            traverse(child)

    traverse(tree.root_node)

    if modified:
        # Write the modified content back to the file
        with open(file_path, "wb") as f:
            f.write(content)
        #print(f"Modified {file_path}")

def suspiciousness_weighted_descending(input_dict,order):
    """
    Takes a dictionary with string keys (test names) and a list of tuples. The first tuple element is method that is executed prior to test/assertion failure and the next tuple element is the weight of method, depending on proximity to the failed assertion 
    dict[str, list[tuple[str, int]]]
    Returns the list of all methods that were executed by the failed tests before assertion, sorted by their aggregated weights (descending).
    """
    weight_map = defaultdict(int)

    # Aggregate weights
    for executed_methods in input_dict.values():
        for executed_method, weight in executed_methods:
            weight_map[executed_method] += weight

    if order == 'ascending':
        # Sort by total weight descending, then alphabetically
        suspicious_methods = sorted(weight_map.items(), key=lambda x: (x[1], x[0]))
        return suspicious_methods
        # Print result
        #print("Weight-based ranking ascending")
        #for method, total_weight in suspicious_methods:
        #    print(f"{method}: {total_weight}")
    else:
        # Sort by total weight descending, then alphabetically
        suspicious_methods = sorted(weight_map.items(), key=lambda x: (-x[1], x[0]))
        return suspicious_methods
        # Print result
        #print("Weight-based ranking descending")
        #for method, total_weight in suspicious_methods:
        #    print(f"{method}: {total_weight}")


def instrument(project_dir):
    if not os.path.isdir(project_dir):
        print("Invalid directory path!")
        return

    parser = setup_parser()

    for root, _, files in os.walk(project_dir):
        for file in files:
            if file.endswith(".rs"):
                file_path = os.path.join(root, file)
                process_file(file_path, parser)

def build(project_dir):
    os.chdir(project_dir)
    subprocess.run(['cargo', 'build'], capture_output=True, check=False)

def get_call_stack(exec_path):
    result = subprocess.run([exec_path], capture_output=True, text=True, check=False)
    output = result.stdout
    lines = output.strip().split('\n')
    call_stack = [line.lstrip('* ').strip() for line in lines if line.startswith('*')]
    return call_stack, result.stderr, result.returncode

def apply_algorithm(call_stack):
    result = []
    current_list = []
    for item in call_stack:
        if "test" in item:
            if current_list:
                result.append(current_list)
            current_list = [item]
        else:
            if current_list:
                current_list.append(item)
    
    if current_list:
        result.append(current_list)
    
    my_map = {item[0]: [(val, i) for i, val in enumerate(item[1:], start=1)] for item in result}
    result_weighted_descending = suspiciousness_weighted_descending(my_map,"descending")
    probably_correct = {item[0]: item[1:] for item in result}
    probably_correct.popitem()
    merged_list = []
    for value_list in probably_correct.values():
        merged_list.extend(value_list)
    merged_list = list(set(merged_list))
    
    modified_list = []
    for string, weight in result_weighted_descending:
        if string in merged_list:
            modified_list.append((string, max(weight - 1, 0)))
        else:
            modified_list.append((string, weight))
    return modified_list, probably_correct


def uncomment(file_path, line_num):
    with open(file_path, 'r') as file:
        lines = file.readlines()
    line = lines[line_num - 1]
    stripped_line = line.lstrip()
    new_line = line[:line.index('//')] + line[line.index('//') + 2:].lstrip()
    lines[line_num - 1] = new_line
    with open(file_path, 'w') as f:
        f.writelines(lines)

def comment_out(file_path, line_num):
    with open(file_path, 'r') as file:
        lines = file.readlines()
    line = lines[line_num - 1]
    stripped_line = line.lstrip()
    leading_space = len(lines[line_num - 1]) - len(stripped_line)
    line_idx = line_num - 1
    lines[line_idx] = lines[line_idx][:leading_space] + '// ' + lines[line_idx][leading_space:]
    with open(file_path, 'w') as f:
        f.writelines(lines)

def disable_panic_test(call_stack, err, project_dir):
    match = re.search(r'panicked at\s+(.+?):(\d+):(\d+)', err)
    if match and "assertion" in err:
        file_path = match.group(1)
        line_num = int(match.group(2))
        comment_out(file_path, line_num)
        return file_path, line_num
    else:
        last_test = None
        for s in reversed(call_stack):
            if "test" in s.lower():
                last_test = s
                break
        if last_test:
            command = ['grep', '-rwn', '--include=*.rs',last_test, project_dir]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            input_data = result.stdout
            lines = input_data.strip().split('\n')
            function_call_pattern = r'\b\w+\s*\(\s*\)\s*;?'
            for line in lines:
                match = re.match(r'([^:]+):(\d+):\s*(.+)', line.strip())
                if match:
                    file_name, line_number, content = match.groups()
                    if re.search(function_call_pattern, content):
                        line_number = int(line_number)
                        comment_out(file_name, line_number)
                        return file_name, line_number

def fix_the_bug(sus_functions, prev_translation):
    print("LLM is fixing suspicious functions:", sus_functions)

def get_sus_functions(call_stack, white_list, k):
    sus = []
    for st in reversed(call_stack):
        if k <= 0:
            return sus
        if st in white_list:
            continue
        else:
            sus.append(st)
            k -= 1
    return sus

@app.command()
def bugfix(project_dir: Path, test_exe: str):
    """This stage try to resolve bugs in translted rust to pass all unit tests"""
    prev_translation_path = project_dir / "translation.json"
    prev_translation = load_translation_seq(prev_translation_path)
    exec_path = f"./target/debug/{test_exe}"
    
    os.chdir(project_dir)
    project_dir = "."

    instrument(project_dir)
    commented_tests = []

    while True:
        build(project_dir)
        call_stack, err, ret = get_call_stack(exec_path)
        if not ret:
            print("Every failed test is commented out")
            break
        file, line_no = disable_panic_test(call_stack, err, project_dir)
        commented_tests.append((file, line_no))
        print("Comment ", file, line_no)
    
    idx = 0
    length = len(commented_tests)
    print("\nStart fixing ...\n")
    white_list = []

    while idx < length:
        f, l = commented_tests[idx]
        uncomment(f,l)
        build(project_dir)
        call_stack, err, ret = get_call_stack(exec_path)

        fix_the_bug(get_sus_functions(call_stack, white_list, 3), prev_translation)

        build(project_dir)
        call_stack, err, ret = get_call_stack(exec_path)

        if ret:
            print("Fix was not effective")
            comment_out(f,l)
        else:
            print("Fixed")
            white_list.append(call_stack[-1])
        idx += 1
        white_list = list(set(white_list))
        print("white list:", white_list, "\n")
    
    print("Done")

@app.command()
def preprocess(source_codes: list[Path], output_dir: Path):
    """This stage resolve C preprocessors in code and generate clean code plus list of included headers"""
    if len(source_codes) > 1 or not (source_codes[0].is_dir()):
        preprocess_code(source_codes, output_dir)
        return

    with open(source_codes[0]/"compile_commands.json", 'r') as f:
        commands = json.load(f)    
    for command in commands:
        inc = [arg for arg in command["arguments"] if arg.startswith("-I")]
        for idx in range(len(inc)) :
            if inc[idx] == "-I.":
                inc[idx] = f"-I{command['directory']}"
            elif inc[idx].startswith("-I.."):
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]
            elif inc[idx].startswith("-I/"):
                pass
            else:
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]
        preprocess_code([Path(command["file"])], output_dir, inc)


@app.command()
def refactor(source_codes: list[Path], refactored_code: Path):
    """Refactors the input C codes to prepare it for smooth translation."""
    if len(source_codes) > 1 or not (source_codes[0].is_dir()):
        source, includes = preprocess_stage(source_codes)
        refactor_code(source, includes, refactored_code, source_codes[0].stem)
        return

    with open(source_codes[0]/"compile_commands.json", 'r') as f:
        commands = json.load(f)
    for command in commands:
        inc = [arg for arg in command["arguments"] if arg.startswith("-I")]
        for idx in range(len(inc)) :
            if inc[idx] == "-I.":
                inc[idx] = f"-I{command['directory']}"
            elif inc[idx].startswith("-I.."):
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]
            elif inc[idx].startswith("-I/"):
                pass
            else:
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]
        source, includes = preprocess_stage([Path(command["file"])], inc)
        refactor_code(source, includes, refactored_code,
                      Path(command["file"]).stem)


@app.command()
def analyze(source_codes: list[Path], output_folder: Path):
    """Analyze and extract metadata from the given C code."""
    if len(source_codes) > 1 or not (source_codes[0].is_dir()):
        source, _ = preprocess_stage(source_codes)
        analyze_code(source, output_folder)
        return

    info, _, _, _, affected_func = unify(source_codes[0]/"compile_commands.json", [], [])
    info = json.dumps(information_to_json(info), indent=4)
    with open(output_folder/"info.json", "w") as file:
        file.write(info)


def unify(source, test_path, example_path, enable_refactor=True, enable_pointer_arith=True, enable_break_down=True):
    with open(source, 'r') as f:
        commands = json.load(f)

    files_path = []
    for command in commands:
        inc = [arg for arg in command["arguments"] if arg.startswith("-I")]
        for idx in range(len(inc)) :
            if inc[idx] == "-I.":
                inc[idx] = f"-I{command['directory']}"
            elif inc[idx].startswith("-I.."):
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]
            elif inc[idx].startswith("-I/"):
                pass
            else:
                inc[idx] = f"-I{command['directory']}" + "/" + inc[idx][2:]


        files_path.append((Path(command["file"]), inc))
    tests = [p.name for p in test_path]
    examples = [p.name for p in example_path]

    info = None
    test_info = {}
    example_info = {}
    all_includes = []
    affected_func = []
    for file, flags in files_path:
        if file.name in tests:
            source, includes = preprocess_stage([file], flags)
            assert source is not None, "source cannot be None"
            all_includes += includes
            ast, output, affected = refactor_stage(source, includes, enable_refactor, enable_pointer_arith, enable_break_down)
            ninfo = analyze_stage(ast, str(file))
            test_info[file.name] = merge_info(
                test_info.get(file.name, None), ninfo, str(file))
            continue

        if file.name in examples:
            source, includes = preprocess_stage([file], flags)
            all_includes += includes
            assert source is not None, "source cannot be None"
            ast, output, affected = refactor_stage(source, includes, enable_refactor, enable_pointer_arith, enable_break_down)
            ninfo = analyze_stage(ast, str(file))
            example_info[file.name] = merge_info(
                example_info.get(file.name, None), ninfo, str(file))
            continue

        source, includes = preprocess_stage([file], flags)
        all_includes += includes
        assert source is not None, "source cannot be None"
        ast, output, affected = refactor_stage(source, includes, enable_refactor, enable_pointer_arith, enable_break_down)
        affected_func += affected
        ninfo = analyze_stage(ast, str(file))
        info = merge_info(info, ninfo, file.stem)

    return info, test_info, example_info, all_includes, list(set(affected_func))


@app.command()
def decompose(
        compile_command: Path = typer.Argument(...,
                                               help="compile_commands.json"),
        output: Path = typer.Argument(..., help="Output directory."),
        test_path: Optional[list[Path]] = typer.Option(
            [], "-t", "--test", help="Path to include test files."),
        example_path: Optional[list[Path]] = typer.Option(
            [], "-e", "--example", help="Path to include example files."),
):
    """Breaks down C code into smaller, meaningful segments for translation with their dependencies"""
    compile_command = compile_command/"compile_commands.json"
    info, test_info, example_info, all_includes, affected_func = unify(
        compile_command, test_path, example_path)
    decompose_code(info, output, test_info, example_info)

@app.command()
def stat(
        compile_command: Path = typer.Argument(...,
                                               help="compile_commands.json"),
        test_path: Optional[list[Path]] = typer.Option(
            [], "-t", "--test", help="Path to include test files."),
        example_path: Optional[list[Path]] = typer.Option(
            [], "-e", "--example", help="Path to include example files."),
):
    """Print C project statistics"""
    compile_command = compile_command/"compile_commands.json"
    result = {}
    info, test_info, example_info, all_includes, affected_func = unify(compile_command, test_path, example_path, enable_refactor=False)
    result["original_code"] = stat_code(info, test_info, example_info)
    
    info, test_info, example_info, all_includes, affected_func = unify(compile_command, test_path, example_path)
    result["refactored_code"] = stat_code(info, test_info, example_info)
    print(json.dumps(result, indent=4))


@app.command()
def evaluate():
    """Evaluate the translated Rust code compared to the C source."""
    print("evaluate")


@app.command()
def ablate(
    source_dir: Path = typer.Argument(..., help="Project root containing compile_commands.json or that file itself"),
    rust_project_root: Path = typer.Argument(..., help="Rust project root (has Cargo.toml)"),
    original_translation_json: Path = typer.Argument(..., help="Path to original translation.json"),
    enable_break_down: bool = typer.Option(False, "--enable-break-down")
):
    # Build translation sequence with pointer arithmetic disabled
    cc = source_dir / "compile_commands.json" if source_dir.is_dir() else source_dir
    info, test_info, example_info, all_includes, affected_func = unify(
        str(cc), [], [], enable_pointer_arith=False, enable_break_down=True
    )
    _, pointer_disabled_seq = decompose_stage(info, test_info, example_info, affected_func=affected_func)

    # Try load original translation.json; if missing, operate on pointer-disabled seq only
    no_original = False
    try:
        original_units = load_translation_seq(original_translation_json)
    except Exception:
        original_units = None
        no_original = True

    if not no_original and original_units is not None:
        # Copy fresh source_code from pointer-disabled seq into original units
        for name, unit in original_units.items():
            try:
                if name in pointer_disabled_seq:
                    src = getattr(pointer_disabled_seq[name], "source_code", None)
                    if src:
                        unit.source_code = src
            except Exception:
                pass
        # Operate on the original units (with copied source_code)
        translation_seq = original_units
    else:
        # Fallback: operate directly on refactored (pointer-disabled) sequence
        # Additionally, build a pointer-enabled sequence to propagate is_pointer_refactored flags
        info_en, test_en, example_en, _, affected_en = unify(
            str(cc), [], [],  enable_pointer_arith=True, enable_break_down=True
        )
        _, pointer_enabled_seq = decompose_stage(info_en, test_en, example_en, affected_func=affected_en)

        # Propagate is_pointer_refactored flags from enabled -> disabled seq
        for name, src_unit in pointer_enabled_seq.items():
            try:
                if name in pointer_disabled_seq:
                    setattr(pointer_disabled_seq[name], "is_pointer_refactored", getattr(src_unit, "is_pointer_refactored", False))
            except Exception:
                pass

        translation_seq = pointer_disabled_seq

    # Select targets
    targets = []
    for name, obj in translation_seq.items():
        try:
            if getattr(obj, "is_pointer_refactored", False) and getattr(obj, "hint", None) == "functions":
                targets.append(name)
        except Exception:
            continue

    def get_target_function_name(unit_name: str, unit_obj) -> str:
        key = unit_obj.get("key") if isinstance(unit_obj, dict) else None
        if isinstance(key, str) and key.strip():
            return key.strip()
        # Derive from unit_name when not available
        if isinstance(unit_name, str):
            if unit_name.startswith("main#"):
                return "main"
            if "#" in unit_name:
                return unit_name.split("#", 1)[1]
            return unit_name
        return "main"

    def try_direct_replace_in_files(old_snippet: str, new_snippet: str) -> bool:
        if not old_snippet:
            return False
        for rs_path in rust_project_root.rglob("*.rs"):
            try:
                content = rs_path.read_text(encoding="utf-8")
            except Exception:
                continue
            if old_snippet in content:
                updated = content.replace(old_snippet, new_snippet)
                if updated != content:
                    rs_path.write_text(updated, encoding="utf-8")
                    return True
        return False

    def find_file_and_old_func_by_name(func_name: str):
        print("I'm here too")
        candidates = []
        print(rust_project_root)
        for rs_path in rust_project_root.rglob("*.rs"):
            try:
                content = rs_path.read_text(encoding="utf-8")
            except Exception:
                continue
            if f"fn {func_name}" in content:
                candidates.append(rs_path)
                print(f"Candidate file for function {func_name}: {rs_path}")
        for rs_path in candidates:
            try:
                content = rs_path.read_text(encoding="utf-8")
            except Exception:
                continue
            func_block = extract_rust_components(content, func_name)
            print(func_block)
            if func_block:
                return rs_path, func_block
        return None, None

    def extract_func_from_new_code(new_code: str, func_name: str) -> str:
        if not new_code:
            return new_code
        try:
            block = extract_rust_components(new_code, func_name)
            if block:
                return block
        except Exception:
            pass
        return new_code

    def quick_cargo_check() -> tuple[bool, str]:
        try:
            env = os.environ.copy()
            env["RUSTFLAGS"] = "-Awarnings"
            subprocess.run(
                ["cargo", "check"],
                cwd=rust_project_root,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            return True, ""
        except subprocess.CalledProcessError as e:
            return False, e.stderr

    def cargo_fix_loop(unit_name: str, unit) -> bool:
        total_cargo_attempts = 0
        MAX_CARGO_ITERATIONS = 31
        light_fixes_count_current_version = 0
        MAX_LIGHT_FIXES_PER_VERSION = 8
        r1_fix_tried_current_version = False
        icl_fix_tried_current_version = False
        ICL_JSONL_PATH = "icl.jsonl"

        while total_cargo_attempts < MAX_CARGO_ITERATIONS:
            env = os.environ.copy()
            env["RUSTFLAGS"] = "-Awarnings"
            try:
                subprocess.run(
                    ["cargo", "check"],
                    cwd=rust_project_root,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
                return True
            except subprocess.CalledProcessError as e:
                total_cargo_attempts += 1
                error_output = e.stderr
                if total_cargo_attempts >= MAX_CARGO_ITERATIONS:
                    break

                unresolved_imports_initial = parse_unresolved_imports(error_output)
                if unresolved_imports_initial:
                    original_code_no_use_for_use_fix = "\n".join(
                        line for line in unit.translated_code.splitlines()
                        if not re.match(r'^\s*use\s+.*;', line)
                    )
                    for rs_file_path_for_use_fix in get_all_rs_files(rust_project_root):
                        content = read_file_content_helper(rs_file_path_for_use_fix)
                        if original_code_no_use_for_use_fix in content:
                            use_block = extract_use_block(content)
                            if use_block:
                                new_use_block = llm_rewrite_use_block(use_block, error_output)
                                if new_use_block.strip() != use_block.strip():
                                    changed_in_fs = rewrite_single_file(rs_file_path_for_use_fix, new_use_block)
                                    if changed_in_fs:
                                        ok_after_use_fix, err_after_use = quick_cargo_check()
                                        if ok_after_use_fix:
                                            return True
                                        else:
                                            error_output = err_after_use
                            break
                    current_unresolved_after_use_attempt = parse_unresolved_imports(error_output)
                    if current_unresolved_after_use_attempt:
                        fix_missing_dependencies(rust_project_root, error_output, current_unresolved_after_use_attempt, unit)
                    continue

                current_code_that_failed = unit.translated_code
                current_code_no_use_for_replacement_ref = "\n".join(
                    line for line in current_code_that_failed.splitlines()
                    if not re.match(r'^\s*use\s+.*;', line)
                )

                llm_fixed_code = None
                if light_fixes_count_current_version < MAX_LIGHT_FIXES_PER_VERSION:
                    llm_fixed_code = fix_translation(
                        unit_name, translation_seq, error_output, rust_project_root,
                        if_r1=False, icl_example=None
                    )
                    light_fixes_count_current_version += 1
                    r1_fix_tried_current_version = False
                    icl_fix_tried_current_version = False
                elif not r1_fix_tried_current_version:
                    llm_fixed_code = fix_translation(
                        unit_name, translation_seq, error_output, rust_project_root,
                        if_r1=True, icl_example=None
                    )
                    r1_fix_tried_current_version = True
                    icl_fix_tried_current_version = False
                elif not icl_fix_tried_current_version:
                    current_error_codes = parse_rustc_errors(error_output)
                    retrieved_example = None
                    if current_error_codes and EMB_TOKENIZER and EMB_MODEL:
                        retrieved_example = retrieve_icl_example(
                            current_error_codes,
                            current_code_that_failed,
                            ICL_JSONL_PATH,
                            EMB_TOKENIZER, EMB_MODEL, EMB_DEVICE
                        )
                    llm_fixed_code = fix_translation(
                        unit_name, translation_seq, error_output, rust_project_root,
                        if_r1=True, icl_example=retrieved_example
                    )
                    icl_fix_tried_current_version = True
                else:
                    light_fixes_count_current_version = 0
                    r1_fix_tried_current_version = False
                    icl_fix_tried_current_version = False

                if llm_fixed_code:
                    llm_fixed_code_no_use = "\n".join(
                        line for line in llm_fixed_code.splitlines()
                        if not re.match(r'^\s*use\s+.*;', line)
                    )
                    if llm_fixed_code_no_use.strip() != current_code_no_use_for_replacement_ref.strip():
                        unit.translated_code = llm_fixed_code
                        for rs_file_path in get_all_rs_files(rust_project_root):
                            file_content = read_file_content_helper(rs_file_path)
                            if current_code_no_use_for_replacement_ref in file_content:
                                new_file_content = file_content.replace(current_code_no_use_for_replacement_ref, llm_fixed_code)
                                try:
                                    Path(rs_file_path).write_text(new_file_content, encoding="utf-8")
                                    break
                                except Exception:
                                    pass

        return False

    report = {"retranslated": [], "skipped": [], "fix_failed": []}
    for unit_name in targets:
        unit = translation_seq.get(unit_name)
        if unit is None:
            report["skipped"].append({"unit": unit_name, "reason": "unit_not_in_current_seq"})
            continue
        try:
            new_code = translate_with_llm(unit, translation_seq, rust_project_root)
        except Exception as e:
            report["skipped"].append({"unit": unit_name, "reason": f"llm_error: {e}"})
            continue
        if not isinstance(new_code, str) or not new_code.strip():
            report["skipped"].append({"unit": unit_name, "reason": "empty_new_code"})
            continue

        # If we do not have original json, skip whole-snippet replacement
        if not no_original and original_units is not None:
            original_obj = original_units.get(unit_name)
            old_code = getattr(original_obj, "translated_code", "") or ""
            if try_direct_replace_in_files(old_code, new_code):
                report["retranslated"].append({"unit": unit_name, "mode": "direct_snippet_replace"})
                unit.translated_code = new_code
                if not cargo_fix_loop(unit_name, unit):
                    report["fix_failed"].append(unit_name)
                continue

        # Function-name-based replacement (always used when no_original)
        func_name = get_target_function_name(unit_name, unit if no_original else original_obj)
        print("I' here")
        print(func_name)
        rs_file, old_func_block = find_file_and_old_func_by_name(func_name)
        if rs_file and old_func_block:
            new_func_block = extract_func_from_new_code(new_code, func_name)
            try:
                content = rs_file.read_text(encoding="utf-8")
            except Exception:
                report["skipped"].append({"unit": unit_name, "reason": "file_read_error", "file": str(rs_file)})
                continue
            if old_func_block in content:
                updated = content.replace(old_func_block, new_func_block)
                if updated != content:
                    rs_file.write_text(updated, encoding="utf-8")
                    report["retranslated"].append({"unit": unit_name, "mode": "function_block_replace", "file": str(rs_file), "function": func_name})
                    print(f"Replaced function {func_name} in {rs_file}")
                    unit.translated_code = new_func_block
                    if not cargo_fix_loop(unit_name, unit):
                        report["fix_failed"].append(unit_name)
                    continue

        report["skipped"].append({"unit": unit_name, "reason": "no_match_for_replacement"})

    out_report = original_translation_json.with_name("pointer_arith_ablation_report.json")
    with open(out_report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

def placement(translation_seq, output):
    output_in = output.stem
    have_main = []
    for unit_name, u in translation_seq.items():
        if not u.is_cyclic_merged:
            unit = u
            if unit.section == "src":
                f_name = to_snake_case(unit.file)
                if f_name == "main.rs":
                    f_name = "main_1.rs"
                exist = os.path.exists(output/unit.section/f_name)
                is_main = False
                with open(output/unit.section/f_name, "a") as f:
                    if not exist and unit.hint != "functions":
                        print("use crate::*;\n", file=f)
                    if unit.hint == "functions":
                        if unit.key.startswith("main#"):
                            is_main = True
                            have_main.append(unit.key)
                        if not exist and not is_main:
                            print("use crate::*;\n", file=f)
                        if not is_main:
                            if unit.params:
                                p = ", ".join(unit.params)
                                print(f"pub fn {unit.key}(/* {p} */)" + " {\n\ttodo!();\n}", file=f)
                            else:
                                print(f"pub fn {unit.key}()" + " {\n\ttodo!();\n}", file=f)
                        else:
                            if exist:
                                filename = to_snake_case(unit.file[:-3]) + "_main.rs"
                                with open(output/unit.section/filename, "a") as ff:
                                    if unit.params:
                                        p = ", ".join(unit.params)
                                        print(f"use {output_in}::*;\nuse std::env;\n\nfn main(/* {p} */)" + " {\n\tlet args: Vec<String> = env::args().collect();\n\ttodo!();\n}", file=ff)
                                    else:
                                        print(f"use {output_in}::*;\n\nfn main()" + " {\n\ttodo!();\n}", file=ff)
                                with open(output/"Cargo.toml", 'a') as c:
                                    print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{filename}\"", file=c)
                            else:
                                if unit.params:
                                    p = ", ".join(unit.params)
                                    print(f"use {output_in}::*;\nuse std::env;\n\nfn main(/* {p} */)" + " {\n\tlet args: Vec<String> = env::args().collect();\n\ttodo!();\n}", file=f)
                                else:
                                    print(f"use {output_in}::*;\n\nfn main()" + " {\n\ttodo!();\n}", file=f)
                                with open(output/"Cargo.toml", 'a') as c:
                                    print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{to_snake_case(unit.file)}\"", file=c)
                    else:
                        if unit.source_code:
                            for line in unit.source_code.splitlines():
                                print(f"// {line}", file=f)
                        print("", file=f)
                if not exist and not is_main:
                    with open(output/unit.section/"lib.rs", "a") as lib:
                        print(
                            f"pub mod {Path(f_name).stem};", file=lib)
                        print(
                            f"pub use {Path(f_name).stem}::*;\n", file=lib)
            elif unit.section == "tests":
                filename = to_snake_case(unit.file) + ".rs"
                with open(output/unit.section/filename, "a") as f:
                    print(f"use {output.stem}::*;", file=f)
                    print(unit.source_code, file=f)
            elif unit.section == "examples":
                filename = to_snake_case(unit.file) + ".rs"
                with open(output/unit.section/unit.file/filename, "a") as f:
                    print(f"use {output.stem}::*;", file=f)
                    print(unit.source_code, file=f)
        else:
            for unit in u.cyclic_merged_items:
                if unit.section == "src":
                    f_name = to_snake_case(unit.file)
                    if f_name == "main.rs":
                        f_name = "main_1.rs"
                    exist = os.path.exists(output/unit.section/f_name)
                    is_main = False
                    with open(output/unit.section/f_name, "a") as f:
                        if not exist and unit.hint != "functions":
                            print("use crate::*;\n", file=f)
                        if unit.hint == "functions":
                            if unit.key.startswith("main#"):
                                is_main = True
                                have_main.append(unit.key)
                            if not exist and not is_main:
                                print("use crate::*;\n", file=f)
                            if not is_main:
                                if unit.params:
                                    p = ", ".join(unit.params)
                                    print(f"pub fn {unit.key}(/* {p} */)" + " {\n\ttodo!();\n}", file=f)
                                else:
                                    print(f"pub fn {unit.key}()" + " {\n\ttodo!();\n}", file=f)
                            else:
                                if exist:
                                    filename = to_snake_case(unit.file[:-3]) + "_main.rs"
                                    with open(output/unit.section/filename, "a") as ff:
                                        if unit.params:
                                            p = ", ".join(unit.params)
                                            print(f"use {output_in}::*;\nuse std::env;\n\nfn main(/* {p} */)" + " {\n\tlet args: Vec<String> = env::args().collect();\n\ttodo!();\n}", file=ff)
                                        else:
                                            print(f"use {output_in}::*;\n\nfn main()" + " {\n\ttodo!();\n}", file=ff)
                                    with open(output/"Cargo.toml", 'a') as c:
                                        print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{filename}\"", file=c)
                                else:
                                    if unit.params:
                                        p = ", ".join(unit.params)
                                        print(f"use {output_in}::*;\nuse std::env;\n\nfn main(/* {p} */)" + " {\n\tlet args: Vec<String> = env::args().collect();\n\ttodo!();\n}", file=f)
                                    else:
                                        print(f"use {output_in}::*;\n\nfn main()" + " {\n\ttodo!();\n}", file=f)
                                    with open(output/"Cargo.toml", 'a') as c:
                                        print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{to_snake_case(unit.file)}\"", file=c)
                        else:
                            if unit.source_code:
                                for line in unit.source_code.splitlines():
                                    print(f"// {line}", file=f)
                            print("", file=f)
                    if not exist and not is_main:
                        with open(output/unit.section/"lib.rs", "a") as lib:
                            print(
                                f"pub mod {Path(f_name).stem};", file=lib)
                            print(
                                f"pub use {Path(f_name).stem}::*;\n", file=lib)
                elif unit.section == "tests":
                    filename = to_snake_case(unit.file) + ".rs"
                    with open(output/unit.section/filename, "a") as f:
                        print(f"use {output.stem}::*;", file=f)
                        print(unit.source_code, file=f)
                elif unit.section == "examples":
                    filename = to_snake_case(unit.file) + ".rs"
                    with open(output/unit.section/unit.file/filename, "a") as f:
                        print(f"use {output.stem}::*;", file=f)
                        print(unit.source_code, file=f)


def ensure_file_import(output: Path):
    """
    Recursively traverse all `.rs` files under the `output` directory.
    For each file:
      1. Check if the keyword 'File' appears anywhere in the content.
      2. Check if the line 'use std::fs::File;' is missing.
      3. If 'File' is present and the import is missing, prepend 'use std::fs::File;' at the beginning of the file.
    """

    # Search for all `.rs` files within the output directory (recursively).
    for rs_file in output.rglob("*.rs"):
        # Read the file content.
        content = rs_file.read_text(encoding="utf-8")

        # Check if 'File' appears, and if the import line is missing.
        # This simple approach may insert the import even if "File" is in a comment or string.
        # For more accuracy, you might consider using a regular expression or Rust AST parsing.
        if "File" in content and "use std::fs::File;" not in content:
            # Prepend the import statement at the top.
            new_content = f"use std::fs::File;\n{content}"
            rs_file.write_text(new_content, encoding="utf-8")
            print(f"Inserted 'use std::fs::File;' into {rs_file}")
        if "FILE" in content and "use libc::FILE;" not in content:
            new_content = f"use libc::FILE;\n{content}"
            rs_file.write_text(new_content, encoding="utf-8")
            print(f"Inserted 'use libc::FILE;' into {rs_file}")
def ensure_libc_dependency(cargo_toml_path: Path):
    """
    Ensures that Cargo.toml contains a `[dependencies]` section
    and includes `libc = "0.2"`.
    """
    if not cargo_toml_path.exists():
        return  # No Cargo.toml? Skip.

    content = cargo_toml_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    has_dependencies_section = False
    has_libc = False
    inside_dependencies = False

    new_lines = []

    for line in lines:
        stripped = line.strip()

        # Check if we've hit a new [section], including [dev-dependencies] etc.
        if stripped.startswith("[") and stripped.endswith("]"):
            # If we were inside `[dependencies]`, but didn't see libc, 
            # we'll add it before closing out the block.
            if inside_dependencies and not has_libc:
                new_lines.append('libc = "0.2"')

            inside_dependencies = False

            # Check if this line is exactly "[dependencies]"
            if stripped == "[dependencies]":
                has_dependencies_section = True
                inside_dependencies = True

            new_lines.append(line)
            continue

        # If we're currently in the [dependencies] block
        if inside_dependencies:
            # Check if this line declares libc already
            if stripped.startswith("libc "):
                has_libc = True

        new_lines.append(line)

    # If we finished all lines:
    # 1) If we ended in the dependencies block and never saw libc, add it now.
    if inside_dependencies and not has_libc:
        new_lines.append('libc = "0.2"')
        inside_dependencies = False

    # 2) If no [dependencies] section was found at all, append one at the end.
    if not has_dependencies_section:
        new_lines.append("\n[dependencies]")
        new_lines.append('libc = "0.2"')

    # Write updated content back to Cargo.toml
    updated_content = "\n".join(new_lines) + "\n"
    cargo_toml_path.write_text(updated_content, encoding="utf-8")
    print("Ensured libc dependency in Cargo.toml")


def update_cargo_toml_name(cargo_toml_path, new_name):
    # Read the Cargo.toml content
    with open(cargo_toml_path, "r") as f:
        cargo_data = toml.load(f)
    # Update the [package] name to new_name (i.e., output.stem)
    if "package" in cargo_data:
        cargo_data["package"]["name"] = new_name
    cargo_data.pop("bin", None)  
    # Write the updated content back to Cargo.toml
    with open(cargo_toml_path, "w") as f:
        toml.dump(cargo_data, f)
    
# def translation_placment(translation_seq, output):
#     output_in = output.stem
#     have_main = []
#     for unit_name, unit in translation_seq.items():
#         if unit.translated_code == None:
#             continue
#         if unit.section == "src":
#             exist = os.path.exists(output/unit.section/to_snake_case(unit.file))
#             is_main = False
#             with open(output/unit.section/to_snake_case(unit.file), "a") as f:
#                 if not exist and unit.hint != "functions":
#                     print("use crate::*;\n", file=f)
#                 if unit.hint == "functions":
#                     if unit.key.startswith("main#"):
#                         is_main = True
#                         have_main.append(unit.key)
#                     if not exist and not is_main:
#                         print("use crate::*;\n", file=f)
#                     if not is_main:
#                         print(unit.translated_code, file=f)
#                     else:
#                         if exist:
#                             filename = to_snake_case(unit.file[:-3]) + "_main.rs"
#                             with open(output/unit.section/filename, "a") as ff:
#                                 print(f"use {output_in}::*;\n\n{unit.translated_code}", file=ff)
#                             # with open(output/"Cargo.toml", 'a') as c:
#                             #     print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{filename}\"", file=c)
#                         else:
#                             print(f"use {output_in}::*;\n\n{unit.translated_code}", file=f)
#                             # with open(output/"Cargo.toml", 'a') as c:
#                             #     print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{to_snake_case(unit.file)}\"", file=c)
#                 else:
#                     print(f"{unit.translated_code}\n", file=f)
#             if not exist and not is_main:
#                 with open(output/unit.section/"lib.rs", "a") as lib:
#                     print(
#                         f"pub mod {Path(to_snake_case(unit.file)).stem};", file=lib)
#                     print(
#                         f"pub use {Path(to_snake_case(unit.file)).stem}::*;\n", file=lib)
#         elif unit.section == "tests":
#             filename = to_snake_case(unit.file) + ".rs"
#             with open(output/unit.section/filename, "a") as f:
#                 print(f"use {output.stem}::*;", file=f)
#                 print(unit.translated_code, file=f)
#         elif unit.section == "examples":
#             filename = to_snake_case(unit.file) + ".rs"
#             with open(output/unit.section/unit.file/filename, "a") as f:
#                 print(f"use {output.stem}::*;", file=f)
#                 print(unit.translated_code, file=f)
#     ensure_file_import(output)
#     cargo_toml_path = output / "Cargo.toml"
#     ensure_libc_dependency(cargo_toml_path)
#     deduplicate_use_statements(output)
#     update_cargo_toml_name(cargo_toml_path, output_in)

def ffi_linked_libraries(all_includes, output):
    link = None
    includes = []
    need_ffi = False

    if "#include <_X11_fake_defines.h>\n" in all_includes:
        link = "X11"
        includes.append("#include <X11/Xlib.h>")
        need_ffi = True
    
    if not need_ffi:
        return

    build_rs = f"""
use std::env;
use std::path::PathBuf;

fn main() {{
    println!("cargo:rustc-link-lib={link}");

    bindgen::Builder::default()
        .header("wrapper.h")
        .disable_header_comment()
        .raw_line("// @generated")
        .ctypes_prefix("std::os::raw")
        .generate_block(true)
        .impl_debug(true)
        .derive_default(true)
        .layout_tests(false)
        .allowlist_file("/usr/include/{link}/.*")
        .generate()
        .expect("Unable to generate bindings")
        .write_to_file(PathBuf::from(env::var("OUT_DIR").unwrap()).join("bindings.rs"))
        .expect("Couldn't write bindings!");
}}
    """

    src_ffi = """
include!(concat!(env!("OUT_DIR"), "/bindings.rs"));
    """

    lib_rs = """
pub mod ffi;
pub use ffi::*;
    """

    with open(output/"build.rs", "w") as f:
        print(build_rs, file=f)
    
    with open(output/"src"/"ffi.rs", "w") as f:
        print(src_ffi, file=f)
    
    with open(output/"src"/"lib.rs", "a") as f:
        print(lib_rs, file=f)

    with open(output/"wrapper.h", "w") as f:
        for inc in includes:
            print(inc, file=f)

    LIBC_DEPENDENCY = {"libc": "0.2"}
    BINDGEN_DEPENDENCY = {"bindgen": "0.69.0"}

    with open(output/"Cargo.toml", "r") as f:
        cargo = toml.load(f)
    cargo["dependencies"].update(LIBC_DEPENDENCY)
    cargo["build-dependencies"] = {}
    cargo["build-dependencies"].update(BINDGEN_DEPENDENCY)
    with open(output/"Cargo.toml", "w") as f:
        toml.dump(cargo, f)

@app.command()
def generate(
        compile_command: Path = typer.Argument(...,
                                               help="compile_commands.json."),
        output: Path = typer.Argument(..., help="Output directory."),
        test_path: Optional[list[Path]] = typer.Option(
            [], "-t", "--test", help="Path to include test files."),
        example_path: Optional[list[Path]] = typer.Option(
            [], "-e", "--example", help="Path to include example files."),
):
    """Generate a project template structure for Rust. """
    compile_command = compile_command/"compile_commands.json"
    info, test_info, example_info, all_includes, affected_func = unify(compile_command, test_path, example_path)
    _, translation_seq = decompose_stage(info, test_info, example_info, affected_func=affected_func)
    generate_code(compile_command, output, test_path, example_path)
    placement(translation_seq, output)
    ffi_linked_libraries(all_includes, output)

def copy_directory_structure(src: Path, dst: Path):
    for root, dirs, _ in os.walk(src):
        rel_path = Path(root).relative_to(src)
        target_dir = dst / rel_path
        target_dir.mkdir(parents=True, exist_ok=True)

@app.command()
def reconstruct(
    src: Path = typer.Argument(..., help="Source JSON file."),
    dst: Path = typer.Argument(..., help="Destination JSON file."),
):
    """Reconstruct the destination JSON file from the source JSON file."""
    print(f"Reconstructing {src} to {dst}")
    src_translation_seq = load_translation_seq(src)
    dst_translation_seq = load_translation_seq(dst)
    count = 0
    for unit_name, unit in src_translation_seq.items():
        if unit_name in dst_translation_seq and src_translation_seq[unit_name].source_code == dst_translation_seq[unit_name].source_code:
            print(f"Reconstructing {unit_name}")
            dst_translation_seq[unit_name].translated_code = unit.translated_code
            count += 1
    print(f"Reconstructed {count} units, dst has {len(dst_translation_seq)} units, src has {len(src_translation_seq)} units")
    dump_translation_seq(dst_translation_seq, dst)
    print("Done!")

@app.command()
def translate(
        source: Path = typer.Argument(..., help="compile_commands.json"),
        input: Path = typer.Argument(..., help="Input directory."),
        output: Path = typer.Argument(..., help="Output directory."),
        test_path: Optional[list[Path]] = typer.Option(
            [], "-t", "--test", help="Path to include test files."),
        example_path: Optional[list[Path]] = typer.Option(
            [], "-e", "--example", help="Path to include example files."),
        model: Optional[str] = typer.Option(
            None, "--model", help="LLM model ID; overrides RUSTINE_MODEL."),
        base_url: Optional[str] = typer.Option(
            None, "--base-url", help="API base URL; overrides OPENAI_BASE_URL."),
        reasoning_model: Optional[str] = typer.Option(
            None, "--reasoning-model", help="Model for long functions and escalated repairs; defaults to --model when set."),
        max_output_tokens: Optional[int] = typer.Option(
            None, "--max-output-tokens", min=1, help="Output token limit for all LLM requests; overrides RUSTINE_MAX_OUTPUT_TOKENS."),
        post_refactor: bool = typer.Option(
            False, "--post-refactor", help="Refactor Rust units in translation order after translation completes."),
        refactor_instructions: str = typer.Option(
            "", "--refactor-instructions", help="Additional instructions for post-translation refactoring."),
):
    """Translate C to Rust segment by segment using an LLM. """
    try:
        llm_config = configure_llm(
            model=model, base_url=base_url, reasoning_model=reasoning_model,
            max_output_tokens=max_output_tokens,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    print(f"LLM endpoint: {llm_config.base_url}; model: {llm_config.model}; repair model: {llm_config.reasoning_model}")
    # Start translation statistics tracking and timing
    start_time = time.time()
    print("=== TRANSLATION PROCESS STARTED ===")
    
    # Check if output directory exists and validate its contents
    if output.exists():
        # Get all files and directories in the output directory
        output_contents = list(output.iterdir())
        
        # Allow empty directory or directory with only translation.json
        if len(output_contents) == 0:
            print(f"Output directory {output} exists but is empty, proceeding...")
        elif len(output_contents) == 1 and output_contents[0].name == "translation.json":
            print(f"Output directory {output} contains only translation.json, proceeding with partial translation...")
        else:
            print(f"Error: Output directory {output} must be empty or contain only translation.json")
            print(f"Current contents: {[item.name for item in output_contents]}")
            print("Please clean the output directory before proceeding.")
            raise typer.Exit(code=1)
    else:
        print("Creating output directory:", output)
        output.mkdir(parents=True, exist_ok=True)
    info, test_info, example_info, all_includes, affected_func = unify(source, test_path, example_path, enable_break_down=False)
    json_path = output / "translation.json"
    if json_path.exists():
        print(f"Loading translation sequence from {json_path}")
        translation_seq = load_translation_seq(json_path)
    else:
        print("Decomposing code...")
        root, translation_seq = decompose_stage(info, test_info, example_info, affected_func=affected_func)
    
    # Always ensure directory structure and Cargo.toml are set up
    cargo_toml_src = input / "Cargo.toml"
    cargo_toml_dst = output / "Cargo.toml"
    if not cargo_toml_dst.exists():
        if cargo_toml_src.exists():
            shutil.copy(cargo_toml_src, cargo_toml_dst)
        else:
            typer.echo("No Cargo.toml found in input directory, skipping copy.")
    copy_directory_structure(input, output)
    if cargo_toml_dst.exists():
        update_cargo_toml_name(cargo_toml_dst, output.stem)
    ffi_linked_libraries(all_includes, output)
    translate_units(translation_seq, output)
    translation_json_path = output / "translation.json"
    translation_json_path.parent.mkdir(parents=True, exist_ok=True)
    dump_translation_seq(translation_seq, translation_json_path)
    if post_refactor:
        report = refactor_project(output, instructions=refactor_instructions)
        print(f"Post-refactoring results: {dict(Counter(item['status'] for item in report.values()))}")
    
    # End translation statistics tracking and print final results
    end_time = time.time()
    total_time = end_time - start_time
    
    print_final_statistics()
    print(f"\n=== TOTAL TRANSLATION TIME: {total_time:.2f} seconds ===")
    print("=== TRANSLATION PROCESS COMPLETED ===")

@app.command("post-translation-refactor")
def post_translation_refactor(
        source: Path = typer.Argument(..., help="Translated Rust project containing translation.json."),
        output: Path = typer.Argument(..., help="New output directory for the refactored project."),
        model: Optional[str] = typer.Option(None, "--model", help="LLM model ID; overrides RUSTINE_MODEL."),
        base_url: Optional[str] = typer.Option(None, "--base-url", help="API base URL; overrides OPENAI_BASE_URL."),
        max_output_tokens: Optional[int] = typer.Option(None, "--max-output-tokens", min=1),
        instructions: str = typer.Option("", "--instructions", help="Additional refactoring instructions."),
        max_attempts: int = typer.Option(3, "--max-attempts", min=1, help="Maximum attempts per unit."),
):
    """Refactor existing Rust units one by one in their original translation order."""
    try:
        configure_llm(model=model, base_url=base_url, max_output_tokens=max_output_tokens)
        report = copy_and_refactor_project(
            source, output, instructions=instructions, max_attempts=max_attempts,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Post-refactoring results: {dict(Counter(item['status'] for item in report.values()))}")

@app.command()
def retranslate(
        source: Path = typer.Argument(..., help="Source directory."),
        input: Path = typer.Argument(..., help="Input JSON file."),
        # output: Path = typer.Argument(..., help="Output directory."),
):
    translation_seq = load_translation_seq(input)
    print(translation_seq)
    # Check if source directory exists
    if not source.exists() or not source.is_dir():
        typer.echo(f"Error: Source directory {source} does not exist.", err=True)
        raise typer.Exit(code=1)
    
    # Find Cargo.toml file
    cargo_toml_path = source / "Cargo.toml"
    if not cargo_toml_path.exists():
        typer.echo(f"Error: Cargo.toml not found in {source}", err=True)
        raise typer.Exit(code=1)
    
    # Parse Cargo.toml
    try:
        with open(cargo_toml_path, 'r', encoding='utf-8') as f:
            cargo_config = toml.load(f)
    except Exception as e:
        typer.echo(f"Error parsing Cargo.toml: {e}", err=True)
        raise typer.Exit(code=1)
    
    # Find bins with "test" in their name
    test_bins = []
    if 'bin' in cargo_config:
        for bin_config in cargo_config['bin']:
            if 'name' in bin_config and 'test' in bin_config['name'].lower():
                test_bins.append(bin_config['name'])
    
    if not test_bins:
        typer.echo("No test binaries found in Cargo.toml", err=True)
        return
    env = os.environ.copy()   
    env["RUSTFLAGS"] = "-Awarnings"
    env["RUST_BACKTRACE"] = "1"
    # Run each test binary
    for bin_name in test_bins:
        typer.echo(f"\n🚀 Running: cargo run --bin {bin_name}")
        run_result = subprocess.run(
            ["cargo", "run", "--bin", bin_name],
            cwd=source,
            text=True,
            env=env,
            capture_output=True
        )
        
        # Print stdout if available
        if run_result.stdout:
            typer.echo(run_result.stdout)
        
        # Print stderr if available and analyze backtrace
        if run_result.stderr:
            typer.echo(run_result.stderr, err=True)
            
            # Analyze backtrace if present
            if "panicked at" in run_result.stderr and "stack backtrace:" in run_result.stderr:
                print("analyze_backtrace_output")
                function_locations = analyze_backtrace_output(
                    run_result.stderr, 
                    str(source)
                )
                
                # Only process the first user function (top of the stack)
                if function_locations:
                    first_function = function_locations[0]  # Only take the first one
                    typer.echo("\n🔍 Function Analysis:")
                    typer.echo(f"  📍 {first_function['function_name']} at {first_function['location']}")
                    
                    # Analyze which function is the real cause
                    typer.echo("\n🤔 Analyzing error root cause...")
                    target_function_tuples = analyze_error_root_cause(
                        run_result.stderr,
                        first_function['function_name'],
                        translation_seq
                    )
                    
                    # Extract function names for display
                    target_functions = [t[0] for t in target_function_tuples]
                    
                    if len(target_functions) == 1 and target_functions[0] != first_function['function_name']:
                        typer.echo(f"  🎯 Root cause identified: {target_functions[0]} (not {first_function['function_name']})")
                    elif len(target_functions) > 1:
                        typer.echo(f"  🎯 Root cause identified: {', '.join(target_functions)} (not {first_function['function_name']})")
                    else:
                        typer.echo(f"  🎯 Root cause confirmed: {target_functions[0]}")
                    
                    # Find and retranslate each target function
                    typer.echo(f"\n🔄 Retranslating {len(target_functions)} function(s)...")
                    
                    success_count = 0
                    failed_functions = []
                    
                    for function_name, suggested_unit_name in target_function_tuples:
                        typer.echo(f"\n  🔄 Processing: {function_name}")
                        
                        # Use the suggested unit name if available, otherwise search
                        found_unit = None
                        found_unit_name = suggested_unit_name
                        
                        if suggested_unit_name:
                            # Use the unit name provided by the analysis
                            if suggested_unit_name in translation_seq:
                                found_unit = translation_seq[suggested_unit_name]
                        else:
                            # Fall back to the original search logic
                            for unit_name, unit in translation_seq.items():
                                unit_suffix = unit_name.split("#")[-1] if "#" in unit_name else unit_name
                                if (hasattr(unit, 'key') and unit.key == function_name or
                                    unit_name == function_name or
                                    unit_name.endswith(f"#{function_name}") or
                                    function_name == unit_suffix):
                                    found_unit = unit
                                    found_unit_name = unit_name
                                    break
                        
                        if found_unit and found_unit_name:
                            typer.echo(f"    🔄 Retranslating {function_name} (unit: {found_unit_name})")
                            
                            # Prepare test command for this binary
                            test_cmd = ["cargo", "run", "--bin", bin_name]
                            
                            result = retranslate_single_function(
                                found_unit_name, 
                                found_unit, 
                                translation_seq, 
                                source,
                                feedback=run_result.stderr,  # Pass the full backtrace as feedback
                                test_command=test_cmd
                            )
                            
                            if result is True:
                                typer.echo(f"    ✅ Successfully retranslated {function_name}")
                                success_count += 1
                            else:
                                typer.echo(f"    ❌ Failed to retranslate {function_name}")
                                failed_functions.append((function_name, found_unit_name, found_unit))
                        else:
                            typer.echo(f"    ❓ Could not find unit for function {function_name}")
                    
                    # Now analyze failed functions for alternative targets
                    if failed_functions:
                        typer.echo(f"\n🔍 Analyzing {len(failed_functions)} failed function(s) for alternative targets...")
                        
                        for func_name, unit_name, unit in failed_functions:
                            typer.echo(f"\n  🔍 Analyzing {func_name} for alternatives...")
                            
                            # Prepare test command
                            test_cmd = ["cargo", "run", "--bin", bin_name]
                            
                            # Get current error for this specific function
                            current_result = subprocess.run(
                                test_cmd,
                                cwd=source,
                                text=True,
                                env={**os.environ, "RUSTFLAGS": "-Awarnings", "RUST_BACKTRACE": "1"},
                                capture_output=True
                            )
                            
                            if current_result.stderr and "panicked at" in current_result.stderr and "stack backtrace:" in current_result.stderr:
                                alternative_tuples = analyze_error_root_cause(
                                    current_result.stderr, 
                                    func_name, 
                                    translation_seq
                                )
                                
                                # Extract alternative target names and filter
                                alternative_targets = [t[0] for t in alternative_tuples]
                                alternative_targets = [
                                    target for target in alternative_targets 
                                    if target != func_name and target not in target_functions
                                ]
                                
                                if alternative_targets:
                                    typer.echo(f"    🎯 Found alternative targets for {func_name}: {', '.join(alternative_targets)}")
                                    
                                    # Process alternative targets using the tuples
                                    for alt_tuple in alternative_tuples:
                                        alt_target, alt_unit_name = alt_tuple
                                        if alt_target in alternative_targets:
                                            typer.echo(f"\n    🔄 Processing alternative: {alt_target}")
                                            
                                            # Use the unit name from the tuple
                                            alt_found_unit = None
                                            if alt_unit_name and alt_unit_name in translation_seq:
                                                alt_found_unit = translation_seq[alt_unit_name]
                                            
                                            if alt_found_unit and alt_unit_name:
                                                typer.echo(f"      🔄 Retranslating {alt_target} (unit: {alt_unit_name})")
                                                
                                                alt_result = retranslate_single_function(
                                                    alt_unit_name, 
                                                    alt_found_unit, 
                                                    translation_seq, 
                                                    source,
                                                    feedback=current_result.stderr,
                                                    test_command=test_cmd
                                                )
                                                
                                                if alt_result is True:
                                                    typer.echo(f"      ✅ Successfully retranslated alternative {alt_target}")
                                                    success_count += 1
                                                else:
                                                    typer.echo(f"      ❌ Failed to retranslate alternative {alt_target}")
                                            else:
                                                typer.echo(f"      ❓ Could not find unit for alternative {alt_target}")
                                else:
                                    typer.echo(f"    ❌ No alternative targets found for {func_name}")
                            else:
                                typer.echo(f"    ❌ No valid error output for {func_name} analysis")
                    
                    if success_count > 0:
                        typer.echo(f"\n  ✅ Successfully retranslated {success_count} function(s)")
                    else:
                        typer.echo(f"\n  ❌ Failed to retranslate any functions")
                
                typer.echo("")
    dump_translation_seq(translation_seq,input)
        
@app.command()
def retranslation(
        project_path: Path = typer.Argument(..., help="Path to the Rust project directory"),
        function_name: str = typer.Argument(..., help="Name of the function to retranslate"),
        run_test: bool = typer.Option(False, "--test", help="Run tests after retranslation to verify"),
        test_bin: Optional[str] = typer.Option(None, "--test-bin", help="Specific test binary to run (if not provided, will search for test binaries)"),
        max_fix_attempts: int = typer.Option(3, "--max-attempts", help="Maximum number of fix attempts if tests fail")
):
    """
    Retranslate a specific function in a Rust project and integrate it back.
    
    This command allows you to specify a project and a function name to retranslate
    just that function, then fits it back into the original project and optionally
    runs tests to verify the fix.
    """
    
    # Validate project path
    if not project_path.exists() or not project_path.is_dir():
        typer.echo(f"Error: Project directory {project_path} does not exist.", err=True)
        raise typer.Exit(code=1)
    
    # Find translation.json file
    translation_json_path = project_path / "translation.json"
    if not translation_json_path.exists():
        typer.echo(f"Error: translation.json not found in {project_path}", err=True)
        typer.echo("Please ensure this is a project generated by the c2rust pipeline.", err=True)
        raise typer.Exit(code=1)
    
    # Load translation sequence
    try:
        typer.echo(f"📂 Loading translation sequence from {translation_json_path}")
        translation_seq = load_translation_seq(translation_json_path)
        typer.echo(f"✅ Loaded {len(translation_seq)} translation units")
    except Exception as e:
        typer.echo(f"Error loading translation sequence: {e}", err=True)
        raise typer.Exit(code=1)
    
    # Find the function unit
    found_unit = None
    found_unit_name = None
    
    typer.echo(f"🔍 Searching for function '{function_name}' in translation units...")
    
    # Search strategy: exact match, then partial match
    for unit_name, unit in translation_seq.items():
        # Direct key match
        if (hasattr(unit, 'key') and unit.key == function_name):
            found_unit = unit
            found_unit_name = unit_name
            break
        # Unit name match
        elif unit_name == function_name:
            found_unit = unit
            found_unit_name = unit_name
            break
        # Unit name ends with function name (for compound names like "file#function")
        elif unit_name.endswith(f"#{function_name}"):
            found_unit = unit
            found_unit_name = unit_name
            break
    
    # If not found by exact match, try partial match
    if not found_unit:
        partial_matches = []
        for unit_name, unit in translation_seq.items():
            unit_suffix = unit_name.split("#")[-1] if "#" in unit_name else unit_name
            if function_name in unit_suffix or unit_suffix in function_name:
                partial_matches.append((unit_name, unit))
        
        if len(partial_matches) == 1:
            found_unit_name, found_unit = partial_matches[0]
            typer.echo(f"🎯 Found partial match: {found_unit_name}")
        elif len(partial_matches) > 1:
            typer.echo(f"❓ Multiple partial matches found for '{function_name}':")
            for i, (unit_name, _) in enumerate(partial_matches):
                typer.echo(f"  {i+1}. {unit_name}")
            typer.echo("Please be more specific with the function name.")
            raise typer.Exit(code=1)
    
    if not found_unit:
        typer.echo(f"❌ Function '{function_name}' not found in translation units.")
        typer.echo("Available functions:")
        for unit_name, unit in translation_seq.items():
            if hasattr(unit, 'key'):
                typer.echo(f"  - {unit.key} (unit: {unit_name})")
            else:
                typer.echo(f"  - {unit_name}")
        raise typer.Exit(code=1)
    
    typer.echo(f"✅ Found function '{function_name}' in unit: {found_unit_name}")
    
    # Retranslate the function
    typer.echo(f"\n🔄 Starting retranslation of '{function_name}'...")
    
    # Prepare test command if needed
    test_command = None
    if run_test:
        if test_bin:
            test_command = ["cargo", "run", "--bin", test_bin]
            typer.echo(f"🧪 Will test using binary: {test_bin}")
        else:
            # Try to find test binaries from Cargo.toml
            cargo_toml_path = project_path / "Cargo.toml"
            if cargo_toml_path.exists():
                try:
                    with open(cargo_toml_path, 'r', encoding='utf-8') as f:
                        cargo_config = toml.load(f)
                    
                    test_bins = []
                    if 'bin' in cargo_config:
                        for bin_config in cargo_config['bin']:
                            if 'name' in bin_config and 'test' in bin_config['name'].lower():
                                test_bins.append(bin_config['name'])
                    
                    if test_bins:
                        # Use the first test binary found
                        test_command = ["cargo", "run", "--bin", test_bins[0]]
                        typer.echo(f"🧪 Will test using binary: {test_bins[0]}")
                    else:
                        typer.echo("⚠️  No test binaries found in Cargo.toml, will skip testing")
                        run_test = False
                except Exception as e:
                    typer.echo(f"⚠️  Error reading Cargo.toml: {e}, will skip testing")
                    run_test = False
            else:
                typer.echo("⚠️  No Cargo.toml found, will skip testing")
                run_test = False
    
    # Get initial feedback if test command is available
    initial_feedback = None
    if run_test and test_command:
        typer.echo(f"🧪 Running initial test to get feedback...")
        env = os.environ.copy()
        env["RUSTFLAGS"] = "-Awarnings"
        env["RUST_BACKTRACE"] = "1"
        
        result = subprocess.run(
            test_command,
            cwd=project_path,
            text=True,
            env=env,
            capture_output=True
        )
        
        if result.returncode != 0:
            # Combine stdout and stderr for feedback
            feedback = ""
            if result.stdout:
                feedback += f"STDOUT:\n{result.stdout}\n"
            if result.stderr:
                feedback += f"STDERR:\n{result.stderr}\n"
            initial_feedback = feedback if feedback else None
            typer.echo(f"📋 Got initial feedback from test failure")
        else:
            typer.echo(f"✅ Initial test passed, no feedback needed")
    
    # Perform retranslation
    success = retranslate_single_function(
        found_unit_name,
        found_unit,
        translation_seq,
        project_path,
        feedback=initial_feedback,  # Use initial feedback if available
        test_command=test_command
    )
    
    if success:
        typer.echo(f"✅ Successfully retranslated '{function_name}'")
        
        # Save updated translation sequence
        typer.echo(f"💾 Saving updated translation sequence...")
        dump_translation_seq(translation_seq, translation_json_path)
        typer.echo(f"✅ Translation sequence saved to {translation_json_path}")
        
        # Run additional fix attempts if tests are enabled and initially fail
        if run_test and test_command:
            typer.echo(f"\n🧪 Running additional verification with up to {max_fix_attempts} fix attempts...")
            
            env = os.environ.copy()
            env["RUSTFLAGS"] = "-Awarnings"
            env["RUST_BACKTRACE"] = "1"
            
            for attempt in range(max_fix_attempts):
                typer.echo(f"\n🔧 Fix attempt {attempt + 1}/{max_fix_attempts}")
                
                result = subprocess.run(
                    test_command,
                    cwd=project_path,
                    text=True,
                    env=env,
                    capture_output=True
                )
                
                if result.returncode == 0:
                    typer.echo(f"✅ Test passed on attempt {attempt + 1}!")
                    if result.stdout:
                        typer.echo("📋 Test output:")
                        typer.echo(result.stdout)
                    break
                else:
                    typer.echo(f"❌ Test failed on attempt {attempt + 1}")
                    if result.stderr:
                        typer.echo("📋 Error output:")
                        typer.echo(result.stderr)
                    
                    # Try to fix based on the error
                    if attempt < max_fix_attempts - 1:  # Don't retry on the last attempt
                        typer.echo(f"🔄 Attempting to fix based on error output...")
                        
                        # Combine stdout and stderr for better feedback
                        feedback = ""
                        if result.stdout:
                            feedback += f"STDOUT:\n{result.stdout}\n"
                        if result.stderr:
                            feedback += f"STDERR:\n{result.stderr}\n"
                        
                        fix_success = retranslate_single_function(
                            found_unit_name,
                            found_unit,
                            translation_seq,
                            project_path,
                            feedback=feedback if feedback else None,
                            test_command=test_command
                        )
                        
                        if fix_success:
                            typer.echo(f"🔧 Applied fix, saving translation sequence...")
                            dump_translation_seq(translation_seq, translation_json_path)
                        else:
                            typer.echo(f"❌ Fix attempt failed")
            else:
                typer.echo(f"❌ All {max_fix_attempts} fix attempts failed")
        
        typer.echo(f"\n🎉 Retranslation process completed for '{function_name}'")
        
    else:
        typer.echo(f"❌ Failed to retranslate '{function_name}'")
        typer.echo("The original translation sequence remains unchanged.")
        raise typer.Exit(code=1)

import pathlib
@app.command()
def validate(
    folder: str = typer.Argument(..., help="Path to the Rust project folder"),
    output_folder: str = typer.Argument(..., help="Folder to place the output JSON file")
):
    """
    Run 'cargo check' in the specified folder and parse its JSON output.

    The command aggregates the number of warnings and errors for each unique target,
    identified by 'target_name' and 'target_kind'. The summary output is written in JSON 
    format to the specified output folder. If the folder does not exist, it will be created.
    """
    folder_path = pathlib.Path(folder)
    if not folder_path.is_dir():
        typer.echo(f"Error: {folder} is not a valid directory.", err=True)
        raise typer.Exit(code=1)

    # Run cargo check using JSON output.
    result = subprocess.run(
        ["cargo", "check", "--message-format=json"],
        cwd=folder,
        capture_output=True,
        text=True
    )

    # If cargo check fails (nonzero exit code), display stderr and exit.
    if result.returncode != 0:
        typer.echo("cargo check failed.", err=True)
        typer.echo(result.stderr, err=True)
        raise typer.Exit(code=result.returncode)

    # Dictionary to hold summary counts:
    summary = {}

    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue

        # Only consider compiler messages.
        if message.get("reason") != "compiler-message":
            continue

        compiler_msg = message.get("message", {})
        level = compiler_msg.get("level")
        if level not in ("warning", "error"):
            continue

        # Get target info from the message.
        target = message.get("target", {})
        target_name = target.get("name", "unknown")
        target_kind = target.get("kind", [])
        target_kind_str = ",".join(sorted(target_kind)) if target_kind else "unknown"

        # Use a string for the key instead of a tuple
        key = f"{target_name} ({target_kind_str})"
        if key not in summary:
            summary[key] = {"warning": 0, "error": 0}

        summary[key][level] += 1

    # Ensure the output folder exists; if not, create it.
    output_folder_path = pathlib.Path(output_folder)
    if not output_folder_path.exists():
        try:
            output_folder_path.mkdir(parents=True, exist_ok=True)
            typer.echo(f"Created output folder: {output_folder_path}")
        except Exception as e:
            typer.echo(f"Error creating output folder: {e}", err=True)
            raise typer.Exit(code=1)

    # Write the summary JSON file to the specified folder.
    output_file = "errors_warnings.json"
    output_path = output_folder_path / output_file
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=4)

    typer.echo(f"Summary counts written to '{output_path}'.")

    # Additional functionality: check Cargo.toml for binaries containing 'test' in their name
    toml_file = folder_path / "Cargo.toml"
    if toml_file.exists():
        with toml_file.open("r") as f:
            toml_content = toml.load(f)
        
        # Extract the binaries section from the Cargo.toml
        binaries = toml_content.get("bin", [])
        test_bins = [bin_item["name"] for bin_item in binaries if "test" in bin_item["name"]]

        if test_bins:
            results = {}
            for bin_name in test_bins:
                print(f"Running binary: {bin_name}")
                # Run `cargo run` for each binary
                result = subprocess.run(
                    ["cargo", "run", "--bin", bin_name],
                    cwd=folder,
                    capture_output=True,
                    text=True
                )
                
                # Check the result of the binary run
                if result.returncode == 0:
                    # Capture the stdout (excluding warnings and errors)
                    output = result.stdout.strip()
                    results[bin_name] = {
                        "output": output
                    }
                else:
                    output = result.stdout.strip()
                    # Handle error (if necessary)
                    results[bin_name] = {
                        "error": result.stderr.strip(),
                        "output": output
                    }
            
            # Write the results to another JSON file
            output_run_file = "test_binaries_output.json"
            output_run_path = output_folder_path / output_run_file
            with output_run_path.open("w", encoding="utf-8") as f:
                json.dump(results, f, ensure_ascii=False, indent=4)

            typer.echo(f"Test binaries results written to '{output_run_path}'.")

def get_code(unit_name, units):
    code = ""
    for item in units[unit_name].dependent:
        if item == unit_name:
            continue
        code += get_code(item, units) + "\n"
    code += units[unit_name].translated_code
    print (code)
    return code


def extract_dependencies(unit_name, units):
    return "lazy_static"


def create_project(repo):
    result = subprocess.run(
        ["cargo", "init", "--offline", "--quiet", "--lib", repo],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )
    return result


def compile_unit(unit_name, units):
    create_project("tmp")
    os.environ["RUSTFLAGS"] = "-A non_camel_case_types -A dead_code"
    with open("tmp/src/lib.rs", "w") as file:
        file.write(get_code(unit_name, units))

    os.chdir("tmp")
    deps = extract_dependencies(unit_name, units)
    result = subprocess.run(
        ['cargo', 'add', 'rand'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )
    result = subprocess.run(
        ['cargo', 'add', deps],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    result = subprocess.run(
        ['cargo', 'check'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    if result.stderr:
        os.chdir("..")
        shutil.rmtree("tmp")
        return result.stderr, None

    result = subprocess.run(
        ['cargo', 'clippy'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    if result.stderr:
        os.chdir("..")
        shutil.rmtree("tmp")
        return None, std.result.stderr

    os.chdir("..")
    shutil.rmtree("tmp")
    return None, None


def to_snake_case(name: str) -> str:
    """
    Convert a given string to snake_case.

    Examples:
        "camelCase" -> "camel_case"
        "PascalCase" -> "pascal_case"
        "kebab-case" -> "kebab_case"
        "some text" -> "some_text"
        "SomeText" -> "some_text"
    """
    name = name.replace("-", "_").replace(" ", "_")
    name = re.sub(r'(?<!^)([A-Z])', r'_\1', name)
    return name.lower()


@app.command()
def run(
        source: Path = typer.Argument(..., help="compile_commands.json"),
        output: Path = typer.Argument(..., help="Output directory."),
        test_path: Optional[list[Path]] = typer.Option(
            [], "-t", "--test", help="Path to include test files."),
        example_path: Optional[list[Path]] = typer.Option(
            [], "-e", "--example", help="Path to include example files."),
):
    """Run transpilation pipeline"""
    # info, test_info, example_info = unify(source, test_path, example_path)
    # root, translation_seq = decompose_stage(info, test_info, example_info)
    # generate_code(source, output, test_path, example_path)

    # translate_stage(translation_seq)

    translation_seq = load_translations("artifacts/genann/genann.translate")
    for unit_name, unit in translation_seq.items():
        while True:
            print (f"Compiling unit {unit_name}")
            compile_error, clippy_error = compile_unit(
                unit_name, translation_seq)
            if compile_error == None and clippy_error == None:
                print(f"Unit {unit_name} is correct")
            if "error" in compile_error:
                print(f"Unit {unit_name} has compile error")
                print(compile_error)
                fix_translation(unit_name, translation_seq, compile_error)
                continue
            elif clippy_error != None:
                fix_clippy(unit_name, translation_seq, compile_error)
                continue
            break

    # Place segments
    for unit_name, unit in translation_seq.items():
        # extract dependencies add to crate
        cwd = os.getcwd()
        os.chdir(output)
        deps = extract_dependencies(unit_name, translation_seq)
        result = subprocess.run(
            ['cargo', 'add', deps],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        os.chdir(cwd)

        if unit.section == "src":
            with open(output/unit.section/to_snake_case(unit.file), "w") as f:
                print("use crate::*;", file=f)
                print(unit.translated_code, file=f)
            with open(output/unit.section/"lib.rs", "a") as lib:
                print(
                    f"pub mod {Path(to_snake_case(unit.file)).stem};", file=lib)
                print(
                    f"pub use {Path(to_snake_case(unit.file)).stem}::*;\n", file=lib)
        elif unit.section == "tests":
            filename = to_snake_case(unit.file) + ".rs"
            with open(output/unit.section/filename, "w") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)
        elif unit.section == "examples":
            filename = to_snake_case(unit.file) + ".rs"
            with open(output/unit.section/unit.file/filename, "w") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)

    os.chdir(output)
    # TODO: check build errors
    result = subprocess.run(
        ['cargo', 'build'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    # TODO: Run the tests and fix bugs
    result = subprocess.run(
        ['cargo', 'test'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    # TODO: Run all examples and fix bugs
    result = subprocess.run(
        ['cargo', 'run', "--example", "example1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    # TODO: run fuzzing


if __name__ == "__main__":
    app(prog_name="docker run c2rustify")
