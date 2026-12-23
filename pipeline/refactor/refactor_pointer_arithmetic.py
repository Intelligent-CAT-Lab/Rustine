from pycparser import c_ast, parse_file, c_generator, c_parser
from .generator import generate
import copy


class Convert(c_ast.NodeVisitor):
    def __init__(self, name):
        self.name = name

    def visit(self, node):
        super().visit(node)

    def visit_ID(self, node):
        if node.name == self.name:
            node.name = f"{node.name}_idx"


class CheckPointerArithmetic(c_ast.NodeVisitor):
    def __init__(self):
        self.valid_pointers = []
        self.pointers = []

    def visit(self, node):
        super().visit(node)

    def visit_Decl(self, node):
        if type(node.type) == c_ast.PtrDecl:
            self.pointers.append(node.name)
        self.visit(node.type)

    def visit_Assignment(self, node):
        if type(node.lvalue) == c_ast.ID and node.op in ["+=", "-=", "*=", "/=", "="] and node.lvalue.name in self.pointers:
            self.valid_pointers.append(node.lvalue.name)
            con = Convert(node.lvalue.name)
            con.visit(node.rvalue)
            node.lvalue.name = f"{node.lvalue.name}_idx"


class RefactorPointerArithmetic(c_ast.NodeVisitor):
    def __init__(self, pointers, root):
        self.pointers = pointers
        self.root = root
        self.current = 0
        self.new_node = {}

    def visit_Compound(self, node):
        if node.block_items == None:
            return
        # snapshot
        snapshot = self.new_node
        self.new_node = {}
        for idx in range(len(node.block_items)):
            self.current = idx
            self.visit(node.block_items[idx])

        for idx, n in reversed(self.new_node.items()):
            node.block_items.insert(idx, n)

        # Recovery
        self.new_node = snapshot

    def visit(self, node):
        if node == None:
            return
        super().visit(node)

    def visit_Decl(self, node):
        if type(node.type) == c_ast.PtrDecl and node.name in self.pointers:
            idx_node = c_ast.Decl(name=f"{node.name}_idx",
                                  align=[],
                                  quals=[],
                                  storage=[],
                                  funcspec=[],
                                  type=c_ast.TypeDecl(declname=f"{node.name}_idx",
                                                      quals=[],
                                                      align=[],
                                                      type=c_ast.IdentifierType(names=['unsigned', 'int'])),
                                  init=c_ast.Constant(type="int", value="0"),
                                  bitsize=None
                                  )
            self.new_node[self.current + 1] = idx_node
        self.visit(node.type)
        self.visit(node.init)


class RefactorSelfPointer(c_ast.NodeVisitor):
    def __init__(self, pointers, root):
        self.pointers = pointers
        self.parents = []
        self.root = root
        self.current = 0

    def init_visit(self):
        if self.root.block_items == None:
            return
        for idx in range(len(self.root.block_items)):
            self.current = idx
            self.visit(self.root.block_items[idx])

    def visit(self, node):
        if node == None:
            return
        self.parents.append(node)
        super().visit(node)
        self.parents.pop()

    def visit_ID(self, node):
        if node.name in self.pointers:
            parent = self.parents[-2]
            replace = c_ast.UnaryOp(op="&",
                                    expr=c_ast.ArrayRef(name=c_ast.ID(name=node.name),
                                                        subscript=c_ast.ID(name=f"{node.name}_idx")))
            if type(parent) == c_ast.UnaryOp:
                parent.expr = replace
            elif type(parent) == c_ast.BinaryOp:
                if parent.left is node:
                    parent.left = replace
                else:
                    parent.right = replace
            elif type(parent) == c_ast.Assignment:
                parent.rvalue = replace
            elif type(parent) == c_ast.ArrayRef:
                sub_replace = c_ast.BinaryOp(
                    op="+", left=copy.deepcopy(parent.subscript), right=c_ast.ID(name=f"{node.name}_idx"))
                parent.subscript = sub_replace


class CleanUpSelfPointer(c_ast.NodeVisitor):
    def __init__(self, pointers, root):
        self.pointers = pointers
        self.parents = []
        self.root = root
        self.current = 0

    def init_visit(self):
        if self.root.block_items == None:
            return
        for idx in range(len(self.root.block_items)):
            self.current = idx
            self.visit(self.root.block_items[idx])

    def visit(self, node):
        if node == None:
            return
        self.parents.append(node)
        super().visit(node)
        self.parents.pop()

    def visit_UnaryOp(self, node):
        if node.op == "*" and type(node.expr) == c_ast.UnaryOp and node.expr.op == "&":
            for name in self.parents[-2].__slots__:
                value = getattr(self.parents[-2], name)
                if value is node:
                    setattr(self.parents[-2], name, node.expr.expr)


def resolve_pointer(func):
    ex = CheckPointerArithmetic()
    ex.visit(func)
    
    pointers = list(set(ex.valid_pointers))
    input_pointers = []
    if func.decl.type.args:
        for param in func.decl.type.args.params:
            if type(param) == c_ast.EllipsisParam:
                continue
            if param.name in pointers:
                input_pointers.append(param.name)
                idx_node = c_ast.Decl(name=f"{param.name}_idx",
                                  align=[],
                                  quals=[],
                                  storage=[],
                                  funcspec=[],
                                  type=c_ast.TypeDecl(declname=f"{param.name}_idx",
                                                      quals=[],
                                                      align=[],
                                                      type=c_ast.IdentifierType(names=['unsigned', 'int'])),
                                  init=c_ast.Constant(type="int", value="0"),
                                  bitsize=None
                                  )
                func.body.block_items = [idx_node] + func.body.block_items

    func = func.body

    ref = RefactorPointerArithmetic(list(set(ex.valid_pointers)), func)
    ref.visit(func)

    s = RefactorSelfPointer(list(set(ex.valid_pointers)), func)
    s.init_visit()

    c = CleanUpSelfPointer(list(set(ex.valid_pointers)), func)
    c.init_visit()

    if len(ex.valid_pointers) > 0:
        return True
    return False


def process_pointer_arithmetic(ast):
    affected = []
    for item in ast.ext:
        if type(item) == c_ast.FuncDef:
            check = resolve_pointer(item)
            if check:
                affected.append(item.decl.name)
    return ast,affected
