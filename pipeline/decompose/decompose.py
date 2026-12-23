from pathlib import Path
import os
import re
from analyze import generate
from analyze.call_graph import Variable
from tree_sitter import Language, Parser
import tree_sitter_rust
from pycparser import c_ast
import json

def topological_sort(translation_seq):
    visited = set()
    stack = []
    main_stack = []

    def dfs(node: str):
        visited.add(node)
        if not translation_seq[node].is_cyclic_merged:
            for neighbor in translation_seq[node].dependent:
                if neighbor not in visited:
                    dfs(neighbor)
        else:
            for sub_node in translation_seq[node].cyclic_merged_items:
                for neighbor in sub_node.dependent:
                    if neighbor not in visited:
                        dfs(neighbor)
        stack.append(node)

    for node in translation_seq:
        if node not in visited:
            dfs(node)
            main_stack += list(reversed(stack))
            stack = []

    def find_dep(source: str, dest: str):
        if not translation_seq[dest].is_cyclic_merged:
            for neighbor in translation_seq[dest].dependent:
                if dest != neighbor and source == neighbor:
                    return True
        else:
            for sub_node in translation_seq[dest].cyclic_merged_items:
                for neighbor in sub_node.dependent:
                    if dest != neighbor and source == neighbor:
                        return True
        return False

    length = len(main_stack)
    for i in range(length):
        for j in range(i):
            if find_dep(main_stack[i], main_stack[j]):
                main_stack.insert(j, main_stack.pop(i))
    
    if 'lil_func_proc_t' in main_stack and 'lil_t' in main_stack:
        # print("APPLIED")
        main_stack.remove('lil_t')
        key2_index = main_stack.index('lil_func_proc_t')
        main_stack.insert(key2_index, 'lil_t')

    # for i in range(length):
    #     for j in range(i):
    #         if find_dep(main_stack[i], main_stack[j]):
    #             print("Found\t", main_stack[i], main_stack[j])
    return main_stack

class TranslationUnit(object):
    def __init__(self):
        self.source_code = None
        self.translated_code = ""
        self.hint = None
        self.section = None
        self.file = None
        self.error = ""
        self.dependent = []
        self.header = None
        self.params = None
        self.lifetime_hint = []
        self.type = None
        self.global_variables = []
        self.calle = []
        self.calle_c=[]
        self.key = None
        self.is_ffi = False
        self.is_cyclic_merged = False
        self.is_pointer_refactored=False
        self.cyclic_merged_items = []
        self.example_usage = None

class TranslationUnitDecoder(json.JSONDecoder):
    def __init__(self, *args, **kwargs):
        super().__init__(object_hook=self.object_hook, *args, **kwargs)
    
    def object_hook(self, obj):
        if isinstance(obj, dict):
            if "translated_code" in obj and "error" in obj and "dependent" in obj and "lifetime_hint" in obj and "global_variables" in obj and "calle" in obj:
                tr = TranslationUnit()
                if "source_code" in obj:
                    tr.source_code = obj["source_code"] 
                tr.translated_code = obj["translated_code"]
                if "hint" in obj:
                    tr.hint = obj["hint"]
                if "section" in obj:
                    tr.section = obj["section"]
                if "file" in obj:
                    tr.file = obj["file"]
                tr.error = obj["error"]
                tr.dependent = obj["dependent"]
                if "header" in obj:
                    tr.header = obj["header"]
                if "params" in obj:
                    tr.params = obj["params"]
                tr.lifetime_hint = obj["lifetime_hint"]
                if "type" in obj:
                    tr.type = obj["type"]
                tr.global_variables = obj["global_variables"]
                tr.calle = obj["calle"]
                tr.calle_c = obj["calle_c"]
                if "key" in obj:
                    tr.key = obj["key"]
                tr.is_ffi = obj["is_ffi"]
                tr.is_cyclic_merged = obj["is_cyclic_merged"]
                tr.is_pointer_refactored = obj["is_pointer_refactored"]
                tr.cyclic_merged_items = obj["cyclic_merged_items"]
                if "example_usage" in obj:
                    tr.example_usage = obj["example_usage"]
                return tr
        return obj

class TranslationUnitEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, TranslationUnit):
            # Convert MyClass instance to a dictionary
            result = {}
            if obj.source_code:
                result["source_code"] = obj.source_code
            result["translated_code"] = obj.translated_code
            if obj.hint:
                result["hint"] = obj.hint
            if obj.section:
                result["section"] = obj.section
            if obj.file:
                result["file"] = obj.file
            result["error"] = obj.error
            result["dependent"] = obj.dependent
            if obj.header:
                result["header"] = obj.header
            if obj.params:
                result["params"] = obj.params
            result["lifetime_hint"] = obj.lifetime_hint
            if obj.type:
                result["type"] = str(obj.type)
            result["global_variables"] = obj.global_variables
            result["calle"] = obj.calle
            result["calle_c"] = obj.calle_c
            if obj.key:
                result["key"] = obj.key
            result["is_ffi"] = obj.is_ffi
            result["is_cyclic_merged"] = obj.is_cyclic_merged
            result["is_pointer_refactored"] = obj.is_pointer_refactored
            result["cyclic_merged_items"] = obj.cyclic_merged_items
            if obj.example_usage is not None:
                result["example_usage"] = obj.example_usage
            return result
        return super().default(obj)

def to_snake_case(name: str) -> str:
    """
    Convert a given string to snake_case.

    Examples:
        "camelCase" -> "camel_case"
        "PascalCase" -> "pascal_case"
        "kebab-case" -> "kebab_case"
        "some text" -> "some_text"
        "SomeText" -> "some_text"
    """
    name = name.replace("-", "_").replace(" ", "_")
    name = re.sub(r'(?<!^)([A-Z])', r'_\1', name)
    return name.lower()

class ExtractMetrics(c_ast.NodeVisitor):
    def __init__(self):
        self.structs = 0
        self.union = 0

    def visit(self, node):
        super().visit(node)

    def visit_Struct(self, node):
        self.structs += 1
        if node.decls:
            self.visit(node.decls)

    def visit_Union(self, node):
        self.union += 1
        if node.decls:
            self.visit(node.decls)

class HasID(c_ast.NodeVisitor):
    def __init__(self):
        self.ids = []

    def visit(self, node):
        super().visit(node)

    def visit_ID(self, node):
        self.ids.append(node.name)

class CheckPointerArithmeticStat(c_ast.NodeVisitor):
    def __init__(self):
        self.valid_pointers = []
        self.pointers = []
        self.derefs = 0

    def visit(self, node):
        super().visit(node)

    def visit_Decl(self, node):
        if type(node.type) == c_ast.PtrDecl:
            self.pointers.append(node.name)
            # print("Decl: ", node.name, generate(node))
        self.visit(node.type)
        if node.init:
            self.visit(node.init)

    def visit_Assignment(self, node):
        if type(node.lvalue) == c_ast.ID and node.op in ["+=", "-=", "*=", "/="] and node.lvalue.name in self.pointers:
            self.valid_pointers.append(node.lvalue.name)
            # print("Ass", node.lvalue.name, generate(node))
        self.visit(node.lvalue)
        self.visit(node.rvalue)

    def visit_UnaryOp(self, node):
        if type(node.expr) == c_ast.ID and node.op in ["++", "--", "p++", "p--"] and node.expr.name in self.pointers:
            self.valid_pointers.append(node.expr.name)
            # print("UN", node.expr.name, generate(node))
        
        if node.op == "*":
            self.derefs += 1
        self.visit(node.expr)

