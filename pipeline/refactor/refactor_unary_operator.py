from pycparser import c_ast
import copy
from .generator import generate


class RefactorUnary(object):
    def __init__(self):
        self.scope = []
        self.idx = 0
        self.prev = []
        self.parent = None

    def _enter_scope(self, node):
        self.prev.append(self.idx)
        self.scope.append(node)
        self.idx = 0

    def _exit_scope(self):
        self.scope.pop()
        self.idx = self.prev.pop()

    def visit(self, node, is_root=False):
        method = 'visit_' + node.__class__.__name__
        # print(method, generate(node))
        return getattr(self, method, self.generic_visit)(node, is_root)

    def generic_visit(self, node, is_root):
        if node is None:
            return
        else:
            1 / 0

    def visit_Constant(self, n, is_root):
        pass

    def visit_ID(self, n, is_root):
        pass

    def visit_Pragma(self, n, is_root):
        pass

    def visit_ArrayRef(self, n, is_root):
        self.parent = n
        self.visit(n.subscript)

    def visit_StructRef(self, n, is_root):
        self.parent = n
        self.visit(n.field)

    def visit_FuncCall(self, n, is_root):
        if n.args:
            for arg in n.args.exprs:
                self.parent = n
                self.visit(arg)

    def visit_UnaryOp(self, n, is_root):
        if is_root:
            if n.op == 'p++' or n.op == '++':
                one = c_ast.Constant('int', 1)
                one.value = 1
                ass = c_ast.Assignment(
                    op='+=', lvalue=copy.deepcopy(n.expr), rvalue=one)
                if hasattr(self.scope[-1], '__getitem__'):
                    self.scope[-1][self.idx] = ass
                else:
                    self.scope[-1].next = ass
            elif n.op == 'p--' or n.op == '--':
                one = c_ast.Constant('int', 1)
                one.value = 1
                ass = c_ast.Assignment(
                    op='-=', lvalue=copy.deepcopy(n.expr), rvalue=one)
                if hasattr(self.scope[-1], '__getitem__'):
                    self.scope[-1][self.idx] = ass
                else:
                    self.scope[-1].next = ass
        else:
            if n.op == 'p++' or n.op == '++':
                if type(n.expr) == c_ast.ID:
                    one = c_ast.Constant('int', 1)
                    one.value = 1
                    ass = c_ast.Assignment(
                        op='+=', lvalue=copy.deepcopy(n.expr), rvalue=one)
                    if type(self.parent) == c_ast.UnaryOp:
                        self.parent.expr = n.expr
                    elif type(self.parent) == c_ast.Assignment:
                        self.parent.rvalue = n.expr
                    elif type(self.parent) == c_ast.InitList:
                        index = self.parent.exprs.index(n)
                        self.parent.exprs[index] = n.expr
                    elif type(self.parent) == c_ast.FuncCall:
                        index = self.parent.args.exprs.index(n)
                        self.parent.args.exprs[index] = n.expr
                    elif type(self.parent) == c_ast.ArrayRef:
                        self.parent.subscript = n.expr

                    if n.op == 'p++':
                        self.scope[-1].insert(self.idx + 1, ass)
                    else:
                        self.scope[-1].insert(self.idx, ass)

            elif n.op == 'p--' or n.op == '--':
                if type(n.expr) == c_ast.ID:
                    one = c_ast.Constant('int', 1)
                    one.value = 1
                    ass = c_ast.Assignment(
                        op='-=', lvalue=copy.deepcopy(n.expr), rvalue=one)
                    if type(self.parent) == c_ast.UnaryOp:
                        self.parent.expr = n.expr
                    elif type(self.parent) == c_ast.Assignment:
                        self.parent.rvalue = n.expr
                    elif type(self.parent) == c_ast.InitList:
                        index = self.parent.exprs.index(n)
                        self.parent.exprs[index] = n.expr
                    elif type(self.parent) == c_ast.FuncCall:
                        index = self.parent.args.exprs.index(n)
                        self.parent.args.exprs[index] = n.expr
                    elif type(self.parent) == c_ast.ArrayRef:
                        self.parent.subscript = n.expr

                    if n.op == 'p--':
                        self.scope[-1].insert(self.idx + 1, ass)
                    else:
                        self.scope[-1].insert(self.idx, ass)
        self.parent = n
        self.visit(n.expr)

    def visit_BinaryOp(self, n, is_root):
        self.parent = n
        self.visit(n.left)
        self.parent = n
        self.visit(n.right)

    def visit_Assignment(self, n, is_root):
        self.parent = n
        self.visit(n.lvalue)
        self.parent = n
        self.visit(n.rvalue)

    def visit_IdentifierType(self, n, is_root):
        pass

    def visit_Decl(self, n, is_root):
        self.parent = n
        if n.init:
            self.visit(n.init)
        self.parent = n
        if n.type:
            self.visit(n.type)

    def visit_DeclList(self, n, is_root):
        self.parent = n
        self.visit(n.decls)

    def visit_Typedef(self, n, is_root):
        self.parent = n
        self.visit(n.type)

    def visit_Cast(self, n, is_root):
        self.parent = n
        self.visit(n.to_type)
        self.parent = n
        self.visit(n.expr)

    def visit_ExprList(self, n, is_root):
        for ex in n.exprs:
            self.parent = n
            self.visit(ex)

    def visit_InitList(self, n, is_root):
        for ex in n.exprs:
            self.parent = n
            self.visit(ex)

    def visit_Enum(self, n, is_root):
        if n.values:
            for en in n.values:
                self.parent = n
                self.visit(en)

    def visit_Alignas(self, n, is_root):
        pass

    def visit_Enumerator(self, n, is_root):
        pass

    def visit_FuncDef(self, n, is_root):
        self.parent = n
        self.visit(n.decl)
        self.parent = n
        self.visit(n.param_decls)
        self.parent = n
        self.visit(n.body)

    def visit_FileAST(self, n, is_root):
        self.parent = n
        for ext in n.ext:
            self.parent = n
            self.visit(ext)

    def visit_Compound(self, n, is_root):
        self.parent = n
        if n.block_items:
            self._enter_scope(n.block_items)
            length = len(n.block_items)
            i = 0
            # for item in n.block_items:
            # for i in range(length):
            while i < length:
                self.parent = n
                self.visit(n.block_items[i], True)

                new_len = len(n.block_items)
                diff = new_len - length

                length = new_len
                i += (1 + diff)
                self.idx += (1 + diff)
            self._exit_scope()

    def visit_CompoundLiteral(self, n, is_root):
        self.parent = n
        self.visit(n.type)
        self.parent = n
        self.visit(n.init)

    def visit_EmptyStatement(self, n, is_root):
        pass

    def visit_ParamList(self, n, is_root):
        for par in n.params:
            self.parent = n
            self.visit(par)

    def visit_Return(self, n, is_root):
        self.parent = n
        self.visit(n.expr)

    def visit_Break(self, n, is_root):
        pass

    def visit_Continue(self, n, is_root):
        pass

    def visit_TernaryOp(self, n, is_root):
        pass

    def visit_If(self, n, is_root):
        # return
        self.parent = n
        # self.visit(n.cond)

        if n.iftrue:
            if type(n.iftrue) != c_ast.Compound:
                blk = c_ast.Compound([n.iftrue])
                n.iftrue = blk
            self.parent = n
            self.visit(n.iftrue)

        if n.iffalse:
            if type(n.iftrue) != c_ast.Compound:
                blk = c_ast.Compound([n.iffalse])
                n.iffalse = blk
            self.parent = n
            self.visit(n.iffalse)

    def visit_For(self, n, is_root):
        self.parent = n
        # self.visit(n.cond)

        if n.next:
            if type(n.next) == c_ast.ExprList:
                self._enter_scope(n.next.exprs)
                for item in n.next.exprs:
                    self.parent = n
                    self.visit(item, True)
                    self.idx += 1
                self._exit_scope()
            else:
                self._enter_scope(n)
                self.parent = n
                self.visit(n.next, True)
                self._exit_scope()

        self.parent = n
        if type(n.stmt) != c_ast.Compound:
            n.stmt = c_ast.Compound(block_items=[n.stmt])
        self.visit(n.stmt)

    def visit_While(self, n, is_root):
        self.parent = n
        # self.visit(n.cond)
        self.parent = n
        if type(n.stmt) != c_ast.Compound:
            n.stmt = c_ast.Compound(block_items=[n.stmt])
        self.visit(n.stmt)

    def visit_DoWhile(self, n, is_root):
        self.parent = n
        # self.visit(n.cond)
        self.parent = n
        if type(n.stmt) != c_ast.Compound:
            n.stmt = c_ast.Compound(block_items=[n.stmt])
        self.visit(n.stmt)

    def visit_StaticAssert(self, n, is_root):
        pass

    def visit_Switch(self, n, is_root):
        self.parent = n
        # self.visit(n.cond)
        self.parent = n
        self.visit(n.stmt)

    def visit_Case(self, n, is_root):
        if n.stmts:
            self._enter_scope(n.stmts)
            for item in n.stmts:
                self.parent = n
                self.visit(item, True)
                self.idx += 1
            self._exit_scope()

    def visit_Default(self, n, is_root):
        if n.stmts:
            self._enter_scope(n.stmts)
            for item in n.stmts:
                self.parent = n
                self.visit(item, True)
                self.idx += 1
            self._exit_scope()

    def visit_Label(self, n, is_root):
        self.parent = n
        self.visit(n.stmt)

    def visit_Goto(self, n, is_root):
        pass

    def visit_EllipsisParam(self, n, is_root):
        pass

    def visit_Struct(self, n, is_root):
        if n.decls:
            for dcl in n.decls:
                self.parent = n
                self.visit(dcl)

    def visit_Typename(self, n, is_root):
        self.parent = n
        self.visit(n.type)

    def visit_Union(self, n, is_root):
        if n.decls:
            for dcl in n.decls:
                self.parent = n
                self.visit(dcl)

    def visit_NamedInitializer(self, n, is_root):
        self.parent = n
        self.visit(n.expr)

    def visit_FuncDecl(self, n, is_root):
        self.parent = n
        self.visit(n.args)
        self.parent = n
        self.visit(n.type)

    def visit_ArrayDecl(self, n, is_root):
        self.parent = n
        self.visit(n.type)
        self.parent = n
        self.visit(n.dim)

    def visit_TypeDecl(self, n, is_root):
        self.parent = n
        self.visit(n.type)

    def visit_PtrDecl(self, n, is_root):
        self.parent = n
        self.visit(n.type)


def process_unary_operator(ast):
    tr = RefactorUnary()
    tr.visit(ast)
    return ast
