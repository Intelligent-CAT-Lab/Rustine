from pycparser import c_parser, c_ast, c_generator, parse_file
import json
import os
from pycparser.c_ast import StructRef, ID
from weakref import WeakKeyDictionary
from collections import defaultdict, deque


class TernaryExtractor(c_ast.NodeVisitor):
    def __init__(self, json_file_path):
        self.declarations = []
        self.counter = 0
        self.json_file_path = json_file_path
        self.parent_map = WeakKeyDictionary()
        self.replacements = {}

    def visit(self, node):
        """tranverse AST"""
        for child_name, child in node.children():
            self.parent_map[child] = node
            self.visit(child)
        super().visit(node)

    def visit_If(self, node):
        node.cond = self._replace_ternary(node.cond)
        self.generic_visit(node)

    def visit_For(self, node):
        node.cond = self._replace_ternary(node.cond)
        self.generic_visit(node)

    def visit_While(self, node):
        node.cond = self._replace_ternary(node.cond)
        self.generic_visit(node)

    def visit_DoWhile(self, node):
        node.cond = self._replace_ternary(node.cond)
        self.generic_visit(node)

    def visit_Assignment(self, node):
        node.rvalue = self._replace_ternary(node.rvalue)
        self.generic_visit(node)

    def visit_Decl(self, node):
        if node.init:
            node.init = self._replace_ternary(node.init)
        self.generic_visit(node)

    def visit_ArrayRef(self, node):
        node.subscript = self._replace_ternary(node.subscript)
        self.generic_visit(node)

    def visit_StructRef(self, node):
        node.name = self._replace_ternary(node.name)
        self.generic_visit(node)

    def visit_Return(self, node):
        node.expr = self._replace_ternary(node.expr)
        self.generic_visit(node)

    def _replace_ternary(self, expr):
        """Recursively replace ternary operators"""
        if isinstance(expr, c_ast.TernaryOp):
            if expr not in self.replacements:
                new_var_name = self._create_new_variable(expr)

                self.replacements[expr] = new_var_name
                return c_ast.ID(new_var_name)
            else:
                return c_ast.ID(self.replacements[expr])

        elif isinstance(expr, c_ast.Decl):
            if expr.init:
                expr.init = self._replace_ternary(expr.init)

        elif isinstance(expr, c_ast.BinaryOp):
            expr.left = self._replace_ternary(expr.left)
            expr.right = self._replace_ternary(expr.right)

        elif isinstance(expr, c_ast.UnaryOp):
            expr.expr = self._replace_ternary(expr.expr)

        elif isinstance(expr, c_ast.ID):
            return expr

        elif isinstance(expr, c_ast.ArrayRef):
            expr.name = self._replace_ternary(expr.name)
            expr.subscript = self._replace_ternary(expr.subscript)

        elif isinstance(expr, c_ast.StructRef):
            expr.name = self._replace_ternary(expr.name)

        elif isinstance(expr, c_ast.FuncCall):
            if expr.args and isinstance(expr.args, c_ast.ExprList):
                expr.args.exprs = [self._replace_ternary(
                    arg) for arg in expr.args.exprs]

        elif isinstance(expr, c_ast.Cast):
            expr.expr = self._replace_ternary(expr.expr)

        return expr

    def _create_new_variable(self, ternary_node):
        """create Decl node for the ternary operation"""
        var_name = f"temp_var_{self.counter}"
        self.counter += 1

        inferred_type = _infer_type(ternary_node, self.json_file_path)

        decl = c_ast.Decl(
            name=var_name,
            quals=[],
            align=None,
            storage=[],
            funcspec=[],
            type=c_ast.TypeDecl(
                declname=var_name,
                quals=['const'],
                align=None,
                type=c_ast.IdentifierType(names=[inferred_type])
            ),
            init=ternary_node,
            bitsize=None
        )

        self.declarations.append(decl)
        return var_name

    def _get_parent_block(self, node):
        """Find nearest compound"""
        parent = self.parent_map.get(node, None)
        while parent:
            if isinstance(parent, c_ast.Compound):
                return parent.block_items
            parent = self.parent_map.get(parent, None)
        return None