def stat_code(info, test_info, example_info):
    report = {}
    functions = 0
    structs = 0
    union = 0
    global_var = 0
    pointer_decl = 0
    pointer_deref = 0
    pointer_arithmetic = 0
    all_fragments = 0
    root, translation_seq = decompose_stage(info, test_info, example_info, [], False)
    for k, unit in translation_seq.items():
        if unit.is_ffi:
            continue
        if unit.source_code != "":
            all_fragments += 1
            if unit.hint == "global_variables":
                global_var += 1
            elif unit.hint == "functions":
                chk = CheckPointerArithmeticStat()
                chk.visit(root[k]._definition)
                pointer_decl += len(chk.pointers)
                pointer_arithmetic += len(chk.valid_pointers)
                pointer_deref += chk.derefs
                functions += 1
            elif unit.hint == "special_types":
                ext = ExtractMetrics()
                ext.visit(root[k]._definition)
                union += ext.union
                structs += ext.structs
    report = {}
    report["number_of_struct"] = structs
    report["number_of_union"] = union
    report["number_of_function"] = functions
    report["number_of_global_variable"] = global_var
    report["number_of_raw_pointer_decleration"] = pointer_decl
    report["number_of_raw_pointer_derefrence"] = pointer_deref
    report["number_of_raw_pointer_arithmetic"] = pointer_arithmetic
    report["number_of_all_fragments"] = all_fragments

    return report


def dump_translation_seq(translation_seq, output=None):
    if output:
        with open(output, "w") as f:
            print(json.dumps(translation_seq, cls=TranslationUnitEncoder, indent=4), file=f)
    else:
        print(json.dumps(translation_seq, cls=TranslationUnitEncoder, indent=4))


def load_translation_seq(input):
    with open(input, 'r') as file:
        return json.load(file, cls=TranslationUnitDecoder)

def decompose_code(info, output, test_info, example_info):
    if not os.path.exists(output):
        os.makedirs(output)

    if not os.path.exists(output/"src"):
        os.makedirs(output/"src")

    if test_info and (not os.path.exists(output/"tests")):
        os.makedirs(output/"tests")

    if example_info and (not os.path.exists(output/"examples")):
        os.makedirs(output/"examples")

    root, translation_seq = decompose_stage(info, test_info, example_info)
    for k, unit in translation_seq.items():
        if not unit.is_cyclic_merged:
            if unit.is_ffi:
                continue

            file_name = Path(to_snake_case(unit.file)).stem + ".c"
            if unit.source_code != "":
                with open(output/unit.section/file_name, "a") as f:
                    if unit.lifetime_hint:
                        print("// hint: ", unit.lifetime_hint, file=f)
                    print(unit.source_code, file=f)
                    print("/*** DEPENDENCIES:", file=f)
                    for d in unit.dependent:
                        if translation_seq[d].source_code != "":
                            print(translation_seq[d].source_code, file=f)
                            print("----------------------------", file=f)
                    print("***/\n\n", file=f)
        else:
            for u in unit.cyclic_merged_items:
                if u.is_ffi:
                    continue
                file_name = Path(to_snake_case(u.file)).stem + ".c"
                if u.source_code != "":
                    with open(output/u.section/file_name, "a") as f:
                        print("// element in merge of: ", unit.key, file=f)
                        if u.lifetime_hint:
                            print("// hint: ", u.lifetime_hint, file=f)
                        print(u.source_code, file=f)
                        print("/*** DEPENDENCIES:", file=f)
                        for d in u.dependent:
                            if translation_seq[d].source_code != "":
                                print(translation_seq[d].source_code, file=f)
                                print("----------------------------", file=f)
                        print("***/\n\n", file=f)

def extract_rust_item_by_name(node, target_name, rust_code_content):
    """
    Recursively find and extract the Rust code block by name.

    Args:
        node (Node): A Tree-sitter node to check.
        target_name (str): The name to match in the Rust code.
        rust_code_content (str): The full Rust code as a string.

    Returns:
        str: The matched Rust code block, or None if no match.
    """
    # Look for nodes that have a 'name' field
    identifier_node = node.child_by_field_name('name')

    if identifier_node:
        rust_name = rust_code_content[identifier_node.start_byte:identifier_node.end_byte]
        if target_name == rust_name:
            # Return the entire code block for the matched name
            return rust_code_content[node.start_byte:node.end_byte].strip()

    # Recursively check all child nodes
    for child in node.children:
        result = extract_rust_item_by_name(child, target_name, rust_code_content)
        if result:
            return result

    return None

