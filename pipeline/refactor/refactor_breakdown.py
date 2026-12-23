from pycparser import c_ast, parse_file, c_generator, c_parser
from .generator import generate
import copy


class ComplexityNode():
    def __init__(self, node, c):
        self.node = node
        self.complexity = c
        self.next = []

    def add_child(self, cn):
        self.next.append(cn)

    def acc(self):
        for child in self.next:
            self.complexity += child.acc()
        return self.complexity

    def print_tree(self, depth=1):
        print(depth * "-", self.complexity)
        for child in self.next:
            child.print_tree(depth + 1)


class Complexity(c_ast.NodeVisitor):
    def __init__(self):
        self.complexity = 0
        self.root = None
        self.current = None

    def visit(self, node):
        super().visit(node)
        return self.root, self.complexity

    def visit_Switch(self, node):
        if node.stmt and type(node.stmt) == c_ast.Compound:
            for case in node.stmt.block_items:
                if (type(case) == c_ast.Case or type(case) == c_ast.Default) and case.stmts:
                    if not (len(case.stmts) == 1 and type(case.stmts[0]) == c_ast.Compound):
                        new_case = c_ast.Compound(case.stmts)
                        case.stmts = [new_case]
                    self.visit(case.stmts)

    def visit_Compound(self, node):
        if not node.block_items:
            return

        self.complexity += len(node.block_items)

        c = ComplexityNode(node, len(node.block_items))
        if self.root == None:
            self.root = c
            self.current = self.root
            self.visit(node.block_items)
        else:
            self.current.add_child(c)
            save = self.current

            self.current = c
            self.visit(node.block_items)
            self.current = save


def get_complexity(comp):
    assert (type(comp) == c_ast.Compound)
    ex = Complexity()
    return ex.visit(comp)


def need_break(func_body):
    assert (type(func_body) == c_ast.Compound)
    root, c = get_complexity(func_body)
    if c > 500:
        return True, root
    return False, root


class ExtractDeps(c_ast.NodeVisitor):
    def __init__(self):
        self.defs = []
        self.dependencies = []

    def visit(self, node):
        if not node:
            return
        super().visit(node)

    def visit_ID(self, node):
        if node.name in self.defs:
            return
        self.dependencies.append(node.name)

    def visit_Decl(self, node):
        self.defs.append(node.name)
        self.visit(node.init)

    def visit_FuncCall(self, node):
        self.visit(node.args)

    def visit_StructRef(self, node):
        self.visit(node.name)


class ExtractDepsDecl(c_ast.NodeVisitor):
    def __init__(self, deps):
        self.deps = list(set(deps))
        self.decls = []

    def visit(self, node):
        super().visit(node)

    def visit_Decl(self, node):
        if node.name in self.deps:
            self.decls.append(node)
        if node.type:
            self.visit(node.type)
        if node.init:
            self.visit(node.init)


class GetIDs(c_ast.NodeVisitor):
    def __init__(self):
        self.ids = []
    def visit(self, node):
        super().visit(node)
    def visit_ID(self, node):
        self.ids.append(node.name)

class ModifiedValues(c_ast.NodeVisitor):
    def __init__(self):
        self.modified = []

    def visit(self, node):
        super().visit(node)

    def visit_Assignment(self, node):
        ex = GetIDs()
        ex.visit(node.lvalue)
        self.modified += ex.ids

