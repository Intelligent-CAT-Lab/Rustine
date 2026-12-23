from pycparser import c_ast, parse_file, c_generator, c_parser
import re


def remove_fake_typedefs(code: str):
    pattern = r"typedef int START_DELIMETER;.*?typedef int END_DELIMETER;"
    return re.sub(pattern, "", code, flags=re.DOTALL)


def generate(ast):
    generator = c_generator.CGenerator()
    return generator.visit(ast)


def get_ast(code: str):
    parser = c_parser.CParser()
    ast = parser.parse(code)
    return ast