def find_usage(translation_seq, subj):
    usages = []
    for key in translation_seq:
        if subj in translation_seq[key].dependent:
            usages.append(key)
    return usages

def update_example_usage(translation_seq):
    for key in translation_seq:
        if translation_seq[key].hint == "special_types" or translation_seq[key].hint == "global_variables":
            translation_seq[key].example_usage = find_usage(translation_seq, key)

def ffi_detection(root, translation_seq):
    parser = Parser()
    rust_language = Language(tree_sitter_rust.language())
    parser.language = rust_language

    new_items = {}
    current_file_dir = Path(__file__).parent.resolve()
    with open(current_file_dir/"bindings.rs", "r") as f:
        code = f.read()
    tree = parser.parse(bytes(code, "utf8"))
    root_node = tree.root_node
    for key, unit in translation_seq.items():
        if unit.calle_c:
            for c in unit.calle_c:
                rcode = extract_rust_item_by_name(root_node, c, code)
                if rcode:
                    tr = TranslationUnit()
                    tr.source_code = rcode
                    tr.is_ffi = True
                    new_items[c] = tr
                    unit.dependent.append(c)
        if unit.source_code == "":
            rcode = extract_rust_item_by_name(root_node, key, code)
            unit.source_code = rcode
            unit.is_ffi = True
    translation_seq.update(new_items)

class GetIDs(c_ast.NodeVisitor):
    def __init__(self):
        self.ids = []
    def visit(self, node):
        super().visit(node)
    def visit_ID(self, node):
        self.ids.append(node.name)

class GetIdentifier(c_ast.NodeVisitor):
    def __init__(self):
        self.ids = []
    def visit(self, node):
        super().visit(node)
    def visit_IdentifierType(self, node):
        self.ids = node.names

class ModifiedValues(c_ast.NodeVisitor):
    def __init__(self):
        self.modified = []

    def visit(self, node):
        super().visit(node)

    def visit_Assignment(self, node):
        ex = GetIDs()
        ex.visit(node.lvalue)
        self.modified += ex.ids

def find_cycles_2(translation_seq, root, is_function=True):
    def is_function_pointer(defi):
        if type(defi) == c_ast.Typedef and type(defi.type) == c_ast.PtrDecl and type(defi.type.type) == c_ast.FuncDecl:
            return True
        return False
    
    graph = {}
    for node in translation_seq:
        if node not in graph:
            graph[node] = []
        else:
            continue
        for neighbor in translation_seq[node].dependent:
            if not is_function:
                if translation_seq[neighbor].hint != "special_types":
                    continue
                if is_function_pointer(root[neighbor]._definition):
                    continue
            else:
                if translation_seq[neighbor].hint != "functions":
                    continue
            graph[node].append(neighbor)


    def dfs_first_pass(node, visited, stack):
        visited.add(node)
        for neighbor in graph.get(node, []):
            if neighbor not in visited:
                dfs_first_pass(neighbor, visited, stack)
        stack.append(node)

    def dfs_second_pass(node, visited, component, transposed):
        visited.add(node)
        component.append(node)
        for neighbor in transposed.get(node, []):
            if neighbor not in visited:
                dfs_second_pass(neighbor, visited, component, transposed)

    # Step 1: Perform DFS and store vertices by finish time
    visited = set()
    stack = []
    for vertex in graph:
        if vertex not in visited:
            dfs_first_pass(vertex, visited, stack)

    # Step 2: Create transposed graph
    transposed = {}
    for vertex in graph:
        for neighbor in graph[vertex]:
            if neighbor not in transposed:
                transposed[neighbor] = []
            transposed[neighbor].append(vertex)

    # Step 3: Perform DFS on transposed graph in reverse finish time order
    visited = set()
    sccs = []
    while stack:
        node = stack.pop()
        if node not in visited:
            component = []
            dfs_second_pass(node, visited, component, transposed)
            if len(component) > 1:
                sccs.append(component)

    return sccs