def extract_block(n: ComplexityNode, function: c_ast.FuncDef, idx, fname, has_return):
    ex = ExtractDeps()
    ex.visit(n.node)

    ex11 = ModifiedValues()
    ex11.visit(n.node)
    mids = list(set(ex11.modified))

    exd = ExtractDepsDecl(ex.dependencies)
    exd.visit(function)

    func_begin = []
    func_end = []
    more_call_attr = []

    decls_copy = copy.deepcopy(exd.decls)
    decls_copy_modified = []
    for d in decls_copy:
        d.init = None
        if type(d.type) == c_ast.ArrayDecl or type(d.type) == c_ast.PtrDecl:
            if type(d.type) == c_ast.PtrDecl:
                d.type.quals = ['const']
            more_call_attr.append(copy.deepcopy(d))
            continue
        if not(d.name in mids):
            more_call_attr.append(copy.deepcopy(d))
            continue

        dd = copy.deepcopy(d)
        dd.init = c_ast.UnaryOp(op="*", expr=c_ast.ID(name=dd.name + "_ref"))

        func_begin.append(dd)

        func_end.append(
            c_ast.Assignment(
                op="=",
                lvalue=c_ast.UnaryOp(
                    op="*", expr=c_ast.ID(name=d.name+"_ref")),
                rvalue=c_ast.ID(name=d.name)
            )
        )

        d.name += "_ref"
        if type(d.type) == c_ast.PtrDecl:
            if type(d.type.type) == c_ast.PtrDecl:
                d.type.type.type.declname += "_ref"
            else:
                d.type.type.declname += "_ref"
        else:
            d.type.declname += "_ref"

        d.type = c_ast.PtrDecl(quals=['const'], type=d.type)
        decls_copy_modified.append(d)

    decls_copy_modified += more_call_attr
    f_type = c_ast.TypeDecl(
        declname="helper_" + fname + "_" + str(idx),
        quals=[],
        align=None,
        type=c_ast.IdentifierType(names=['void']),
    )
    if has_return:
        f_type = copy.deepcopy(function.decl.type.type)
        inner_iter = f_type
        while type(inner_iter) != c_ast.TypeDecl:
            inner_iter = inner_iter.type
        inner_iter.declname = "helper_" + fname + "_" + str(idx)

    api = c_ast.Decl(
        name="helper_" + fname + "_" + str(idx),
        quals=[],
        align=[],
        storage=[],
        funcspec=[],
        type=c_ast.FuncDecl(
            args=c_ast.ParamList(params=decls_copy_modified),
            type=f_type
        ),
        init=None,
        bitsize=None,
    )

    helper_func = c_ast.FuncDef(
        decl=api,
        param_decls=None,
        body=c_ast.Compound(block_items=func_begin +
                            n.node.block_items + func_end),
    )

    helper_func_call = c_ast.FuncCall(
        name=c_ast.ID(name="helper_" + fname + "_" + str(idx)),
        args=c_ast.ExprList(
            exprs=[c_ast.UnaryOp(op="&", expr=c_ast.ID(name=item.name)) for item in func_begin] +
            [c_ast.ID(name=item.name) for item in more_call_attr]
        ),
    )
    return helper_func, helper_func_call


class CheckReturn(c_ast.NodeVisitor):
    def __init__(self):
        self.has_return = False

    def visit(self, node):
        super().visit(node)
        return self.has_return

    def visit_Return(self, node):
        self.has_return = True


def has_return(node):
    check = CheckReturn()
    return check.visit(node)


global_functions = []


def breakdown(func):
    add_functions = []

    global global_functions
    if func.decl.name in global_functions:
        return add_functions
    global_functions.append(func.decl.name)

    fidx = 1

    if not func.body.block_items:
        return add_functions
    for iii in range(len(func.body.block_items)):
        is_break, root = need_break(func.body)
        if not is_break:
            return add_functions

        root.acc()

        blocks = sorted(root.next, key=lambda obj: obj.complexity)

        for item in blocks:
            if item.complexity > 200:
                n = item
                new_func, call = extract_block(
                    n, func, fidx, func.decl.name, has_return(item.node))
                fidx += 1

                item.node.block_items = [call]
                add_functions.append(new_func)
    return add_functions


def wrapper(ast):
    add_functions = []

    for item in ast.ext:
        if type(item) == c_ast.FuncDef:
            add_functions += breakdown(item)

    for f in add_functions:
        ast.ext.append(f)


def process_breakdown(ast):
    for _ in range(4):
        wrapper(ast)
    return ast