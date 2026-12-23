from .refactor_unary_operator import process_unary_operator
from .refactor_ternary_operator import process_ternary_operator
from .refactor_switch_case import process_switch_case
from .refactor_pointer_arithmetic import process_pointer_arithmetic
from .refactor_breakdown import process_breakdown
from .generator import generate, remove_fake_typedefs, get_ast
from pathlib import Path
from analyze import analyze_dict

def refactor_code(source: str, includes, refactored_code: Path, file_name: str):
    ast, output, _ = refactor_stage(source, includes)
    with open(refactored_code/f"{file_name}.c", "w") as file:
        file.write(output)


def refactor_stage(source: str, includes, enable=True, enable_pointer_arith=True, enable_break_down=True):
    ast = get_ast(source)
    affected = []

    if enable:
        ast = process_unary_operator(ast)
        if enable_pointer_arith:
            ast,aff = process_pointer_arithmetic(ast)
            affected = aff
        if enable_break_down:
            ast = process_breakdown(ast)

    # ast = process_switch_case(ast)
    # info = analyze_dict(ast)
    # ast = process_ternary_operator(ast, info)
    result = remove_fake_typedefs(generate(ast))
    return ast, ''.join(includes) + result, affected