def find_cycles(translation_seq, root, is_function=True):
    def is_function_pointer(defi):
        if type(defi) == c_ast.Typedef and type(defi.type) == c_ast.PtrDecl and type(defi.type.type) == c_ast.FuncDecl:
            return True
        return False

    cycles = []
    visited = {v: False for v in translation_seq}

    rec_stack = {v: False for v in translation_seq}
    path = []

    def dfs(vertex):
        visited[vertex] = True
        rec_stack[vertex] = True
        path.append(vertex)
        # Visit all neighbors
        for neighbor in translation_seq[vertex].dependent:
            if not is_function:
                if translation_seq[neighbor].hint != "special_types":
                    continue
                if is_function_pointer(root[neighbor]._definition):
                    continue
            else:
                if translation_seq[neighbor].hint != "functions":
                    continue
            if not visited[neighbor]:
                dfs(neighbor)
            elif rec_stack[neighbor]:
                # Cycle found
                visited[neighbor] = True
                cycle = []
                for i in range(len(path) - 1, -1, -1):
                    cycle.append(path[i])
                    if path[i] == neighbor:
                        break
                cycles.append(cycle[::-1])  # Reverse to get correct order
        path.pop()
        rec_stack[vertex] = False
    # Run DFS for each unvisited vertex
    for vertex in translation_seq:
        if not is_function:
            if translation_seq[vertex].hint != "special_types":
                continue
            if is_function_pointer(root[vertex]._definition):
                continue
        else:
            if translation_seq[vertex].hint != "functions":
                continue
        if not visited[vertex]:
            dfs(vertex)
    return cycles


def remove_subsets(lists):
    sets = [set(lst) for lst in lists]
    keep = set(range(len(lists)))
    for i in range(len(sets)):
        for j in range(len(sets)):
            if i != j and sets[i].issubset(sets[j]) and len(sets[i]) < len(sets[j]):
                keep.discard(i)
    return [lists[i] for i in sorted(keep)]

def merge_intersecting_lists(lists):
    if not lists:
        return []

    # Create a graph where nodes are lists and edges connect lists with common elements
    n = len(lists)
    graph = [[] for _ in range(n)]

    # Build the graph: connect lists that share at least one element
    for i in range(n):
        for j in range(i + 1, n):
            if any(x in lists[j] for x in lists[i]):
                graph[i].append(j)
                graph[j].append(i)

    # Find connected components using DFS
    def dfs(node, component):
        if node in visited:
            return
        visited.add(node)
        component.append(node)
        for neighbor in graph[node]:
            dfs(neighbor, component)

    # Find all connected components
    visited = set()
    components = []
    for i in range(n):
        if i not in visited:
            current_component = []
            dfs(i, current_component)
            components.append(current_component)

    # Merge lists in each component
    result = []
    for component in components:
        merged = set()
        for idx in component:
            merged.update(lists[idx])
        result.append(list(merged))

    return result

