from pycparser import c_ast, parse_file, c_generator
from enum import Enum
import json


def generate(ast):
    if ast is None:
        return ""

    generator = c_generator.CGenerator()
    return generator.visit(ast)


class SpecialType(object):
    def __init__(self):
        self._definition = None
        self._type = None
        self._names = []
        self._names_def = []
        self._inner = None


class Variable(object):
    def __init__(self):
        self._definition = []
        self._type = None
        self._name = None
        self._inner = None


class Function(object):
    def __init__(self):
        self._definition = None
        self._name = None
        self._header = None
        self._calle = []
        self._calle_c = []
        self._inner = {}
        self._params = []
        self._inner = None
        self._path = None


class SpecialName(object):
    def __init__(self):
        self._name = None
        self._definition = None
        self._inner = None


class CallExtractor(c_ast.NodeVisitor):
    def __init__(self):
        self.current_function = None
        self.callgraph = {}

    def visit_FuncCall(self, node):
        if type(node.name) == c_ast.ID:
            self.callgraph[self.current_function].append(node.name.name)
        else:
            self.callgraph[self.current_function].append(generate(node.name))
        self.generic_visit(node)

    def visit_FuncDef(self, node):
        pass

    def visit_FuncDef(self, node):
        self.current_function = node.decl.name
        self.callgraph[self.current_function] = []
        self.visit(node.body)

class FunctionGlobalVariableExtractor(c_ast.NodeVisitor):
    def __init__(self, globals):
        self._globals = globals
        self._finds = []
        self.names_finds = []

    def visit(self, node):
        super().visit(node)

    def visit_ID(self, node):
        for glob in self._globals:
            if node.name == glob._name:
                if node.name not in self.names_finds:
                    v = Variable()
                    v._name = node.name
                    self._finds.append(v)
                    self.names_finds.append(node.name)

