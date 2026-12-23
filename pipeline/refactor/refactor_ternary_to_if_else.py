from pycparser import c_parser, c_ast, c_generator, parse_file
import os


# NOTE:
# - This transformer assumes that the input code uses ternary operators only in
#     the form of assignments like `type type_name = (condition) ? true_expr : false_expr;`.
# - In order to meet this requirement, use algorithm in 'refactor_extract_ternary.py' for refactoring
#     the ternary operators into single assignments.

def is_valid_ternary_assignment(node):
    if not isinstance(node, c_ast.Decl) or not node.init:
        return False
    # Ensure the initialization is a ternary operator (TernaryOp)
    if not isinstance(node.init, c_ast.TernaryOp):
        return False
    if not (node.init.cond and node.init.iftrue and node.init.iffalse):
        return False
    return True


def is_valid_ternary_assignment_expr(node):
    return isinstance(node, c_ast.Assignment) and isinstance(node.rvalue, c_ast.TernaryOp)


class TernaryToIfElseTransformer(c_ast.NodeVisitor):
    def visit_Decl(self, node):
        """
        Visit a declaration node. If it contains a ternary operator in its initialization,
        transform it into an if-else statement.
        """
        if is_valid_ternary_assignment(node):
            if 'const' in node.type.quals:
                node.type.quals.remove('const')

            var_name = node.name
            var_type = node.type
            condition = node.init.cond
            true_expr = node.init.iftrue
            false_expr = node.init.iffalse

            # Create a new declaration node without the ternary operator
            new_decl = c_ast.Decl(
                name=var_name,
                quals=[],  # No special qualifiers
                align=None,
                storage=[],  # No specific storage class
                funcspec=[],  # No function specification
                type=var_type,  # Retain the original type
                init=None,  # We will create an 'if-else' for this
                bitsize=None,
            )

            # Construct the 'if-else' statement to replace the ternary operator
            if_stmt = c_ast.If(
                cond=condition,  # The condition of the ternary
                iftrue=c_ast.Compound(block_items=[  # If the condition is true, assign the true_expr
                    c_ast.Assignment(
                        op="=",
                        lvalue=c_ast.ID(name=var_name),
                        rvalue=true_expr,
                    )
                ]),
                iffalse=c_ast.Compound(block_items=[  # If the condition is false, assign the false_expr
                    c_ast.Assignment(
                        op="=",
                        lvalue=c_ast.ID(name=var_name),
                        rvalue=false_expr,
                    )
                ]),
            )

            # Return the new declaration (without init) and the if-else statement
            return [new_decl, if_stmt]

        # If it's not a ternary assignment, return the node as-is
        return node

    def visit_Assignment(self, node):
        if is_valid_ternary_assignment_expr(node):
            var_name = node.lvalue.name
            condition = node.rvalue.cond
            true_expr = node.rvalue.iftrue
            false_expr = node.rvalue.iffalse

            if_stmt = c_ast.If(
                cond=condition,
                iftrue=c_ast.Compound(block_items=[
                    c_ast.Assignment(op="=", lvalue=c_ast.ID(
                        name=var_name), rvalue=true_expr)
                ]),
                iffalse=c_ast.Compound(block_items=[
                    c_ast.Assignment(op="=", lvalue=c_ast.ID(
                        name=var_name), rvalue=false_expr)
                ]),
            )

            return if_stmt
        else:
            self.visit_Compound(node.rvalue)

        return node

    def visit_Compound(self, node):
        if node.block_items is not None:
            new_block_items = []

            for stmt in node.block_items:
                transformed = self.visit(stmt)

                if isinstance(stmt, c_ast.Decl) and is_valid_ternary_assignment(stmt):
                    transformed_nodes = self.visit_Decl(stmt)
                    if isinstance(transformed_nodes, list):
                        new_block_items.extend(transformed_nodes)
                    else:
                        new_block_items.append(transformed_nodes)

                elif isinstance(stmt, c_ast.Assignment) and is_valid_ternary_assignment_expr(stmt):
                    transformed_nodes = self.visit_Assignment(stmt)
                    new_block_items.append(transformed_nodes)

                else:
                    new_block_items.append(transformed)

            node.block_items = new_block_items

        return node

    def visit_For(self, node):
        if node.init:
            self.visit(node.init)
        if node.cond:
            self.visit(node.cond)
        if node.next:
            self.visit(node.next)

        if node.stmt:
            node.stmt = self.visit(node.stmt)

        return node

    def visit_If(self, node):
        # Visit the condition, true branch, and false branch of the if statement
        self.visit(node.cond)
        self.visit(node.iftrue)
        self.visit(node.iffalse)

        return node

    def visit_While(self, node):
        """
        Handle a 'while' loop. Visit the body of the loop recursively to find ternary operators.
        """
        # Visit the condition and body (block items)
        self.visit(node.cond)
        self.visit_Compound(node.body)  # Visit block items inside the body

        return node

    def visit_Switch(self, node):
        """
        Handle a 'switch' statement. Visit the body (cases) recursively to find ternary operators.
        """
        for case in node.body:
            # Visit the statements in each case
            if isinstance(case, c_ast.Case):
                self.visit_Compound(case.stmts)
            else:
                self.visit(case)

        return node

    def visit(self, node):
        """
        Recursively visit all nodes in the AST.
        This ensures that nested blocks and statements are processed.
        """
        if isinstance(node, list):
            for item in node:
                self.visit(item)
        elif isinstance(node, c_ast.Node):
            # Apply the transformation if it's a declaration
            new_node = self.visit_Decl(node)
            if isinstance(new_node, list):
                # If it's a list of new nodes (e.g., new declaration and if-else)
                for item in new_node:
                    self.visit(item)
            else:
                # Visit child nodes recursively
                for child_name, child_node in node.children():
                    self.visit(child_node)

        # Visit compound blocks (e.g., loops, conditionals)
        if isinstance(node, c_ast.Compound):
            self.visit_Compound(node)

        # Visit 'while' and 'switch' nodes
        if isinstance(node, c_ast.While):
            self.visit_While(node)
        elif isinstance(node, c_ast.Switch):
            self.visit_Switch(node)
        elif isinstance(node, c_ast.For):
            self.visit_For(node)

        return node

    def transform(self, ast):
        """
        Transform the entire AST by visiting each node recursively.
        This will ensure that nested blocks, loops, conditionals, and switches are processed.
        """
        self.visit(ast)
        return ast


def process_code_from_file(file_path, fake_libc_include):
    includes = _extract_includes(file_path)

    ast = parse_file(
        filename=file_path,
        use_cpp=True,
        cpp_path="gcc",
        cpp_args=["-E", f"-I{fake_libc_include}"]
    )

    transformer = TernaryToIfElseTransformer()
    new_ast = transformer.transform(ast)

    generator = c_generator.CGenerator()
    transformed_code = generator.visit(new_ast)
    transformed_code = includes + transformed_code

    dir_name, base_name = os.path.split(file_path)
    output_file_name = f"processed_extract_ter_{base_name}"
    output_file_path = os.path.join(dir_name, output_file_name)

    with open(output_file_path, 'w') as f:
        f.write(transformed_code)

    return output_file_path


def _extract_includes(file_path):
    includes = []
    with open(file_path, 'r') as f:
        for line in f:
            if line.strip().startswith('#include'):
                includes.append(line)
    return ''.join(includes)


if __name__ == "__main__":
    input_file = r"artifacts/genann/refactor/processed_extract_ter_genann.c"
    fake_libc_include = r"pipeline/preprocess/fake_libc_include"
    output_code = process_code_from_file(input_file, fake_libc_include)