def solve_circular_dependencies(root, translation_seq):
    func_cycles = find_cycles_2(translation_seq, root, True)
    special_cycles = find_cycles_2(translation_seq, root, False)

    func_cycles = merge_intersecting_lists(func_cycles)
    idx = 1
    for cycle in func_cycles:
        unit = TranslationUnit()
        unit.key = ",".join(sorted(cycle))
        unit.file = f"super_function_unit{idx}.rs"
        idx += 1
        for c in cycle:
            #print(translation_seq[c].file)
            item = translation_seq.pop(c, None)
            if item:
                item.file = unit.file
                unit.cyclic_merged_items.append(item)
        unit.is_cyclic_merged = True
        unit.hint = "merged_functions"
        translation_seq[unit.key] = unit

        scycle = set(cycle)
        for key in translation_seq:
            if not translation_seq[key].is_cyclic_merged:
                sdepend = set(translation_seq[key].dependent)
                has_intersection = bool(sdepend & scycle)
                if has_intersection:
                    translation_seq[key].dependent = list(sdepend - scycle)
                    translation_seq[key].dependent.append(unit.key)
                translation_seq[key].dependent = list(filter(lambda x: x is not None, translation_seq[key].dependent))
            else:
                for inner in translation_seq[key].cyclic_merged_items:
                    sdepend = set(inner.dependent)
                    has_intersection = bool(sdepend & scycle)
                    if has_intersection:
                        inner.dependent = list(sdepend - scycle)
                        inner.dependent.append(unit.key)
                    translation_seq[key].dependent = list(filter(lambda x: x is not None, translation_seq[key].dependent))


    special_cycles = merge_intersecting_lists(special_cycles)
    idx = 0
    for cycle in special_cycles:
        if '_lil_env_t' in cycle:
            cycle.append('lil_env_t')
            cycle.append('lil_func_t')
        unit = TranslationUnit()
        unit.key = ",".join(sorted(cycle))
        unit.file = f"super_special_unit{idx}.rs"
        idx += 1
        for c in cycle:
            #print(translation_seq[c].file)
            item = translation_seq.pop(c, None)
            if item:
                item.file = unit.file
                unit.cyclic_merged_items.append(item)
        unit.is_cyclic_merged = True
        unit.hint = "merged_specials"
        translation_seq[unit.key] = unit

        scycle = set(cycle)
        for key in translation_seq:
            if not translation_seq[key].is_cyclic_merged:
                sdepend = set(translation_seq[key].dependent)
                has_intersection = bool(sdepend & scycle)
                if has_intersection:
                    translation_seq[key].dependent = list(sdepend - scycle)
                    translation_seq[key].dependent.append(unit.key)
                translation_seq[key].dependent = list(filter(lambda x: x is not None, translation_seq[key].dependent))
            else:
                for inner in translation_seq[key].cyclic_merged_items:
                    sdepend = set(inner.dependent)
                    has_intersection = bool(sdepend & scycle)
                    if has_intersection:
                        inner.dependent = list(sdepend - scycle)
                        inner.dependent.append(unit.key)
                    translation_seq[key].dependent = list(filter(lambda x: x is not None, translation_seq[key].dependent))

def generate_lifetime_hints(root, translation_seq):
    for key, unit in translation_seq.items():
        if unit.hint == "functions":
            if key.startswith("helper_"):
                for p in root[key]._params:
                    if p.name.endswith("_ref"):
                        ex = GetIdentifier()
                        ex.visit(p)
                        unit.lifetime_hint.append(p.name + " is a mutable refrence to " + " ".join(ex.ids))
            else:
                ex = ModifiedValues()
                ex.visit(root[key]._definition)