class Scopes(object):
    def __init__(self):
        self.special_types = []  # List to store special types (e.g., structs, typedefs)
        self.global_variables = []  # List to store global variables
        self.functions = []  # List to store functions
        self.special_names = []  # List to store special names
        self.c_api_functions = set()  # Set to store C API functions (functions not defined in the current code)

    def add_func(self, node):
        # Check if the function is already in the functions list
        for fu in self.functions:
            if fu._name == node.decl.name:
                # If the function does not have a definition yet, process it
                if fu._definition is None:
                    fu._definition = node  # Set the function's definition

                    # Use CallExtractor to extract the function call graph
                    cx = CallExtractor()
                    cx.visit(fu._definition)
                    fu._calle = cx.callgraph[fu._name]

                    # Check if any called function is not defined within the current functions
                    for called_func in fu._calle:
                        if called_func not in {f._name for f in self.functions}:  # If the called function is not defined
                            self.c_api_functions.add(called_func)  # Add it to the c_api_functions set
                            fu._calle_c.append(called_func)

                    # Use ScopeExtractor to extract function parameters and inner scope information
                    iex = ScopeExtractor()
                    if node.decl.type.args:
                        for item in node.decl.type.args.params:
                            iex.scopes.add_global_variable(item)
                            fu._params.append(item)
                    iex.visit(fu._definition.body)
                    fu._inner = iex.scopes

                    fx = FunctionGlobalVariableExtractor(self.global_variables)
                    fx.visit(fu._definition.body)
                    fu._inner.global_variables += fx._finds
                return

        # If the function is not already in the list, create a new Function object and add it
        func = Function()
        func._name = node.decl.name  # Set the function name
        func._definition = node  # Set the function definition

        # Use CallExtractor to extract the function call graph
        cx = CallExtractor()
        cx.visit(func._definition)
        func._calle = cx.callgraph[func._name]

        # Check if any called function is not defined within the current functions
        for called_func in func._calle:
            if called_func not in {f._name for f in self.functions}:  # If the called function is not defined
                self.c_api_functions.add(called_func)  # Add it to the c_api_functions set
                func._calle_c.append(called_func)

        # Use ScopeExtractor to extract function parameters and inner scope information
        iex = ScopeExtractor()
        if node.decl.type.args:
            for item in node.decl.type.args.params:
                iex.scopes.add_global_variable(item)
                func._params.append(item)
        iex.visit(func._definition.body)
        func._inner = iex.scopes

        fx = FunctionGlobalVariableExtractor(self.global_variables)
        fx.visit(func._definition.body)
        func._inner.global_variables += fx._finds

        self.functions.append(func)

    def add_func_name(self, node):
        for fu in self.functions:
            if fu._name == node.name:
                if fu._header == None:
                    fu._header = node
                return

        func = Function()
        func._name = node.name
        func._header = node
        self.functions.append(func)

    def add_special_type(self, node):
        if type(node) == c_ast.Decl:
            for spt in self.special_types:
                if node.type.name in spt._names:
                    if spt._definition == None and ((type(node.type) == c_ast.Enum and node.type.values != None) or
                                                    (type(node.type) != c_ast.Enum and node.type.decls != None)):
                        spt._definition = node
                        spt._names = [node.type.name] + spt._names
                        if type(node.type) != c_ast.Enum:
                            inn = ScopeExtractor()
                            for d in node.type.decls:
                                inn.visit(d)
                            spt._inner = inn.scopes
                    else:
                        spt._names_def.append(node)
                    return

            sp = SpecialType()
            sp._names.append(node.type.name)
            if ((type(node.type) == c_ast.Enum and node.type.values != None) or (type(node.type) != c_ast.Enum and node.type.decls != None)):
                sp._definition = node
                if type(node.type) != c_ast.Enum:
                    inn = ScopeExtractor()
                    for d in node.type.decls:
                        inn.visit(d)
                    sp._inner = inn.scopes
            else:
                sp._names_def.append(node)
            sp._type = type(node.type)
            self.special_types.append(sp)
            return
        elif type(node) == c_ast.Typedef and type(node.type) in (c_ast.TypeDecl, c_ast.PtrDecl, c_ast.FuncDecl):
            name = None
            typ = None
            decls = None
            if type(node.type) == c_ast.TypeDecl:
                if type(node.type.type) == c_ast.Enum:
                    decls = node.type.type
                    name = node.name
                else:
                    decls = node.type.type.decls
                    name = node.name#node.type.type.name
                    if (not decls) and (node.type.type.name != None):
                        name = node.type.type.name
                typ = type(node.type.type)
            elif type(node.type) == c_ast.FuncDecl:
                name = node.name
                typ = type(node.type)
                sp1 = SpecialType()
                sp1._names.append(name)
                sp1._definition = node
                sp1._type = typ
                self.special_types.append(sp1)
                return
            elif type(node.type.type) == c_ast.FuncDecl:
                name = node.name
                typ = type(node.type.type)
                sp1 = SpecialType()
                sp1._names.append(name)
                sp1._definition = node
                sp1._type = typ
                self.special_types.append(sp1)
                inn = ScopeExtractor()
                for d in node.type.type.args.params:
                    inn.visit(d)
                sp1._inner = inn.scopes
                return
            else:
                name = node.type.type.type.name
                decls = node.type.type.type.decls
                typ = type(node.type.type.type)

            for spt in self.special_types:
                if name in spt._names:
                    if spt._definition == None and decls != None:
                        inn = ScopeExtractor()
                        for d in decls:
                            inn.visit(d)
                        spt._inner = inn.scopes
                        spt._definition = node
                        spt._names = [name] + spt._names
                    else:
                        spt._names_def.append(node)
                        spt._names.append(name)
                    return

            sp1 = SpecialType()
            sp1._names.append(name)
            if decls != None:
                inn = ScopeExtractor()
                for d in decls:
                    inn.visit(d)
                sp1._inner = inn.scopes
                sp1._definition = node
            else:
                sp1._names_def.append(node)
            sp1._type = typ
            self.special_types.append(sp1)

    def add_global_variable(self, node):
        if type(node) == c_ast.EllipsisParam:
            return
        for g in self.global_variables:
            if g._name == node.name:
                g._definition.append(node)
                return

        var = Variable()
        var._definition = [node]
        if type(node.type) == c_ast.PtrDecl and type(node.type.type) == c_ast.TypeDecl and type(node.type.type.type) == c_ast.Struct:
            var._name = generate(node.type.type.type)
        else:
            var._name = node.name

        var._type = generate(node.type)
        self.global_variables.append(var)

    def add_typedef(self, node):
        if type(node.type) != c_ast.ArrayDecl:
            for sp in self.special_types:
                iter = node
                while type(iter) != c_ast.IdentifierType:
                    iter = iter.type
                if iter.names[0] in sp._names:
                    sp._names.append(node.name)
                    sp._names_def.append(node)
        t = SpecialName()
        t._name = node.name
        t._definition = node
        self.special_names.append(t)

    def get_global_variables_used_in_body(self, body_node):
        """
        Extract global variables used in the body of the function.

        Args:
            body_node: The body of the function to inspect for global variable usage.

        Returns:
            list: A list of global variables used inside the function body.
        """
        global_vars = []
        for stmt in body_node.statements:
            if isinstance(stmt, c_ast.ID):  # Check for references to variables (global or local)
                var_name = stmt.name
                if var_name in self.scopes.global_variables:  # If it's a global variable
                    global_vars.append(var_name)
        return global_vars


