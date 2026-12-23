from pycparser import c_ast, parse_file, c_generator, c_parser
import os


def process_switch_case(ast):
    transformer = SwitchToIfElseTransformer()
    transformer.visit(ast)
    return ast


class SwitchToIfElseTransformer(c_ast.NodeVisitor):
    def __init__(self):
        self.parents = []

    def visit(self, node):
        """Visit a node with the given parent."""
        self.parents.append(node)
        super().visit(node)
        self.parents.pop()

    def get_parent_node(self):
        if len(self.parents) > 1:
            return self.parents[-2]  # The second last is the direct parent
        return None

    def get_index_of_child(self, parent, child):
        if parent and hasattr(parent, 'block_items'):
            return parent.block_items.index(child) if child in parent.block_items else None
        return None

    def visit_Switch(self, node):
        if_elses = []
        default_case = None

        for case in reversed(node.stmt.block_items or []):
            if isinstance(case, c_ast.Case):
                condition = c_ast.BinaryOp('==', node.cond, case.expr)
                body = case.stmts[:]
                has_break = any(isinstance(stmt, c_ast.Break) for stmt in body)
                if not has_break:
                    if if_elses:
                        body.extend(if_elses[-1].iftrue)

                if body and isinstance(body[-1], c_ast.Break):
                    body = body[:-1]

                if_node = c_ast.If(
                    cond=condition, iftrue=c_ast.Compound(body), iffalse=None)
                if_elses.append(if_node)
            elif isinstance(case, c_ast.Default):
                default_case = case.stmts[:]

        if_elses.reverse()

        if default_case is not None:
            if if_elses:
                last_if = if_elses[-1]
                last_if.iffalse = c_ast.Compound(default_case)
            else:
                if_elses.append(c_ast.If(cond=c_ast.UnaryOp('!', c_ast.Constant('int', '1')),
                                         iftrue=c_ast.Compound(default_case),
                                         iffalse=None))

        parent = self.get_parent_node()
        index = self.get_index_of_child(parent, node)
        if parent and index is not None:
            new_stmts = parent.block_items[:]
            new_stmts[index:index+1] = if_elses
            parent.block_items = new_stmts


def process_code_from_file(file_path, json_file_path, fake_libc_include):
    """
    Process a C file by splitting it into individual functions, processing each function separately,
    and then recombining the results.
    """
    # Extract #include statements from the original file
    includes = _extract_includes(file_path)

    # Parse the file with preprocessing enabled
    ast = parse_file(
        filename=file_path,
        use_cpp=True,  # Enable preprocessing
        cpp_path="gcc",  # Path to GCC (default is 'gcc' if installed globally)
        cpp_args=["-E", f"-I{fake_libc_include}"]  # Preprocessor arguments
    )

    processed_functions = []  # To store processed function nodes
    # To store non-function declarations (e.g., global vars, typedefs)
    other_declarations = []

    # Split the AST into functions and other global declarations
    for ext in ast.ext:
        if isinstance(ext, c_ast.FuncDef):  # If it's a function definition
            # Process the function separately
            processed_func = process_single_function(ext)
            processed_functions.append(processed_func)
        elif _is_typedef(ext) and not _is_system_typedef(ext, fake_libc_include):
            # Preserve system typedefs
            other_declarations.append(ext)
        elif not _is_typedef(ext):
            # Keep other global declarations as is (excluding non-system typedefs)
            other_declarations.append(ext)

    # Combine processed functions and other declarations back into the AST
    ast.ext = other_declarations + processed_functions

    # Generate the transformed code
    generator = c_generator.CGenerator()
    transformed_code = generator.visit(ast)

    # Add #include statements back to the generated code
    transformed_code = includes + transformed_code

    # Save the transformed code to a new file
    dir_name, base_name = os.path.split(file_path)
    output_file_name = f"processed_switch_{base_name}"
    output_file_path = os.path.join(dir_name, output_file_name)

    with open(output_file_path, 'w') as f:
        f.write(transformed_code)

    return output_file_path


def process_single_function(func_node):
    extractor = SwitchToIfElseTransformer()
    extractor.visit(func_node)

    # Separate existing variable declarations and other statements
    existing_declarations = []
    other_statements = []

    if func_node.body.block_items:
        for stmt in func_node.body.block_items:
            if isinstance(stmt, c_ast.Decl):  # Check if it's a variable declaration
                existing_declarations.append(stmt)
            else:
                other_statements.append(stmt)

    # Combine existing declarations, new declarations, and other statements
    func_node.body.block_items = (
        existing_declarations + other_statements
    )

    return func_node


def _is_typedef(node):
    """
    Check if a node is a typedef declaration.
    """
    return isinstance(node, c_ast.Typedef) or (
        isinstance(node, c_ast.Decl) and isinstance(node.type, c_ast.TypeDecl)
    )


def _is_system_typedef(node, fake_libc_include):
    """
    Check if a typedef node comes from the fake_libc_include directory (system headers).
    """
    if not _is_typedef(node):
        return False  # Not a typedef

    if not hasattr(node, 'coord') or not node.coord:  # No coordinate info
        return False

    file_path = node.coord.file
    # Check if the file path contains the include directory
    return fake_libc_include in file_path


def _extract_includes(file_path):
    """
    Extract #include statements from the original file.
    """
    includes = []
    with open(file_path, 'r') as f:
        for line in f:
            if line.strip().startswith('#include'):
                includes.append(line)
    return ''.join(includes)


# Example usage:
# arse C code into AST using pycparser

def process_switch_case(ast):
    processed_functions = []  # To store processed function nodes
    # To store non-function declarations (e.g., global vars, typedefs)
    other_declarations = []

    # Split the AST into functions and other global declarations
    for ext in ast.ext:
        if isinstance(ext, c_ast.FuncDef):
            processed_func = process_single_function(ext)
            processed_functions.append(processed_func)
        else:
            other_declarations.append(ext)

    ast.ext = other_declarations + processed_functions


if __name__ == "__main__":

    input_file = r"artifacts/libcsv/refactor/libcsv.c"
    input_json = r"artifacts/genann/analyze/info.json"
    fake_libc_include = r"pipeline/preprocess/fake_libc_include"  # replace to actual path
    # output_code = process_code_from_file(input_file, input_json, fake_libc_include)

    ast = parse_file(
        filename=input_file,
        use_cpp=True,  # Enable preprocessing
        cpp_path="gcc",  # Path to GCC (default is 'gcc' if installed globally)
        cpp_args=["-E", f"-I{fake_libc_include}"]  # Preprocessor arguments
    )

    process_switch_case(ast)

    generator = c_generator.CGenerator()
    transformed_code = generator.visit(ast)

    # Add #include statements back to the generated code

    # Save the transformed code to a new file
    dir_name, base_name = os.path.split(input_file)
    output_file_name = f"processed12_switch_{base_name}"
    output_file_path = os.path.join(dir_name, output_file_name)

    with open(output_file_path, 'w') as f:
        f.write(transformed_code)