def internal_decompose(info, enabled, affected_func):
    root = {}
    typedefdp = {}
    for spt in info.special_types:
        root[spt._names[0]] = spt

    for g in info.global_variables:
        if g._name in root:
            g._name += "_global"
        root[g._name] = g

    for func in info.functions:
        if func._name in root:
            func._name += "_func"
        root[func._name] = func

    for n in info.special_names:
        if n._name in root:
            n._name += "_special"
        root[n._name] = n
        typedefdp[n._name] = []

    ### Special Types ###
    stdp = {}
    for spt in info.special_types:
        key = spt._names[0]
        stdp[key] = []

        if type(spt._definition) == c_ast.Typedef and type(spt._definition.type) == c_ast.FuncDecl:
            if spt._definition.type.args:
                for i in spt._definition.type.args.params:
                    for sp in info.special_types:
                        if sp._names[0] and sp._names[0] in generate(i):
                            stdp[key].append(sp._names[0])
                    for sp in info.special_names:
                        if sp._name in generate(i):
                            stdp[key].append(sp._name)

        if spt._inner:
            for inn in spt._inner.global_variables:
                for sp in info.special_types:
                    if sp._names[0] and sp._names[0] in inn._type:
                        if not(key == "binn_struct" and sp._names[0] == "binn") and not(key == "_lil_env_t" and sp._names[0] == "lil_env_t"):
                            # print(key, sp._names[0])
                            stdp[key].append(sp._names[0])
                for sp in info.special_names:
                    if sp._name in inn._type:
                        stdp[key].append(sp._name)
            for inn in spt._inner.special_types:
                for sp in info.special_types:
                    if sp._names[0] == inn._names[0]:
                        stdp[key].append(sp._names[0])
                for sp in info.special_names:
                    if sp._name == inn._names[0]:
                        stdp[key].append(sp._name)

    for k in stdp:
        stdp[k] = list(set(stdp[k]))

    ### Functions ###
    fdp = {}
    for func in info.functions:
        key = func._name
        fdp[key] = []
        
        # Check return type
        ret = func._definition.decl.type.type
        while ret and hasattr(ret, 'type'):
            ret = ret.type
        ret = generate(ret)
        for sp in info.special_types:
            if sp._names[0] and sp._names[0] in ret.split():
                fdp[key].append(sp._names[0])

        if func._inner:
            for inn in func._inner.global_variables:
                for sp in info.special_types:
                    if sp._names[0] and inn._type and sp._names[0] in inn._type:
                        fdp[key].append(sp._names[0])
                for sp in info.special_names:
                    if inn._type and sp._name in inn._type:
                        fdp[key].append(sp._name)
                if inn._type == None:
                    fdp[key].append(inn._name)
        for cal in list(set(func._calle)):
            for f in info.functions:
                if cal == f._name:
                    fdp[key].append(f._name)
    for k in fdp:
        fdp[k] = list(set(fdp[k]))

    ### Global variables ###
    gbdp = {}
    for gb in info.global_variables:
        key = gb._name
        gbdp[key] = []

        if gb._definition[0].init and type(gb._definition[0].init) == c_ast.InitList:
            idx = HasID()
            idx.visit(gb._definition[0].init)
            for id in idx.ids:
                for func in info.functions:
                    if id == func._name:
                        gbdp[key].append(id)

        for sp in info.special_types:
            if sp._names[0] in gb._type.split():
                gbdp[key].append(sp._names[0])
        for sp in info.special_names:
            if sp._name in gb._type.split():
                gbdp[key].append(sp._name)

    translation_seq = {}

    keys = sorted(typedefdp, key=lambda k: len(typedefdp[k]))
    for k in keys:
        tr = TranslationUnit()
        tr.source_code = generate(root[k]._definition)
        tr.section = "src"
        tr.file = "types.rs"
        tr.hint = "typedef"
        tr.dependent = typedefdp[k]
        translation_seq[k] = tr

    keys = sorted(stdp, key=lambda k: len(stdp[k]))
    for k in keys:
        tr = TranslationUnit()
        tr.source_code = generate(root[k]._definition)
        tr.section = "src"
        tr.file = f"{k}.rs"
        tr.hint = "special_types"
        tr.dependent = stdp[k]
        tr.type = root[k]._type
        translation_seq[k] = tr

    keys = sorted(gbdp, key=lambda k: len(gbdp[k]))
    for k in keys:
        if type(root[k]) != Variable:
            continue

        tr = TranslationUnit()
        tr.source_code = generate(root[k]._definition[0]) if type(root[k]._definition) == list else generate(root[k]._definition)
        tr.section = "src"
        tr.file = "globals.rs"
        tr.hint = "global_variables"
        tr.dependent = gbdp[k]
        tr.type = root[k]._type
        translation_seq[k] = tr
    # trace inside globals
    for k in keys:
        if type(root[k]) != Variable:
            continue
        for kk in keys:
            if type(root[k]) != Variable:
                continue
            if kk == k:
                continue
            if bool(re.search(rf'\b{kk}\b', translation_seq[k].source_code)):
                translation_seq[k].dependent.append(kk)

    keys = sorted(fdp, key=lambda k: len(fdp[k]))
    for k in keys:
        tr = TranslationUnit()
        func = next((f for f in info.functions if f._name == k), None)
        tr.source_code = generate(root[k]._definition)
        tr.section = "src"
        tr.file = f"{root[k]._path}.rs"
        tr.key = k
        tr.hint = "functions"
        tr.dependent = fdp[k]
        tr.header = generate(root[k]._header)
        tr.params = [generate(param) for param in root[k]._params]
        for aff in affected_func:
            if aff in k:
                tr.is_pointer_refactored=True

        if func._inner:
            tr.global_variables = [
                g._name for g in func._inner.global_variables if g._name]
        if func._calle:
            tr.calle = list(set(func._calle))
        if func._calle_c:
            tr.calle_c=list(set(func._calle_c))
        translation_seq[k] = tr

    for k in keys:
        api = generate(root[k]._definition.decl.type)
        for key in translation_seq:
            if key == k:
                continue
            if bool(re.search(rf'\b{key}\b', api)):
                translation_seq[k].dependent.append(key)

    for key in translation_seq:
        dp = list(set(translation_seq[key].dependent))
        if key in dp:
            dp.remove(key)
        translation_seq[key].dependent = dp

    ffi_detection(root, translation_seq)
    generate_lifetime_hints(root, translation_seq)
    if enabled:
        translation_seq = dict(sorted(translation_seq.items(), key=lambda x: len(x[1].dependent)))
        for item in translation_seq:
            translation_seq[item].dependent = sorted(translation_seq[item].dependent)
        solve_circular_dependencies(root, translation_seq)

    def custom_key_for_sorting_keys(key_val):
        key, val = key_val
        if translation_seq[key].is_cyclic_merged:
            length = 0
            for i in translation_seq[key].cyclic_merged_items:
                length += len(i.dependent)
            return length
        else:
            return len(translation_seq[key].dependent)

    translation_seq = dict(sorted(translation_seq.items(), key=custom_key_for_sorting_keys))
    seq = topological_sort(translation_seq)
    sorted_map = {key: translation_seq[key] for key in seq if key in translation_seq}
    translation_seq = sorted_map

    ## TODO: needs to investigate why we have both `mi_submap_t_special` and `mi_submap_t` in mimalloc
    translation_seq.pop("mi_submap_t_special", None)
    translation_seq.pop("mi_bchunkmap_t_special", None)

    update_example_usage(translation_seq)

    return root, translation_seq


def decompose_stage(info, tests, examples, affected_func=[], enabled=True):
    root, translation_seq = internal_decompose(info, enabled, affected_func)

    if len(tests) != 0:
        for t_name, test in tests.items():
            test_root, test_translation_seq = internal_decompose(test, enabled, affected_func)
            for unit_name, unit in test_translation_seq.items():
                origin = unit_name
                if unit_name == "main":
                    unit_name += Path(t_name).stem

                if unit_name not in translation_seq:
                    unit.section = "tests"
                    unit.file = Path(t_name).stem
                    root[unit_name] = test_root[origin]
                    translation_seq[unit_name] = unit

    if len(examples) != 0:
        for e_name, example in examples.items():
            example_root, example_translation_seq = internal_decompose(example, enabled, affected_func)
            for unit_name, unit in example_translation_seq.items():
                origin = unit_name
                if unit_name == "main":
                    unit_name += Path(e_name).stem

                if unit_name not in translation_seq:
                    unit.section = "examples"
                    unit.file = Path(e_name).stem
                    root[unit_name] = example_root[origin]
                    translation_seq[unit_name] = unit

    return root, translation_seq