class ScopeExtractor(c_ast.NodeVisitor):
    def __init__(self):
        self.scopes = Scopes()

    def visit_Decl(self, n):
        if type(n.type) == c_ast.FuncDecl:
            self.scopes.add_func_name(n)
        elif type(n.type) in (c_ast.Struct, c_ast.Union, c_ast.Enum):
            self.scopes.add_special_type(n)
        elif type(n.type) in (c_ast.TypeDecl, c_ast.PtrDecl) and type(n.type.type) in (c_ast.Struct, c_ast.Union, c_ast.FuncDecl):
            self.scopes.add_global_variable(n)
        else:
            self.scopes.add_global_variable(n)
    
    def visit_Typedef(self, n):
        if ((type(n.type) == c_ast.TypeDecl and type(n.type.type) in (c_ast.Struct, c_ast.Union, c_ast.FuncDecl, c_ast.Enum)) or
            (type(n.type) == c_ast.PtrDecl and type(n.type.type.type) in (c_ast.Struct, c_ast.Union, c_ast.FuncDecl, c_ast.Enum)) or
            (type(n.type) == c_ast.PtrDecl and type(n.type.type) == c_ast.FuncDecl) or
                (type(n.type) == c_ast.FuncDecl)):
            self.scopes.add_special_type(n)
        else:
            self.scopes.add_typedef(n)

    def visit_FuncDef(self, n):
        self.scopes.add_func(n)

    def visit_FileAST(self, n):
        seen = True
        for ext in n.ext:
            if type(ext) == c_ast.Typedef and ext.name == "START_DELIMETER":
                seen = False
            if seen:
                self.visit(ext)
            if type(ext) == c_ast.Typedef and ext.name == "END_DELIMETER":
                seen = True

def information_to_dict(scopes: Scopes):
    result = {}

    result["special_type"] = []
    for spt in scopes.special_types:
        typ = {}
        typ["type"] = str(spt._type)
        typ["definition"] = spt._definition
        typ["name"] = spt._names[0]
        typ["names"] = []
        for i in range(len(spt._names_def)):
            typ["names"].append(spt._names_def[i])

        typ["names"] = list(set(typ["names"]))
        if typ["definition"] in typ["names"]:
            typ["names"].remove(typ["definition"])

        if spt._inner:
            typ["inner"] = information_to_dict(spt._inner)
        result["special_type"].append(typ)

    result["global_variable"] = []
    for g in scopes.global_variables:
        gt = {}
        gt["name"] = g._name
        gt["type"] = g._type
        gt["definition"] = []
        for d in g._definition:
            gt["definition"].append(d)
        gt["definition"] = list(set(gt["definition"]))
        result["global_variable"].append(gt)

    result["function"] = []
    for func in scopes.functions:
        f = {}
        f["name"] = func._name
        f["header"] = func._header
        f["params"] = [p for p in func._params]
        f["definition"] = func._definition
        f["calle"] = list(set(func._calle))
        if func._inner:
            f["inner"] = information_to_dict(func._inner)
        result["function"].append(f)

    result["typedefs"] = []
    for n in scopes.special_names:
        result["typedefs"].append(n._definition)

    return result


def information_to_json(scopes: Scopes, path=None):
    result = {}
    if not scopes:
        return result

    result["special_type"] = []
    for spt in scopes.special_types:
        typ = {}
        typ["path"] = path
        typ["type"] = str(spt._type)
        typ["definition"] = generate(spt._definition)
        typ["name"] = spt._names[0]
        typ["names"] = []
        for i in range(len(spt._names_def)):
            typ["names"].append(generate(spt._names_def[i]))

        typ["names"] = sorted(list(set(typ["names"])))
        if typ["definition"] in typ["names"]:
            typ["names"].remove(typ["definition"])

        if spt._inner:
            typ["inner"] = information_to_json(spt._inner)
        result["special_type"].append(typ)

    result["global_variable"] = []
    for g in scopes.global_variables:
        gt = {}
        gt["path"] = path
        gt["name"] = g._name
        gt["type"] = str(g._type)
        gt["definition"] = []
        for d in g._definition:
            gt["definition"].append(generate(d))
        gt["definition"] = sorted(list(set(gt["definition"])))
        result["global_variable"].append(gt)

    result["function"] = []
    for func in scopes.functions:
        f = {}
        f["path"] = path
        f["name"] = func._name
        f["header"] = generate(func._header)
        f["params"] = [generate(p) for p in func._params]
        f["definition"] = generate(func._definition)
        f["calle"] = sorted(list(set(func._calle)))
        f["inner"] = information_to_json(func._inner)
        result["function"].append(f)

    result["typedefs"] = []
    for n in scopes.special_names:
        result["typedefs"].append(generate(n._definition))

    return result

class ExtractFuncPtrDeps(c_ast.NodeVisitor):
    def __init__(self, funcs):
        self.func_ptrs = []
        self.available_funcs = funcs

    def visit(self, node):
        super().visit(node)
        return list(set(self.func_ptrs))

    def visit_FuncCall(self, node):
        if node.args:
            self.visit(node.args)

    def visit_ID(self, node):
        if node.name in self.available_funcs:
            self.func_ptrs.append(node.name)

def extract_func_ptrs(scopes: Scopes):
    available_funcs = []
    for func in scopes.functions:
        available_funcs.append(func._name)

    for func in scopes.functions:
        if func._definition:
            ex = ExtractFuncPtrDeps(available_funcs)
            ptrs = ex.visit(func._definition)
            func._calle += ptrs

def extract_information(ast):
    ex = ScopeExtractor()
    ex.visit(ast)
    # ex.scopes.extract_c_api_functions()
    extract_func_ptrs(ex.scopes)
    return ex.scopes


def extract_callgraph(ast):
    ex = CallExtractor()
    ex.visit(ast)
    return ex.callgraph
