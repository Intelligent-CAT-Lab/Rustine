from pycparser import c_ast, parse_file, c_generator, c_parser
from .refactor_extract_ternary import process_single_function
from .refactor_ternary_to_if_else import TernaryToIfElseTransformer


def process_ternary_operator(ast, info):
    processed_functions = []  # To store processed function nodes
    other_declarations = []
    for ext in ast.ext:
        if isinstance(ext, c_ast.FuncDef):  # If it's a function definition
            # Process the function separately
            processed_func = process_single_function(ext, info)
            processed_functions.append(processed_func)
        else:
            other_declarations.append(ext)

    ast.ext = other_declarations + processed_functions

    transformer = TernaryToIfElseTransformer()
    ast = transformer.transform(ast)

    return ast