def _infer_type(operator, json_file_path):
    try:
        with open(json_file_path, 'r', encoding='utf-8') as f:
            json_data = json.load(f)
    except FileNotFoundError:
        raise FileNotFoundError(f"JSON file '{json_file_path}' not found.")
    except json.JSONDecodeError:
        raise ValueError(
            f"JSON file '{json_file_path}' is not a valid JSON format.")

    if not isinstance(json_data, dict) or "special_type" not in json_data:
        raise ValueError(
            "The JSON file does not conform to the expected pycparser format.")

    # Extract the name based on the type of operator.cond
    if isinstance(operator.cond, StructRef):
        left_name = operator.cond.name.name
    elif isinstance(operator.cond, ID):
        left_name = operator.cond.name
    elif hasattr(operator.cond, 'left') and isinstance(operator.cond.left, ID):
        left_name = operator.cond.left.name
    else:
        raise ValueError(f"Unhandled node type for operator.cond: {type(operator.cond)}")

    # Helper function to search for the type in the JSON structure
    def find_type(name, data):
        # Check global variables in "inner"
        if "inner" in data and "global_variable" in data["inner"]:
            for var in data["inner"]["global_variable"]:
                if var["name"] == name:
                    return var["type"]

        # Check special types recursively
        if "special_type" in data:
            for special in data["special_type"]:
                result = find_type(name, special)
                if result:
                    return result

        return None

    inferred_type = find_type(left_name, json_data)

    return inferred_type if inferred_type else "int"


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
        use_cpp=True,
        cpp_path="gcc",
        cpp_args=["-E", f"-I{fake_libc_include}"]
    )

    processed_functions = []
    other_declarations = []

    # Split the AST into functions and other global declarations
    for ext in ast.ext:
        if isinstance(ext, c_ast.FuncDef):
            processed_func = process_single_function(ext, json_file_path)
            processed_functions.append(processed_func)
        elif _is_typedef(ext) and not _is_system_typedef(ext, fake_libc_include):
            other_declarations.append(ext)
        elif not _is_typedef(ext):
            other_declarations.append(ext)

    ast.ext = other_declarations + processed_functions

    # Generate the transformed code
    generator = c_generator.CGenerator()
    transformed_code = generator.visit(ast)

    transformed_code = includes + transformed_code

    dir_name, base_name = os.path.split(file_path)
    output_file_name = f"processed_extract_ter_{base_name}"
    output_file_path = os.path.join(dir_name, output_file_name)

    with open(output_file_path, 'w') as f:
        f.write(transformed_code)

    return output_file_path


def process_single_function(func_node, json_file_path):
    extractor = TernaryExtractor(json_file_path)
    extractor.visit(func_node)

    existing_declarations = []
    independent_vars = []
    other_statements = []

    if func_node.body.block_items:
        for stmt in func_node.body.block_items:
            if isinstance(stmt, c_ast.Decl):
                if stmt.init:
                    existing_declarations.append(stmt)
                else:
                    independent_vars.append(stmt)
            else:
                other_statements.append(stmt)

    all_declarations = extractor.declarations + existing_declarations
    sorted_declarations = _topological_sort(all_declarations)

    func_node.body.block_items = independent_vars + \
        sorted_declarations + other_statements

    return func_node


def _topological_sort(declarations):
    """topological sort of Decl nodes"""
    dependency_graph = defaultdict(set)
    in_degree = defaultdict(int)
    var_map = {}
    for decl in declarations:
        var_name = decl.name
        var_map[var_name] = decl

        dependencies = _find_dependencies(decl.init)
        for dep in dependencies:
            if dep in var_map:
                dependency_graph[dep].add(var_name)
                in_degree[var_name] += 1

    # Kahn's Algorithm
    queue = deque([var for var in var_map if in_degree[var] == 0])
    sorted_decls = []

    while queue:
        var = queue.popleft()
        sorted_decls.append(var_map[var])

        for neighbor in dependency_graph[var]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    return sorted_decls


def _find_dependencies(node):
    dependencies = set()

    if isinstance(node, c_ast.ID):
        dependencies.add(node.name)

    elif isinstance(node, c_ast.BinaryOp):
        dependencies |= _find_dependencies(node.left)
        dependencies |= _find_dependencies(node.right)

    elif isinstance(node, c_ast.UnaryOp):
        dependencies |= _find_dependencies(node.expr)

    elif isinstance(node, c_ast.FuncCall):
        if node.args:
            for arg in node.args.exprs:
                dependencies |= _find_dependencies(arg)

    elif isinstance(node, c_ast.StructRef):
        dependencies |= _find_dependencies(node.name)
        dependencies.add(node.field.name)

    return dependencies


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
if __name__ == "__main__":

    input_file = r"artifacts/genann/refactor/genann.c"
    input_json = r"artifacts/genann/analyze/info.json"
    fake_libc_include = r"pipeline/preprocess/fake_libc_include"  # replace to actual path
    output_code = process_code_from_file(
        input_file, input_json, fake_libc_include)
