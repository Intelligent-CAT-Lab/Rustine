from .llm_config import get_llm_client, get_llm_config
import re
import subprocess
import logging
from haystack import Pipeline, Document
from haystack.utils import Secret
from haystack.document_stores.in_memory import InMemoryDocumentStore
from haystack.components.retrievers.in_memory import InMemoryBM25Retriever
from haystack.components.generators.chat import OpenAIChatGenerator
#from haystack.components.generators import OpenAIGenerator
from haystack.components.builders.prompt_builder import PromptBuilder
import os
from tree_sitter import Language, Parser
import tree_sitter_rust
from pathlib import Path
import glob
from decompose import to_snake_case, dump_translation_seq
import toml 
import json 
import time
import random
from transformers import AutoModel, AutoTokenizer
import torch
from sklearn.metrics.pairwise import cosine_similarity
import jsonlines

# ===== New Statistics Class =====
class LLMStatistics:
    def __init__(self):
        self.fragment_stats = {}  # {fragment_name: {'prompts': 0, 'success': 0, 'failure': 0}}
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_prompts = 0
        self.total_success = 0
        self.total_failure = 0
        
    def init_fragment(self, fragment_name):
        """Initialize fragment statistics"""
        if fragment_name not in self.fragment_stats:
            self.fragment_stats[fragment_name] = {
                'prompts': 0,
                'success': 0,
                'failure': 0,
                'input_tokens': 0,
                'output_tokens': 0
            }
    
    def record_prompt(self, fragment_name, success, input_tokens=0, output_tokens=0):
        """Record a prompt call"""
        self.init_fragment(fragment_name)
        
        # Update fragment statistics
        self.fragment_stats[fragment_name]['prompts'] += 1
        self.fragment_stats[fragment_name]['input_tokens'] += input_tokens
        self.fragment_stats[fragment_name]['output_tokens'] += output_tokens
        
        if success:
            self.fragment_stats[fragment_name]['success'] += 1
            self.total_success += 1
        else:
            self.fragment_stats[fragment_name]['failure'] += 1
            self.total_failure += 1
        
        # Update overall statistics
        self.total_prompts += 1
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens
    
    def print_fragment_stats(self, fragment_name):
        """Print statistics for a single fragment"""
        if fragment_name in self.fragment_stats:
            stats = self.fragment_stats[fragment_name]
            from datetime import datetime
            current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"Fragment [{fragment_name}] completed at: {current_time}")
            print(f"\n=== Fragment [{fragment_name}] Statistics ===")
            print(f"Total Prompts: {stats['prompts']}")
            print(f"Successful: {stats['success']}")
            print(f"Failed: {stats['failure']}")
            print(f"Success Rate: {stats['success']/stats['prompts']*100:.1f}%" if stats['prompts'] > 0 else "Success Rate: 0%")
            print(f"Input Tokens: {stats['input_tokens']:,}")
            print(f"Output Tokens: {stats['output_tokens']:,}")
            print(f"Total Tokens: {stats['input_tokens'] + stats['output_tokens']:,}")
    
    def print_total_stats(self):
        """Print overall statistics"""
        print(f"\n" + "="*50)
        print(f"=== Overall Statistics ===")
        print(f"Total Fragments Processed: {len(self.fragment_stats)}")
        print(f"Total Prompts: {self.total_prompts}")
        print(f"Total Successful: {self.total_success}")
        print(f"Total Failed: {self.total_failure}")
        print(f"Overall Success Rate: {self.total_success/self.total_prompts*100:.1f}%" if self.total_prompts > 0 else "Overall Success Rate: 0%")
        print(f"Total Input Tokens: {self.total_input_tokens:,}")
        print(f"Total Output Tokens: {self.total_output_tokens:,}")
        print(f"Total Tokens: {self.total_input_tokens + self.total_output_tokens:,}")
        print(f"Average Prompts per Fragment: {self.total_prompts/len(self.fragment_stats):.1f}" if self.fragment_stats else "Average Prompts per Fragment: 0")
        print("="*50)
        if self.fragment_stats:
            frag, data = max(self.fragment_stats.items(), key=lambda item: item[1]["prompts"])
            print(f"Most Prompts in a Fragment: '{frag}' with {data['prompts']} prompts")

        print("=" * 50)

# Create global statistics object
llm_stats = LLMStatistics()

def extract_token_usage(response):
    """Extract token usage information from API response"""
    input_tokens = 0
    output_tokens = 0
    
    try:
        if hasattr(response, 'usage') and response.usage:
            input_tokens = getattr(response.usage, 'prompt_tokens', 0)
            output_tokens = getattr(response.usage, 'completion_tokens', 0)
    except Exception as e:
        print(f"Error extracting token usage information: {e}")
    
    return input_tokens, output_tokens

def print_final_statistics():
    """Print final overall statistics - call this at the end of translation process"""
    print("\n" + "="*60)
    print("=== FINAL TRANSLATION STATISTICS ===")
    llm_stats.print_total_stats()
    print("="*60)

def update_translation_seq_token_stats(translation_seq: dict) -> None:
    if not translation_seq:
        return
    for unit_name, unit in translation_seq.items():
        stats = llm_stats.fragment_stats.get(unit_name)
        if stats:
            unit.input_tokens = stats.get("input_tokens", 0)
            unit.output_tokens = stats.get("output_tokens", 0)
        elif unit.translated_code:
            # Preserve token stats loaded from translation.json when reloading.
            continue
        else:
            unit.input_tokens = 0
            unit.output_tokens = 0

# Initialize Tree-sitter for Rust language
parser = Parser()
rust_language = Language(tree_sitter_rust.language())
parser.language = rust_language 
rust_equivalents = {}

LONG_FUNCTION_LINE_THRESHOLD = 1000

def get_max_output_tokens(model_name: str) -> int:
    return get_llm_config().output_tokens_for(model_name)

def _count_source_lines(source: str) -> int:
    if not source:
        return 0
    return len(source.splitlines())

def should_use_r1_for_long_function(unit, threshold: int = LONG_FUNCTION_LINE_THRESHOLD) -> bool:
    if getattr(unit, "hint", None) != "functions":
        return False
    source_code = getattr(unit, "source_code", "") or ""
    return _count_source_lines(source_code) > threshold

# Global or class members for embedding model (initialize once)
# It's better to initialize these once, e.g., in main or passed down.
# For this example, assuming they are initialized and passed to translate_funcbody or accessible.
try:
    EMB_CHECKPOINT = "Salesforce/codet5p-110m-embedding"
    EMB_DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    EMB_TOKENIZER = AutoTokenizer.from_pretrained(EMB_CHECKPOINT, trust_remote_code=True)
    EMB_MODEL = AutoModel.from_pretrained(EMB_CHECKPOINT, trust_remote_code=True).to(EMB_DEVICE)
except Exception as e:
    print(f"Error initializing embedding model: {e}. ICL retrieval by embedding will not work.")
    EMB_TOKENIZER = None
    EMB_MODEL = None
    EMB_DEVICE = None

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
        self.type = None
        self.global_variables = []
        self.calle = []
        self.calle_c=[]
        self.key = None
        self.is_ffi = False
        self.example_usage = []
        self.input_tokens = 0
        self.output_tokens = 0

def extract_function_signature(code):
    """
    Extract only the top-level Rust function signatures from `code`.
    Each function body is replaced with `{ //omitted }`.
    Non-function code is discarded so the result is a list of simplified signatures.
    """
    import re

    code = (code or "").strip()
    if not code:
        return code

    fn_pattern = re.compile(
        r'(?:^|\n)'                         # line start
        r'((?:\s*(?:#\[.*?\]|///.*)\s*)*)'  # attributes/doc comments
        r'('
        r'\s*'
        r'(?:pub(?:\([^)]*\))?\s+)?'        # optional visibility (including pub(crate))
        r'(?:unsafe\s+)?'                   # optional unsafe
        r'(?:extern\s+"[^"]+"\s+)?'         # optional extern ABI, e.g. extern "C"
        r'(?:const\s+)?'                    # optional const
        r'(?:async\s+)?'                    # optional async
        r'fn\s+\w+'                         # function name
        r')'
        r'([^{;]*?)'                        # rest of signature (params/ret)
        r'(\{)',                            # opening brace
        re.MULTILINE | re.DOTALL,
    )

    def find_matching_brace(text: str, start_pos: int) -> int:
        """Return index of the matching closing brace for '{' at start_pos, or -1."""
        depth = 0
        i = start_pos
        in_string = False
        in_char = False
        in_line_comment = False
        in_block_comment = False
        escape_next = False

        while i < len(text):
            ch = text[i]

            if escape_next:
                escape_next = False
                i += 1
                continue

            # Comment handling
            if not in_string and not in_char:
                two = text[i:i + 2]
                if not in_block_comment and not in_line_comment and two == "//":
                    in_line_comment = True
                    i += 2
                    continue
                if not in_block_comment and not in_line_comment and two == "/*":
                    in_block_comment = True
                    i += 2
                    continue
                if in_line_comment and ch == "\n":
                    in_line_comment = False
                    i += 1
                    continue
                if in_block_comment and two == "*/":
                    in_block_comment = False
                    i += 2
                    continue

            if in_line_comment or in_block_comment:
                i += 1
                continue

            # String / char literals
            if ch == "\\":
                escape_next = True
            elif ch == '"' and not in_char:
                in_string = not in_string
            elif ch == "'" and not in_string:
                in_char = not in_char
            elif not in_string and not in_char:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return i

            i += 1

        return -1

    signatures: list[str] = []

    for match in fn_pattern.finditer(code):
        attrs = match.group(1) or ""
        sig_start = match.group(2)
        sig_rest = match.group(3)
        brace_pos = match.end() - 1

        close_pos = find_matching_brace(code, brace_pos)
        if close_pos == -1:
            continue

        signature = f"{attrs}{sig_start}{sig_rest}{{ //omitted }}"
        signatures.append(signature.strip())

    if not signatures:
        return code

    return "\n\n".join(signatures)

def fetch_man_page(function_name):
    """Fetch the man page of the given C function using subprocess."""
    result = subprocess.run(["man", "3", function_name], capture_output=True, text=True)
    if result.returncode != 0:
        return f"Man page for {function_name} not found."
    
    return result.stdout  # Return the manual page content

def split_man_page_into_segments(man_page_content, segment_token_len=300):
    segments = []
    for i in range(0, len(man_page_content), segment_token_len):
        segment_text = man_page_content[i:i+segment_token_len]
        segments.append(segment_text)
    return segments

def c_function_rag(function_name):
    man_page_content = fetch_man_page(function_name)
    segments = split_man_page_into_segments(man_page_content, segment_token_len=450)
    documents = [Document(content=seg) for seg in segments]
    document_store = InMemoryDocumentStore()
    document_store.write_documents(documents)

    # Build a RAG pipeline
    prompt_template = """
    Given these documents, answer the question. If the answer is not present in the documents, answer with "not available".
    Documents:
    {% for doc in documents %}
        {{ doc.content }}
    {% endfor %}
    Question: {{question}}
    Answer:
    """

    retriever = InMemoryBM25Retriever(document_store=document_store)
    prompt_builder = PromptBuilder(template=prompt_template)
    config = get_llm_config()
    config.require_api_key()
    llm = OpenAIChatGenerator(
        api_key=Secret.from_token(config.api_key),
        api_base_url=config.base_url,
        model=config.model,
        generation_kwargs={"max_completion_tokens": config.output_tokens_for(config.model)},
    )
    rag_pipeline = Pipeline()
    rag_pipeline.add_component("retriever", retriever)
    rag_pipeline.add_component("prompt_builder", prompt_builder)
    rag_pipeline.add_component("llm", llm)
    rag_pipeline.connect("retriever", "prompt_builder.documents")
    rag_pipeline.connect("prompt_builder", "llm")

    # Ask a question
    question = f"Please only provide me with the simple description and synopsis of the function: {function_name}"
    
    try:
        results = rag_pipeline.run(
            {
                "retriever": {"query": question},
                "prompt_builder": {"question": question},
            }
        )
        return results["llm"]["replies"]
    except Exception as e:
        print(f"Error during RAG pipeline run: {e}")
        return "not available"
from typing import Optional 
def get_crate_and_version_from_llm(crate_name: str) -> Optional[str]:
    """
    Ask an LLM for the correct Rust crate name (if the given one is off)
    plus a recommended stable version.

    Return examples:
        'rand = "0.8.5"'
        'serde = "1.0.197"'
        'not available'   -> function returns None
    """

    prompt = f"""
    You are a Rust crate expert.
    The crate name I currently have is: `{crate_name}` (it may be misspelled or outdated).
    1. If the crate truly does not exist on crates.io, reply exactly: not available
    2. Otherwise, reply with the *correct* crate name and a stable version in the form:
       crate_name = "version"
       Do **not** add explanations, code fences, or extra text.
    """

    try:
        response = get_llm_client().chat.completions.create(
            model=get_llm_config().model,
            max_completion_tokens=get_max_output_tokens(get_llm_config().model),
            messages=[
                {"role": "system", "content": "You are an expert on Rust crates and versions."},
                {"role": "user",   "content": prompt.strip()},
            ],
            temperature=0.0,
        )

        # Extract token usage information
        input_tokens, output_tokens = extract_token_usage(response)
        
        # Record successful prompt call for crate lookup
        llm_stats.record_prompt("crate_lookup", True, input_tokens, output_tokens)
        print(f"[CRATE_LOOKUP] Successful - Input: {input_tokens} tokens, Output: {output_tokens} tokens")

        content = response.choices[0].message.content.strip()

        if content.lower() == "not available":
            return None

        # Expect: some_crate = "x.y.z"
        pattern = re.compile(r'^([A-Za-z0-9_\-]+)\s*=\s*"(\d+\.\d+(?:\.\d+)?)"$')
        if pattern.match(content):
            return content    # already in desired format
        else:
            # Fallback: try to salvage crate and version if LLM slipped a bit
            fallback = re.search(r'([A-Za-z0-9_\-]+)\s*=\s*"(\d+\.\d+(?:\.\d+)?)"', content)
            if fallback:
                return f'{fallback.group(1)} = "{fallback.group(2)}"'
            return None
            
    except Exception as e:
        # Record failed prompt call for crate lookup
        llm_stats.record_prompt("crate_lookup", False, 0, 0)
        print(f"[CRATE_LOOKUP] Failed: {e}")
        return None

def parse_unresolved_imports(error_output: str) -> set:
    """
    Parse cargo-check stderr to find crates with unresolved imports.
    Return a set of crate names that appear as 'unresolved import' or E0433 errors with 'use' statements.
    """
    # Pattern for "unresolved import" errors
    pattern1 = re.compile(r"unresolved import\s+`([^`]+)`")
    found1 = pattern1.findall(error_output)
    
    # Pattern for E0433 "failed to resolve" errors that contain 'use' statements (multiline)
    # This looks for E0433 errors and then checks if proper 'use' statements appear in the error context
    pattern2 = re.compile(r"error\[E0433\]:[^`]*?`([^`]+)`.*?(?=error\[|$)", re.DOTALL)
    found2 = []
    use_statement_pattern = re.compile(r'\buse\s+(?:std::|crate::|super::|self::)?[a-zA-Z_][a-zA-Z0-9_]*(?:::[a-zA-Z_][a-zA-Z0-9_]*)*(?:::\*|::\{[^}]*\})*\s*;')
    for match in pattern2.finditer(error_output):
        error_block = match.group(0)
        crate_name = match.group(1)
        # Check if the error block contains a proper use statement pattern
        if use_statement_pattern.search(error_block):
            found2.append(crate_name)
    
    # Combine both patterns
    all_found = found1 + found2
    return set(all_found)

def add_dependency_to_cargo_toml(cargo_toml_path: str, crate_hint: str) -> Optional[str]:

    suggestion = get_crate_and_version_from_llm(crate_hint)
    if suggestion is None:
        print(f"[INFO] LLM says '{crate_hint}' is not available; nothing to add.")
        return None


    m = re.match(r'^([A-Za-z0-9_\-]+)\s*=\s*"(\d+\.\d+(?:\.\d+)?)"$', suggestion)
    if not m:
        print(f"[WARNING] Unexpected LLM output: {suggestion!r}")
        return None

    crate_name, version = m.group(1), m.group(2)

    if not os.path.exists(cargo_toml_path):
        print(f"[WARNING] {cargo_toml_path} not found. Cannot add dependency.")
        return None

    with open(cargo_toml_path, "r", encoding="utf-8") as f:
        data = toml.load(f)

    deps = data.setdefault("dependencies", {})

    if crate_name in deps:
        print(f"[INFO] Dependency '{crate_name}' already exists; skipping insert.")
    else:
        deps[crate_name] = version
        with open(cargo_toml_path, "w", encoding="utf-8") as f:
            toml.dump(data, f)
        print(f"[INFO] Added dependency: {crate_name} = \"{version}\"")

    return f'{crate_name} = "{version}"'

def collect_dependency_snippets(
    name: str,
    translation_seq: dict,
    buff: list[str],
    seen: set[str],
):

    if name in seen or name not in translation_seq:
        return

    dep_unit = translation_seq[name]
    dep_code = dep_unit.translated_code
    if not dep_code:             
        return

    if getattr(dep_unit, "hint", "") in ["functions", "merged_functions"]:
        snippet = extract_function_signature(dep_code)
    else:
        snippet = dep_code

    buff.append(f"\n[Dependency: {name}]\n{snippet}\n")
    seen.add(name)


    src = dep_unit.source_code or ""
    if "typedef" in src and getattr(dep_unit, "dependent", None):
        for sub in dep_unit.dependent:
            collect_dependency_snippets(sub, translation_seq, buff, seen)

def fix_translation(unit_name, translation_seq, errors, rust_path, if_r1=False, max_retries=3, icl_example=None):
    """
    Fix translation by sending the prompt to an LLM. If there are errors in the response (like connection errors),
    retry a few times before giving up.
    """

    # First, check if we have unresolved import errors
    unresolved_imports = parse_unresolved_imports(errors)
    if unresolved_imports:
        print(f"[{unit_name}] Detected unresolved imports in fix_translation: {unresolved_imports}")
        # Try to fix dependencies first
        fix_missing_dependencies(rust_path, errors, unresolved_imports, translation_seq[unit_name])
        # Note: The caller should re-run cargo check after this function returns

    config = get_llm_config()
    model = config.model
    if if_r1 or not hasattr(translation_seq[unit_name], 'is_cyclic_merged'):
        model = config.reasoning_model
    unit_obj = translation_seq[unit_name]
    example_usage_snippets = (
        format_example_usage_prompt(unit_obj, translation_seq)
        if getattr(unit_obj, "hint", None) != "functions"
        else ""
    )

    # Prepare the snippet of code to be fixed
    # Keep use statements together with the code snippet
    snippet_to_fix_full = translation_seq[unit_name].translated_code

    numbered_snippet_string = None
    # Try to find the snippet in files to get line numbers
    for file_path_loop in get_all_rs_files(rust_path):
        content = read_file_content_helper(file_path_loop)
        if snippet_to_fix_full in content:
            idx = content.find(snippet_to_fix_full)
            snippet_start_line = content.count('\n', 0, idx) + 1
            snippet_lines = snippet_to_fix_full.splitlines()
            numbered_lines = [f"{i + snippet_start_line -1}: {line_text}" for i, line_text in enumerate(snippet_lines, start=1)]
            numbered_snippet_string = "\n".join(numbered_lines)
            break
    
    if numbered_snippet_string is None: # Fallback if not found in files or if logic fails
        numbered_snippet_string = snippet_to_fix_full # Use full snippet if line numbering from file fails

    prompt_core_problem = f"""
[Rust Code Being Fixed]
{numbered_snippet_string}

[Current Error Message]
{errors}
"""

    if icl_example:
        prompt_core_problem += f"""

Here is a similar example from our knowledge base that might help:
[Similar Erroneous Code Example from Knowledge Base]
{icl_example.get("icl errorneous code", "N/A")}

[Error in Knowledge Base Example]
{icl_example.get("icl error", "N/A")}

[Suggested Fix for Knowledge Base Example]
{icl_example.get("icl output", "N/A")}

Please learn from this example to fix the [Rust Code Being Fixed] above.
"""

    # Construct the full prompt based on function type
    if translation_seq[unit_name].hint == "functions":
        prompt = f"""Fix the following error in the Rust function definition. Ensure that you address the listed errors and adhere to Rust's best practices. Please think step by step.
If the error message indicates that "the name [name] is defined multiple times", it means that [name] is already defined in the code. Please remove the duplicate definition in your fix.
The X11 library is already linked, so you don't need to translate the X11 library related code or import the library.
Hint: If you think some function is in the X11 library but the error message indicates that it is not found, please check the function name and the library name. The library is already binded, no need to redefine it. No need to use extern C either.
Hint: Use Option::None instead of None when appropriate for Rust's Option type.
Hint: If the dependency mentions a global variable, **please use it without redefining one**.
{prompt_core_problem}
"""
        # (Keep existing logic for adding dependencies, source code, FFI hints)
        if getattr(translation_seq[unit_name], "dependent", None):
            prompt += (
                "\nThis code snippet has the following dependencies; they are already translated. "
                "Important: **Do not regenerate the dependencies or create placeholders in your fix; "
                "you can only adjust your usage**. I will provide you with the translated code for "
                "the dependencies—please ensure that your usage is consistent with the previously "
                "translated code.\n"
            )
            seen: set[str] = set()
            buff: list[str] = []
            for dep in translation_seq[unit_name].dependent:
                collect_dependency_snippets(dep, translation_seq, buff, seen)
            prompt += "".join(buff)
        # Only add original C code if this is not a cyclic merged unit
        if not (hasattr(translation_seq[unit_name], 'is_cyclic_merged') and translation_seq[unit_name].is_cyclic_merged):
            prompt += f"""
The code snippet is translated from C to Rust. Sometimes the initial translation is not properly performed. Please make sure that your fixes are consistent with the original C code where applicable. The original C code is:
{translation_seq[unit_name].source_code}
"""
        
        if translation_seq[unit_name].is_ffi:
            prompt += """
In the binding ffi, 'None' is defined as 'pub const None: u32 = 0;'
If you want to use Rust's Option::None, please use 'std::option::Option::None;'
"""
        prompt += """
[Output Instruction]
Provide the **whole** **fixed** Rust code for the [Rust Code Being Fixed] enclosed in triple backticks (```rust ... ```) at the top of your answer.
Do not include any code for the dependencies if they were provided for context. Do not reimport libraries that are already managed or part of dependencies.
Focus only on fixing the provided [Rust Code Being Fixed].
"""

    else: # Non-function hints (structs, statics, etc.)
        # Check if error contains E0277 and add ICL example
        icl_hint = ""
        if "E0277" in errors and "cannot be sent between threads safely" in errors:
            # Read ICL examples from file
            try:
                import json
                with open('icl.jsonl', 'r', encoding='utf-8') as f:
                    for line in f:
                        if line.strip():
                            example = json.loads(line.strip())
                            if example['error number'] == 'E0277':
                                icl_hint = f"""

Here's an example to reference:

**Error Pattern:**
```rust
{example['icl errorneous code']}
```

**Error:** {example['icl error']}

**Fix Pattern:**
```rust
{example['icl output']}
```

Apply this pattern to your specific types and struct names.
"""
                                break
            except (FileNotFoundError, json.JSONDecodeError, KeyError) as e:
                # If ICL file not found or parsing fails, continue without ICL hint
                pass
        prompt = f"""Fix the following error in the Rust {translation_seq[unit_name].type} definition. Ensure that you address the listed errors and adhere to Rust's best practices.
If the error message indicates that an element is missing in the array, translate every item in the array one by one. You can use comments to indicate how many elements are in each line to help you think. But please prioritize eliminating all the errors if you need to omit some items.
If the error message indicates that "error[E0252]: the name [name] is defined multiple times", it means that [name] is already defined or imported in the code. Please remove the duplicate definition or use statement in your fix. 
For 'static mut' variables, consider thread-safe alternatives like `Mutex` or `RwLock` with `lazy_static` or `once_cell` if appropriate, unless it's explicitly for FFI interaction where 'static mut' might be unavoidable.
The X11 library is already linked, so you don't need to translate related code or import it.
Hint: Use Option::None instead of None when appropriate for Rust's Option type.
Hint: **module `sys` is private for crate. Do not import it.**
Hint:** When necessary, use extern "C" for types you are not familiar with, such as ti_indicators. When you think its necessary, you should use extern C for extern variables starting with "extern". You can use pub static mut in this case if it's for FFI.**{icl_hint}
Hint: Never merge items in enum.
{prompt_core_problem}
"""
        if example_usage_snippets:
            prompt += example_usage_snippets
        # (Keep existing logic for adding dependencies, source code, FFI hints for non-functions)
        if hasattr(translation_seq[unit_name], 'dependent') and translation_seq[unit_name].dependent:
            prompt += "\nThis code snippet has the following dependencies; they are already translated. **Do not regenerate the dependencies or create placeholders in your fix, you can only change your usage. Do not reimport either.** I will provide you with the translated code for the dependencies, please ensure that your usage is consistent with the previously translated code.\n"
            for dep in translation_seq[unit_name].dependent:
                if dep in translation_seq:
                    dep_code = translation_seq[dep].translated_code
                    if dep_code:
                        if translation_seq[dep].hint in ["functions", "merged_functions"]:
                            dep_code = extract_function_signature(dep_code) # Assuming this helper exists
                        prompt += f"\n[Dependency: {dep}]\n{dep_code}\n"
        
        # Only add original C code if this is not a cyclic merged unit
        if not (hasattr(translation_seq[unit_name], 'is_cyclic_merged') and translation_seq[unit_name].is_cyclic_merged):
            prompt += f"""
The code snippet has been translated from C to Rust. However, the initial translation may sometimes be incorrect. Please ensure that your fixes preserve the functionality of the original C code.
{translation_seq[unit_name].source_code}
"""
        if translation_seq[unit_name].is_ffi:
            prompt += """
In the binding ffi, 'None' is defined as 'pub const None: u32 = 0;'
If you want to use Rust's Option::None, please use 'std::option::Option::None;'
"""
        prompt += """
[Output Instruction]
Provide the whole **fixed** Rust code for the [Rust Code Being Fixed] enclosed in triple backticks (```rust ... ```) at the top of your answer.
Focus only on fixing the provided [Rust Code Being Fixed].
"""

    print(f"[{model}] Fix Prompt (unit: {unit_name}):")
    # print(prompt) # Can be very verbose, print selectively or a summary

    # Function to handle API request and retry logic with statistics tracking
    def get_model_response(model_name_local, current_prompt, retries=max_retries):
        attempt = 0
        while attempt < retries:
            try:
                response = get_llm_client().chat.completions.create(
                    model=model_name_local,
                    messages=[{"role": "user", "content": current_prompt}],
                    max_completion_tokens=get_max_output_tokens(model_name_local),
                    temperature=0.1,
                )
                
                # Extract token usage information
                input_tokens, output_tokens = extract_token_usage(response)
                print(111)
                print(response)
                
                # Record successful prompt call for fix attempt
                llm_stats.record_prompt(unit_name, True, input_tokens, output_tokens)
                print(f"[{unit_name}] Fix successful - Input: {input_tokens} tokens, Output: {output_tokens} tokens")
                
                return response
            except Exception as ex_api: # Renamed 'e' to 'ex_api'
                # Record failed prompt call for fix attempt
                llm_stats.record_prompt(unit_name, False, 0, 0)
                
                attempt += 1
                print(f"[{model_name_local}] Attempt {attempt}/{retries} failed: {ex_api}")
                if attempt == retries:
                    print(f"[{model_name_local}] Max retries reached for {unit_name}, skipping...")
                    return None
                time.sleep(random.uniform(1, 3))
        return None # Should not be reached if loop logic is correct
    print(prompt)
    llm_response = get_model_response(model, prompt)

    if llm_response and llm_response.choices:
        llm_content = llm_response.choices[0].message.content
        # Assuming extract_rust_code helper exists and works
        fixed_rust_code = extract_rust_code(llm_content)
        if fixed_rust_code:
            return fixed_rust_code.strip() # Return cleaned code
        else:
            print(f"[{unit_name}] Could not extract Rust code from LLM fix response.")
            return None
    else:
        print(f"[{unit_name}] No valid response from LLM for fix.")
        return None # Return None if LLM call failed or gave empty/bad response

def extract_rust_code(content: str) -> str:
    """
    Extract Rust code enclosed by triple backticks (```...```).
    If no triple backtick block is found, return the entire string or a fallback value.
    Args:
        content (str): The raw LLM response text.
    Returns:
        str: Rust code snippet extracted from within triple backticks or a fallback string.
    """
    # Regex pattern to match the triple backticks, optionally including 'rust'.
    pattern = re.compile(r'```(?:rust)?(.*?)```', re.DOTALL)
    match = pattern.search(content)
    if match:
        # Return the text inside the triple backticks, stripping any extra whitespace.
        return match.group(1).strip()
    # If no triple-backtick block is found, fall back to the entire content or another fallback.
    return content.strip()

def get_line_numbers_for_function(func_name, source_code):
    """
    Get the line numbers where a specific function is called in the source code.

    Args:
        func_name (str): The name of the function to search for.
        source_code (str): The source code as a string.

    Returns:
        list: A list of line numbers where the function is called.
    """
    line_numbers = []
    
    # Split the source code into lines
    lines = source_code.splitlines()
    
    # Iterate through the lines and check for occurrences of the function name
    for i, line in enumerate(lines, start=1):
        # Use regex to look for the function name followed by parentheses (indicating a function call)
        if re.search(rf'\b{re.escape(func_name)}\s*\(', line):
            line_numbers.append(i)

    return line_numbers

def generate_hint(unit, client, translation_seq):
    """
    Generate a detailed hint for translating a unit of code, including handling dependencies.

    Args:
        unit: The translation unit containing source code, hint, and dependencies.
        client: The LLM client instance.

    Returns:
        str: The generated hint for the translation.
    """
    hint = ""
    if unit.hint == "special_types":
        hint = f"""
        1. Use idiomatic and safe Rust: **avoid using raw pointers or `unsafe` blocks unless absolutely necessary**. Use Option<T> to replace the use of raw pointers in C.
        2. Preserve the struct and field names, as well as their order, exactly as they appear in the original C code. **You should change the struct name case to keep the code idiomatic**. 
        3. Preserve the elements inside enum exactly as they appear in the original C code. Do not change the case or name of the elements inside **enum**.
        4. This code snippet is of type {unit.type}, ensure the correct corresponding Rust type is used.
        5. Include the necessary imports.
        6. **In Rust, repetitive discriminant values are not allowed in enums. Use a struct with associated constants instead. Do not combine values**
        7. Do not add statements that are not included in the original C code.
        8. Use #[derive(Clone)] for structs unless the fields in the struct can not be cloned.


        """

    # Functions hint
    elif unit.hint == "functions":
        unit.intercalle = [item for item in unit.calle if item not in unit.calle_c]
        hint = f"""
        1. Match C data types with equivalent Rust types. Please think step by step. Use Option<T> to replace the use of raw pointers in C.
        2. **Prefer references (& / &mut) whenever possible** eg. use &b in for pub type b = [u8; 32].
        3. Use idiomatic and safe Rust: **avoid using raw pointers or `unsafe` blocks unless absolutely necessary**.
        4. Preserve the names of variables, functions, parameters, and structs exactly as they appear in the original C code. **No case changes**.
        5. Include the necessary imports.
        6. Never create overlapping &mut borrows of the same variable. Always limit each mutable borrow's scope (e.g., by enclosing it in its own block) or reorder operations so that one &mut borrow ends before another begins.
        7. If the dependency contains a public struct with private fields and the function you need to translate is the struct's initializer, consider using an impl block.
        8. Important: **Keep functions public including test functions.(pub)** Do not use cfg[test].
        9. If the dependency mentions a global variable, **please use it without redifining one**.
        10. C uses an inclusive end index; Rust slices are exclusive, so always translate the upper bound as end + 1 (including when the index is negative).
        11. Be aware that if you need to compare strings, please remove NUL characters from the string before comparing it (You may use CStr). 
        12. NEVER attempt to define any enum types yourself.

        """
        if unit.global_variables:
            hint += f"""\nThis function uses the following global variables or structs, **no need for regenerating the definition**: {unit.global_variables}."""
        # Check if the function calls C API functions that have already been translated
       
        if unit.calle_c:
            hint += "\nThis function calls the following C APIs in the mentioned lines. I will provide you with their synopsis and description to help you find equivalent API in Rust. If you cannot find a suitable Rust equivalent, you may use the appropriate FFI to call the C implementation instead.\n"           
            for func in unit.calle_c:
                man_info = c_function_rag(func)
                if func == "fsanf":
                    man_info += "fscanf consumes just enough of the stream to satisfy the format specifiers and stops at the first mismatch or end-of-data, so it never reads the entire file by default."
                line_numbers = get_line_numbers_for_function(func, unit.source_code)
                if man_info and "No relevant info found" not in man_info and "Error retrieving man page" not in man_info and "not available" not in man_info:
                    hint += f"\n[API: {func}, used in lines {line_numbers}]\n{man_info}\n"   


    else:
        hint = f"""
        1. Use idiomatic and safe Rust: **avoid using raw pointers or `unsafe` blocks unless absolutely necessary**. Use `Option<T>` to replace the use of raw pointers in C.
        2. Preserve the variable name exactly as it appears in the original C code. You can change the case to keep the code idiomatic.
        3. This code snippet is of C type {unit.type}, ensure the correct corresponding Rust type is used. Use pub for global variables.
        4. Include the necessary imports. 
        5. make the fields public in the struct.
        6. **Do not omit any items in the array.** Translate every item in the array one by one. Please do not end the contents of the array with a comma or an exclamation mark, as this indicates that you did not finish generating it. Reflect on your answer. You can use comments to indicate how many elements are in each line to help you think.
        7. **In Rust, repetitive discriminant values are not allowed in enums. Use a struct with associated constants instead. Do not combine values**
        8. In Rust, pub static mut or static mut are unsafe because they can cause data races and undefined behavior, especially in multi-threaded environments. Instead, use lazy_static! and pub static ref wrapped in a Mutex for thread-safe access and to avoid data races. Also Atomic is preferred to ensure atomicity and thread safety for simple types. 
        9. When you think its necessary, you should use extern C for extern variables starting with "extern". 
        10. While translating pointers or function pointers, consider translating it into Rust as a lazy_static! pub static ref holding Mutex<Option<…>> to ensure safe, thread-safe mutation without static mut.
    """
    # Check if the unit has dependencies and add them to the hint
    if getattr(unit, "dependent", None):
        hint += (
            "\nThis code snippet has the following dependencies (already translated). "
            "**No need to regenerate or create placeholders**; I will provide you with "
            "the translated code for the dependencies. Please ensure that variable and "
            "parameter types in your translation are consistent with the previously "
            "translated code.\n"
        )

        seen: set[str] = set()
        buff: list[str] = []

        for dep in unit.dependent:
            append_dependency_code(dep, translation_seq, buff, seen)

        hint += "".join(buff)
    return hint
def append_dependency_code(
    name: str,
    translation_seq: dict,
    buff: list[str],
    seen: set[str],
):

    if name in seen or name not in translation_seq:
        return

    dep_unit = translation_seq[name]
    if not dep_unit.translated_code:
        return

    if getattr(dep_unit, "hint", "") in ["functions", "merged_functions"]:
        dep_code = extract_function_signature(dep_unit.translated_code)
    else:
        dep_code = dep_unit.translated_code
 
    buff.append(f"\n[Dependency: {name}]\n{dep_code}\n")
    seen.add(name)


    if dep_unit.source_code and "typedef" in dep_unit.source_code and getattr(dep_unit, "dependent", None):
        for sub in dep_unit.dependent:
            append_dependency_code(sub, translation_seq, buff, seen)

def extract_c_function_signature(code: str) -> str:
    """
    Extract C function signature from function definition.
    Returns the function signature up to and including the closing parenthesis
    of the parameter list, but before the opening brace.
    """
    code = (code or "").strip()
    if not code:
        return code
    
    # Find the opening brace of the function body
    brace_pos = code.find('{')
    if brace_pos == -1:
        # No brace found, return the whole code
        return code
    
    # Get everything before the opening brace and strip trailing whitespace
    signature = code[:brace_pos].rstrip()
    
    # Also remove trailing newlines and extra whitespace
    signature = signature.strip()
    
    return signature

def build_example_usage_section(
    unit: TranslationUnit,
    translation_seq: dict,
    max_examples: int = 2,
) -> str:
    """
    Randomly select up to `max_examples` usage snippets for the target unit and
    format them for inclusion in LLM prompts.
    For functions, only the signature is included.
    """
    example_names = getattr(unit, "example_usage", None)
    if not example_names:
        return ""

    available: list[tuple[str, str]] = []
    for name in example_names:
        usage_unit = translation_seq.get(name)
        if not usage_unit:
            continue
        usage_code = getattr(usage_unit, "source_code", "") or ""
        usage_code = usage_code.strip()
        if usage_code:
            # Check if this is a function by looking at the hint
            usage_hint = getattr(usage_unit, "hint", None)
            if usage_hint == "functions":
                # Extract only function signature for functions
                usage_code = extract_c_function_signature(usage_code)
            available.append((name, usage_code))

    if not available:
        return ""

    pick_count = min(len(available), max_examples)
    selected = random.sample(available, pick_count)

    sections: list[str] = []
    for name, code in selected:
        sections.append(f"[Example Usage: {name}]\n{code}")

    guidance = (
        "Below are C snippets that show how this item is used in the original codebase. "
        "Use them as behavioral references while producing or fixing the Rust translation."
    )

    return f"{guidance}\n\n" + "\n\n".join(sections)


def format_example_usage_prompt(
    unit: TranslationUnit,
    translation_seq: dict,
) -> str:
    """
    Format example usage snippets into a prompt-ready block.
    """
    example_usage_content = build_example_usage_section(unit, translation_seq)
    if not example_usage_content:
        return ""
    return f"\n[Example Usage Snippets]\n{example_usage_content}\n"


def check_rust_function_definition(rust_code, func_name):
    """
    Check if the Rust code contains the definition of the given C API function.
    If the definition is found, return the Rust equivalent function definition.
    
    Args:
        rust_code (str): The Rust code generated by LLM.
        func_name (str): The name of the C API function to check for in the Rust code.
    
    Returns:
        str: The Rust equivalent function definition if found, else None.
    """
    # Match the Rust function definition (simple case-sensitive match)
    # The function signature will be in the format: fn function_name(...
    pattern = re.compile(rf'fn\s+{re.escape(func_name)}\s*\(.*?\)\s*{{.*?}}', re.DOTALL)
    
    match = pattern.search(rust_code)
    if match:
        # Return the entire matched function definition
        return match.group(0).strip()  # The full function definition as a string
    return None  # Return None if no match is found

def generate_prompt(unit, hint, translation_seq, rust_signature=None):
    """
    Generate a translation prompt based on the hint provided in the TranslationUnit.

    Args:
        unit (TranslationUnit): A single translation unit containing source code, hint, and dependencies.
        hint (str): generated hint

    Returns:
        str: A formatted prompt string tailored for struct, function, or generic code translation.
    """
    source_code_with_line_numbers = "\n".join(
        f"{i + 1}- {line}" for i, line in enumerate(unit.source_code.splitlines())
    )
    example_usage_snippets = (
        format_example_usage_prompt(unit, translation_seq)
        if unit.hint != "functions"
        else ""
    )
    if unit.hint == "global_variables" or unit.hint == "typedef":
        return f"""
        You are an expert programmer in C and Rust.  I will show you examples of C to idiomatic safe Rust translation and ask you to translate a C code snippet into idiomatic safe Rust. **Please learn from the examples**. When translating, you should follow the following rules:
        ##Translation Example##
        [C Code]
        double data_storage[4096] = {0.0};
        [Rust Code]
        ```
        use lazy_static::lazy_static;
        lazy_static! {{
            pub static ref DATA_STORAGE: std::sync::Mutex<[f64; 4096]> =
                std::sync::Mutex::new([0.0; 4096]);
        }}
        ```
        ##Translation Example 2##
        [C Code]
        typedef void ATFILE;
        [Rust Code]
        ```
        pub enum ATFILE {{}}
        ```
        {example_usage_snippets}
        [Important][The C Code you need to translate]
        {source_code_with_line_numbers}

        When translating, please follow these rules:
        {hint}
        [Rust Code]
        Provide **only** the Rust code for the specified code enclosed in triple backticks
        """
    elif unit.hint == "functions":
        return f"""
        You are an expert programmer in C and Rust. I will show you examples of C to idiomatic safe Rust translation and ask you to translate a C function into idiomatic safe Rust.
        When translating, you should follow the following rules:
        
        ##Translation Example 1##
        [C Code]
        char* process_person(const char *name) {{
            if (name == NULL) return NULL;  // Checking for NULL pointer

            Person p;
            strcpy(p.name, name);
            
            // Seed the random number generator and generate a random age between 20 and 60
            srand(time(NULL));  // Seed the random number generator with current time
            p.age = rand() % 41 + 20;  // Random age between 20 and 60

            char *output = (char*)malloc(100);  // Allocate memory for the output string
            if (!output) return NULL;  // Return NULL if memory allocation fails
            
            // Format the string and store it in the output
            sprintf(output, "Person: %s, Age: %d", p.name, p.age);

            return output;  // Caller must free() the memory
        }}

        [Rust Code]
        ```
        use rand::Rng;  // Import the Rng trait for random number generation
        pub fn process_person(name: Option<&str>) -> Option<String> {{ //use pub to make the function public //use references
            // Rust does not have raw pointers for strings, use Option<&str> instead of NULL.
            // Check if `name` is None (equivalent to checking for NULL in C)
            if name.is_none() {{
                return None;  // Return None when the input is "NULL" (absent)
            }}

            // Unwrap safely: If `name` is `Some`, it will be a valid string reference
            let name = name.unwrap();

            // Generate a random age between 20 and 60 directly in this function
            let mut rng = rand::thread_rng();  // Get the random number generator
            let age = rng.gen_range(20..=60);  // Generate a random age between 20 and 60 (inclusive)

            let p = Person {{
                name: name.to_string(),  // Convert &str to String (Rust handles memory allocation)
                age,                      // Use the randomly generated age
            }};

            // Use the `format!` macro to safely create a formatted string
            Some(format!("Person: {{}}, Age: {{}}", p.name, p.age))  // Return an Option<String>
        }}
        ```
        [C Code]
        {source_code_with_line_numbers}
        When translating, please follow these rules:
        {hint}
        [Rust Code]
        Provide only the Rust code for the whole rust code enclosed in triple backticks. (There may be multiple functions in the rust code)
        """
    else:
        return f"""
        You are an expert programmer in C and Rust. I will show you examples of C to idiomatic safe Rust translation and ask you to translate a C code snippet into idiomatic safe Rust. 
        ##Translation Examples##
        [C Code]
        typedef struct node {{
            int value;
            struct node *next;
        }} node;
        [Rust Code]
        ```
        #[derive(Clone)]
        pub struct Node {{
            pub value: i32,
            pub next: Option<Box<Node>>,
        }}
        ```
        [C Code]
        typedef struct buffer {{
            size_t len;
            float *values;
        }} buffer;
        [Rust Code]
        ```
        #[derive(Clone)]
        pub struct Buffer {{
            pub len: usize,
            pub values: Option<Vec<f32>>,
        }}
        ```
        {example_usage_snippets}
        [Important][The C Code you need to translate]
        {source_code_with_line_numbers}

        When translating, please follow these rules:
        {hint}
        [Rust Code]
        Provide only the whole Rust code for the specified code enclosed in triple backticks
        """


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

def extract_rust_components(code, target_name):
    """
    Use Tree-sitter to extract the complete Rust code for a specific component by name.
    
    Args:
        code (str): The Rust source code as a string.
        target_name (str): The name of the component (e.g., struct, function) to extract.
        
    Returns:
        str: The complete Rust code block corresponding to the target_name.
    """
    tree = parser.parse(bytes(code, "utf8"))
    root_node = tree.root_node

    # Traverse the syntax tree recursively to find the target component
    return extract_rust_item_by_name(root_node, target_name, code)


def update_rust_files(src_path, unit, rust_code, translation_seq):
    """
    Traverse through the source files and replace the component
    corresponding to the unit_name in translation_seq with the generated rust_code.

    Args:
        src_path (str): Path to the source directory.
        unit (TranslationUnit): The unit containing the source code and other hints.
        rust_code (str): The generated Rust code to insert into the file.
        translation_seq (dict): A dictionary mapping unit names to TranslationUnit objects.
    """
    # Get the unit name from the translation sequence
    unit_name = [name for name, u in translation_seq.items() if u == unit][0]
    if unit_name.startswith("main#"):
        possible_filenames = {to_snake_case(unit.file), to_snake_case(unit.file[:-3]) + "_main.rs"}

        # Search through all subdirectories of input_path for any of the possible file names.
        target_files = []
        for filename in possible_filenames:
            target_files.extend(list(src_path.rglob(filename)))
        if not target_files:
            # If the file is not found, return None.
            return None
        target_file = target_files[0]
        with open(target_file, "r") as f:
            content = f.read()
            matched_code = extract_rust_components(content, "main")
            if not matched_code:
                target_file = target_files[1]
                with open(target_files[1], "r") as ff:
                    content = ff.read()
                matched_code = extract_rust_components(content, "main")
            if matched_code:
                # Replace the matched code with the generated Rust code
                updated_content = content.replace(matched_code, rust_code)
                # Save the updated content back to the file
                with open(target_file, "w") as f:
                    f.write(updated_content)
                return
    # Traverse all files in the src path
    for root, dirs, files in os.walk(src_path):
        for file in files:
            if file.endswith(".rs") and file != "lib.rs":  # Only consider Rust files
                file_path = os.path.join(root, file)

                with open(file_path, "r") as f:
                    content = f.read()

                # Step 1: Check if the unit_name exists in the file (simple regex)
                pattern = re.compile(rf"\b{re.escape(unit_name)}\b")
                if pattern.search(content):  # If a match is found, proceed to static analysis
                    original_code = translation_seq[unit_name].translated_code
                    
                    # Step 3: Replace the matched component with the generated rust code
                    updated_content = content.replace(original_code, rust_code)

                    # Save the updated content back to the file
                    with open(file_path, "w") as f:
                        f.write(updated_content)


def generate_skeleton(unit, translation_seq, rust_path, parent_unit_name: str = None):
    """
    Generate a skeleton code for a given unit based on the dependencies.

    Args:
        unit (TranslationUnit): A single unit containing C source code and translation hints.
        translation_seq (dict): An ordered map of [unit_name -> TranslationUnit].
        rust_path: Path to the rust project.
        parent_unit_name (str, optional): Parent unit name for cyclic merged items. Defaults to None.

    save struct/global variables and idiomatic function signature
    """
    # Get unit name for statistics tracking
    if parent_unit_name:
        unit_name = parent_unit_name
        print(f"Using parent unit name for skeleton: {unit_name}")
    else:
        try:
            unit_name = next(name for name, u in translation_seq.items() if u is unit)
        except StopIteration:
            # This might be a merged_item from cyclic_merged_items, generate a temporary name
            unit_name = f"skeleton_merged_item_{id(unit)}"
            print(f"Warning: Unit not found in translation_seq for skeleton, using temporary name: {unit_name}")

    if unit.hint != "functions":
        hint = generate_hint(unit, get_llm_client(), translation_seq)
        prompt = generate_prompt(unit, hint, translation_seq)
        print(unit.hint)
        print(unit_name)
        print(prompt)
        model_name = get_llm_config().model

        try:
            response = get_llm_client().chat.completions.create(
                model= model_name,
                messages=[
                    {"role": "user", "content": prompt}],
                stream=False,
                temperature=0.1,
                max_completion_tokens=get_max_output_tokens(model_name),
            )
            
            # Extract token usage information
            input_tokens, output_tokens = extract_token_usage(response)
            
            # Record successful prompt call for skeleton generation
            llm_stats.record_prompt(unit_name, True, input_tokens, output_tokens)
            print(f"[{unit_name}] Skeleton generation successful - Input: {input_tokens} tokens, Output: {output_tokens} tokens")
            
            # Parse and return the response content
            content = response.choices[0].message.content
            rust_code = extract_rust_code(content)
            return rust_code
            
        except Exception as e:
            # Record failed prompt call for skeleton generation
            llm_stats.record_prompt(unit_name, False, 0, 0)
            print(f"[{unit_name}] Skeleton generation failed: {e}")
            return None

def translate_with_llm(unit, translation_seq, output_path, *, max_retries: int = 3, parent_unit_name: str = None) -> str:
    """
    Use an external API to translate a single unit's source code into Rust, with simple retry logic.

    Args:
        unit (TranslationUnit): The unit containing C source code and translation hints.
        translation_seq (dict[str, TranslationUnit]): All units, used for prompt context.
        output_path (Path | str): Where translated files will eventually be written (unused here).
        max_retries (int, optional): How many times to retry on API failure. Defaults to 3.
        parent_unit_name (str, optional): Parent unit name for cyclic merged items. Defaults to None.

    Returns:
        str: Translated Rust code returned from the API.
    """
    # Use parent unit name if provided, otherwise try to find the unit name in translation_seq
    if parent_unit_name:
        unit_name = parent_unit_name
        print(f"Using parent unit name: {unit_name}")
    else:
        try:
            unit_name = next(name for name, u in translation_seq.items() if u is unit)
        except StopIteration:
            # This might be a merged_item from cyclic_merged_items, generate a temporary name
            unit_name = f"merged_item_{id(unit)}"
            print(f"Warning: Unit not found in translation_seq, using temporary name: {unit_name}")

    print(f"Translating {unit_name} to Rust...")

    hint = generate_hint(unit, get_llm_client(), translation_seq)
    prompt = generate_prompt(unit, hint, translation_seq)
    print(unit.hint)
    print(prompt)

    use_r1_for_long_function = should_use_r1_for_long_function(unit)
    config = get_llm_config()
    model_name = config.reasoning_model if use_r1_for_long_function else config.model
    if use_r1_for_long_function:
        print(f"[{unit_name}] C function > {LONG_FUNCTION_LINE_THRESHOLD} lines, using {model_name} for translation.")

    # Add statistics tracking
    for attempt in range(1, max_retries + 1):
        try:
            response = get_llm_client().chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                stream=False,
                temperature=0.1,
                max_completion_tokens=get_max_output_tokens(model_name),
            )
            # Extract token usage information
            input_tokens, output_tokens = extract_token_usage(response)

            # Record successful prompt call
            llm_stats.record_prompt(unit_name, True, input_tokens, output_tokens)
            print(f"[{unit_name}] Translation successful - Input: {input_tokens} tokens, Output: {output_tokens} tokens")
            break
        except Exception as e:
            # Record failed prompt call
            llm_stats.record_prompt(unit_name, False, 0, 0)

            wait = 2 ** (attempt - 1)  # 1s, 2s, 4s …
            logging.warning(
                f"[{unit_name}] OpenAI API error on attempt {attempt}/{max_retries}: {e}. "
                f"Retrying in {wait}s..."
            )
            if attempt == max_retries:
                print(f"[{unit_name}] Translation failed after maximum retries")
                raise
            time.sleep(wait)


    content    = response.choices[0].message.content
    rust_code  = extract_rust_code(content)

    for func in unit.calle_c:
        if func in rust_equivalents:
            continue
        rust_equivalent = check_rust_function_definition(rust_code, func)
        if rust_equivalent:
            rust_equivalents[func] = rust_equivalent

    # update_rust_files(output_path, unit, rust_code, translation_seq)
    return rust_code

def _remove_clone_in_derive(code: str) -> str:

    pattern = re.compile(
        r'#\[\s*derive\s*\(\s*([^\)]*?)\s*\)\s*\]',
        re.IGNORECASE | re.MULTILINE
    )

    def repl(match):
        items = [i.strip() for i in match.group(1).split(',')]
        items = [i for i in items if i.lower() != "clone"]
        if not items:
            return '' 
        return f'#[derive({", ".join(items)})]'

    return pattern.sub(repl, code)

def _cargo_check(rust_path: str | Path, allow_warnings: bool = True) -> tuple[bool, str]:
    env = os.environ.copy()
    if allow_warnings:
        env["RUSTFLAGS"] = "-Awarnings"
    try:
        subprocess.run(
            ["cargo", "check"],
            cwd=rust_path,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        return True, ""
    except subprocess.CalledProcessError as e:
        return False, e.stderr.decode()


def translate_units(translation_sequence, rust_path):
    """
    Main function to iterate through translation_sequence and delegate to appropriate functions
    based on the hint value.
    """
    print(f"[INFO] All unit names in translation_sequence: {list(translation_sequence.keys())}")
    
    # Add libc dependency at the start
    cargo_toml_path = rust_path / "Cargo.toml"
    if cargo_toml_path.exists():
        try:
            with open(cargo_toml_path, "r", encoding="utf-8") as f:
                cargo_content = toml.load(f)
            
            # Add libc if not already present
            if "dependencies" not in cargo_content:
                cargo_content["dependencies"] = {}
            
            if "libc" not in cargo_content["dependencies"]:
                cargo_content["dependencies"]["libc"] = "0.2"
                with open(cargo_toml_path, "w", encoding="utf-8") as f:
                    toml.dump(cargo_content, f)
                print(f"[INFO] Added libc = \"0.2\" to Cargo.toml")
            else:
                print(f"[INFO] libc dependency already exists in Cargo.toml")
        except Exception as e:
            print(f"[WARNING] Could not add libc to Cargo.toml: {e}")
    
    for unit_name, unit in translation_sequence.items():

        translation_json_path = rust_path / "translation.json"
        translation_json_path.parent.mkdir(parents=True, exist_ok=True)
        update_translation_seq_token_stats(translation_sequence)
        dump_translation_seq(translation_sequence, translation_json_path)
        
        # Check if unit already has translated_code from partial JSON
        if unit.translated_code:
            print(f"[INFO] Unit {unit_name} already has translated_code, fitting into artifacts directory and checking compilation")
            translation_placment(unit, rust_path)
            # Still need to go through fixing cycle to ensure it compiles
            # Skip LLM translation but process through fixing based on hint
            if unit.hint == "functions":
                # Process function units - will skip LLM translation but run fix loop
                translate_single_funcbody(unit_name, unit, translation_sequence, rust_path)
            elif unit.hint != None:
                # Process non-function units (skeleton) - need to run the fix loop
                translate_single_skeleton_fix_only(unit_name, unit, translation_sequence, rust_path)
            continue
        
        # Handle cyclic merged units
        if hasattr(unit, 'is_cyclic_merged') and unit.is_cyclic_merged:
            print(f"[INFO] Processing cyclic merged unit: {unit_name}")
            if hasattr(unit, 'cyclic_merged_items') and unit.cyclic_merged_items:
                # Concatenate all source codes from cyclic_merged_items
                merged_source_codes = []
                merged_dependencies = set()
                first_unit = None
                
                for merged_unit in unit.cyclic_merged_items:
                    if merged_unit.source_code:
                        merged_source_codes.append(merged_unit.source_code)
                    if first_unit is None:
                        first_unit = merged_unit
                    
                    # Collect all dependencies from cyclic merged items
                    if hasattr(merged_unit, 'dependent') and merged_unit.dependent:
                        merged_dependencies.update(merged_unit.dependent)
                
                # Set the merged source code
                unit.source_code = '\n\n'.join(merged_source_codes)
                
                # Set merged dependencies (exclude self to avoid circular reference in prompt)
                merged_dependencies.discard(unit_name)
                unit.dependent = list(merged_dependencies)
                
                # Set hint, section, and file from the first unit (or any unit as requested)
                if first_unit:
                    print(f"first_unit: {first_unit}")
                    if hasattr(first_unit, 'hint'):
                        unit.hint = first_unit.hint
                    if hasattr(first_unit, 'section'):
                        unit.section = first_unit.section
                    if hasattr(first_unit, 'file'):
                        unit.file = first_unit.file
                
                print(f"[INFO] Merged {len(merged_source_codes)} source codes for unit {unit_name}")
                print(f"[INFO] Merged {len(merged_dependencies)} unique dependencies: {sorted(merged_dependencies)}")
                print(f"[INFO] Set hint to: {getattr(unit, 'hint', 'None')}")
        
        if unit.source_code:
            print("I'm translating")
            print(unit.hint)
            print(unit_name)
            if unit.hint == "functions":
                # Process function units
                translate_single_funcbody(unit_name, unit, translation_sequence, rust_path)
            elif unit.hint != None:
                # Process non-function units (skeleton)
                translate_single_skeleton(unit_name, unit, translation_sequence, rust_path)

def translate_single_skeleton_fix_only(unit_name, unit, translation_sequence, rust_path):
    """
    Process a single skeleton unit that already has translated_code (from JSON).
    Only runs the fixing/compilation cycle, skips LLM translation.
    """
    previous_units: list[str] = [unit_name]
    
    # translated_code already exists and has been placed by translation_placment
    # Skip to the fixing logic directly
    _translate_single_skeleton_fix_loop(unit_name, unit, translation_sequence, rust_path, previous_units)

def translate_single_skeleton(unit_name, unit, translation_sequence, rust_path):
    """
    Process a single skeleton unit (non-function).
    """
    previous_units: list[str] = []
    
    # Check if this is a cyclic merged unit
    if hasattr(unit, 'is_cyclic_merged') and unit.is_cyclic_merged:
        # Handle cyclic merged units by translating each item separately
        unit.translated_code = ""
        if hasattr(unit, 'cyclic_merged_items') and unit.cyclic_merged_items:
            for merged_item in unit.cyclic_merged_items:
                # Translate each merged item using parent's unit_name
                item_translated_code = generate_skeleton(merged_item, translation_sequence, rust_path, parent_unit_name=unit_name)
                
                # Append the translated code to the parent unit's translated_code
                if unit.translated_code:
                    unit.translated_code += "\n\n" + item_translated_code
                else:
                    unit.translated_code = item_translated_code
                
                print(f"[{unit_name}] Translated cyclic merged skeleton item, current code length: {len(unit.translated_code)}")
    else:
        # Regular single unit translation
        unit.translated_code = generate_skeleton(unit, translation_sequence, rust_path)
    
    # Deduplicate use statements in translated code
    if unit.translated_code:
        unit.translated_code = deduplicate_use_in_string(unit.translated_code)
    
    translation_placment(unit, rust_path)
    previous_units.append(unit_name)
    
    _translate_single_skeleton_fix_loop(unit_name, unit, translation_sequence, rust_path, previous_units)

def _translate_single_skeleton_fix_loop(unit_name, unit, translation_sequence, rust_path, previous_units):
    """
    Common fixing loop logic for skeleton units.
    Handles cargo check and error fixing iterations.
    """
    success, err_out = _cargo_check(rust_path, allow_warnings=True)
    print(f"[{unit_name}] Cargo check result: {success}")
    original_code = unit.translated_code
    print(f"[{unit_name}] Original code:\n{original_code}")

    if not success and "E0277" in err_out:
        new_code = _remove_clone_in_derive(original_code)
        print(new_code)
        if new_code != unit.translated_code:
            # First deduplicate within the new code itself
            new_code_deduped = deduplicate_use_in_string(new_code)
            for file in get_all_rs_files(rust_path):
                content = read_file(file)
                if original_code in content:
                    print(f"[{unit_name}] Removing Clone derive in {file}")
                    # Further deduplicate against existing file content (excluding the part being replaced)
                    new_code_final = remove_duplicate_uses_with_file(new_code_deduped, file, exclude_code=original_code)
                    unit.translated_code = new_code_final
                    with open(file, "w") as f:
                        f.write(content.replace(original_code, new_code_final))


    max_attempts = 15
    attempt = 0
    while attempt < max_attempts:
        # Check if all dependencies have been translated before attempting cargo check
        if hasattr(unit, 'dependent') and unit.dependent:
            untranslated_deps = []
            for dep in unit.dependent:
                if dep in translation_sequence:
                    dep_unit = translation_sequence[dep]
                    if not dep_unit.translated_code or dep_unit.translated_code.strip() == "":
                        untranslated_deps.append(dep)
                else:
                    untranslated_deps.append(dep)
            
        
        ok, error_output = _cargo_check(rust_path, allow_warnings=True)
        if ok:
            llm_stats.print_fragment_stats(unit_name)
            break 

        attempt += 1
        print(f"[{unit_name}] Cargo check failed (attempt {attempt}/{max_attempts}):")

        # unresolved extern crate?
        unresolved_crates = parse_unresolved_imports(error_output)
        unresolved_crates_1 = None
        if unresolved_crates:
            # Try to fix with LLM by fixing the entire code (including use statements)
            original_code = unit.translated_code
            for file in get_all_rs_files(rust_path):
                content = read_file(file)
                if original_code in content:
                    # Let LLM fix the entire code including use statements
                    fixed_code = fix_translation(
                        unit_name, translation_sequence, error_output, rust_path, if_r1=False
                    )
                    if fixed_code and fixed_code.strip() != original_code.strip():
                        # Deduplicate use statements
                        fixed_code_deduped = deduplicate_use_in_string(fixed_code)
                        # Deduplicate against file content excluding original code
                        fixed_code_final = remove_duplicate_uses_with_file(fixed_code_deduped, file, exclude_code=original_code)
                        
                        unit.translated_code = fixed_code_final
                        with open(file, "w") as f:
                            f.write(content.replace(original_code, fixed_code_final))
                        ok, error_output = _cargo_check(rust_path, allow_warnings=True)
                        if ok:
                            break
                        unresolved_crates_1 = parse_unresolved_imports(error_output)
                    else:
                        unresolved_crates_1 = parse_unresolved_imports(error_output)
                    break

            # If still have unresolved crates, try to fix Cargo.toml
            if unresolved_crates_1:
                fix_missing_dependencies(rust_path, error_output, unresolved_crates_1, unit)
            continue

        # Keep the full code including use statements
        original_code = unit.translated_code
        
        if attempt > 8:
            fixed_code = fix_translation(
                unit_name, translation_sequence, error_output, rust_path, if_r1=True
            )
            if fixed_code:
                fixed_code = deduplicate_use_in_string(fixed_code)
        else:
            fixed_code = fix_translation(
                unit_name, translation_sequence, error_output, rust_path, if_r1=False
            )
            if fixed_code:
                fixed_code = deduplicate_use_in_string(fixed_code)
        
        print(original_code)
        for file in get_all_rs_files(rust_path):
            content = read_file(file)
            if original_code in content:
                print(f"[{unit_name}] Patching translation in {file}")
                if fixed_code:
                    # Further deduplicate against existing file content (excluding original code)
                    fixed_code_final = remove_duplicate_uses_with_file(fixed_code, file, exclude_code=original_code)
                    
                    unit.translated_code = fixed_code_final
                with open(file, "w") as f:
                        f.write(content.replace(original_code, fixed_code_final))
    else:
        print(f"[{unit_name}] Reached max attempts ({max_attempts}). Skipping further fixes.\n")

def translate_single_funcbody(unit_name, unit, translation_sequence, output_path):
    """
    Process a single function unit.
    """
    # Initial translation (if not already translated or if re-translation is forced)
    if not unit.translated_code: # Assuming you might have a flag for re-translation
        # Check if this is a cyclic merged unit
        if hasattr(unit, 'is_cyclic_merged') and unit.is_cyclic_merged:
            # Handle cyclic merged units by translating each item separately
            unit.translated_code = ""
            if hasattr(unit, 'cyclic_merged_items') and unit.cyclic_merged_items:
                for merged_item in unit.cyclic_merged_items:
                    # Translate each merged item using parent's unit_name
                    item_translated_code = translate_with_llm(merged_item, translation_sequence, output_path, parent_unit_name=unit_name)
                    cleaned_lines = [
                        line for line in item_translated_code.splitlines()
                        if line.strip() != "#[test]" # And other cleanups
                    ]
                    item_cleaned_code = "\n".join(cleaned_lines)
                    
                    # Append the translated code to the parent unit's translated_code
                    if unit.translated_code:
                        unit.translated_code += "\n\n" + item_cleaned_code
                    else:
                        unit.translated_code = item_cleaned_code
                    
                    print(f"[{unit_name}] Translated cyclic merged item, current code length: {len(unit.translated_code)}")
        else:
            # Regular single unit translation
            unit.translated_code = translate_with_llm(unit, translation_sequence, output_path)
            cleaned_lines = [
                line for line in unit.translated_code.splitlines()
                if line.strip() != "#[test]" # And other cleanups
            ]
            unit.translated_code = "\n".join(cleaned_lines)
        
        # Deduplicate use statements in translated code
        if unit.translated_code:
            unit.translated_code = deduplicate_use_in_string(unit.translated_code)
        
        translation_placment(unit, output_path) # Ensure code is in files

    # --- Fix Loop ---
    total_cargo_attempts = 0
    MAX_CARGO_ITERATIONS = 31 # Overall limit for cargo check
    
    # Controls for the fix strategy on the CURRENT version of unit.translated_code
    light_fixes_count_current_version = 0
    MAX_LIGHT_FIXES_PER_VERSION = 8 # Your original MAX_FIX
    
    r1_fix_tried_current_version = False
    # icl_fix_tried_current_version = False
    icl_fixes_count_current_version = 0
    MAX_ICL_FIXES_PER_VERSION = 2

    # Path to your ICL data
    ICL_JSONL_PATH = "icl.jsonl" # Make sure this path is correct

    # If this (or any merged) function is very long, force R1 for all fixes.
    use_r1_for_fixes = should_use_r1_for_long_function(unit)
    if hasattr(unit, 'is_cyclic_merged') and unit.is_cyclic_merged and getattr(unit, 'cyclic_merged_items', None):
        for merged_item in unit.cyclic_merged_items:
            if should_use_r1_for_long_function(merged_item):
                use_r1_for_fixes = True
                break
    if use_r1_for_fixes:
        print(f"[{unit_name}] Using {get_llm_config().reasoning_model} for all fixes due to long C function input.")

    while total_cargo_attempts < MAX_CARGO_ITERATIONS:
        
        env = os.environ.copy()
        env["RUSTFLAGS"] = "-Awarnings" # Suppress warnings, focus on errors
        
        try:
            result = subprocess.run(
                ["cargo", "check"],
                cwd=output_path,
                check=True, # Raises CalledProcessError on non-zero exit
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True, # Decode stdout/stderr as text
                env=env
            )
            print(f"[{unit_name}] Cargo check successful!\n{result.stdout}")
            # Reset counters for the next unit or if this unit is processed again later
            break # Success for this unit

        except subprocess.CalledProcessError as e:
            total_cargo_attempts += 1
            error_output = e.stderr
            print(f"[{unit_name}] Cargo check attempt {total_cargo_attempts}/{MAX_CARGO_ITERATIONS} failed:\n{error_output}")

            if total_cargo_attempts >= MAX_CARGO_ITERATIONS:
                print(f"[{unit_name}] Reached maximum cargo check attempts. Giving up on this unit.")
                break

            # --- BEGIN: Prioritize fixing unresolved imports ---
            # This block is inserted to handle unresolved imports first.
            unresolved_imports_initial = parse_unresolved_imports(error_output)
            
            if unresolved_imports_initial:
                print(f"[{unit_name}] Detected unresolved imports: {unresolved_imports_initial}. Attempting to fix with LLM and/or dependencies.")
                
                current_code_for_unresolved = unit.translated_code
                print(current_code_for_unresolved)
                unresolved_fixed_and_checked_ok = False
                
                # Attempt to fix the entire code (including use statements) in the relevant file
                for rs_file_path_for_unresolved_fix in get_all_rs_files(output_path):
                    content = read_file_content_helper(rs_file_path_for_unresolved_fix)
                    # Check if the current unit's code is in this file
                    if current_code_for_unresolved in content:
                        print(f"[{unit_name}] Attempting to fix unresolved imports by fixing entire code in {rs_file_path_for_unresolved_fix}.")
                        
                        # Let LLM fix the entire code including use statements
                        fixed_code = fix_translation(
                            unit_name, translation_sequence, error_output, output_path, 
                            if_r1=use_r1_for_fixes, icl_example=None
                        )
                        
                        if fixed_code and fixed_code.strip() != current_code_for_unresolved.strip():
                            # Deduplicate use statements
                            fixed_code_deduped = deduplicate_use_in_string(fixed_code)
                            fixed_code_final = remove_duplicate_uses_with_file(fixed_code_deduped, rs_file_path_for_unresolved_fix, exclude_code=current_code_for_unresolved)
                            unit.translated_code = fixed_code_final
                            try:
                                with open(rs_file_path_for_unresolved_fix, "w", encoding="utf-8") as f:
                                    f.write(content.replace(current_code_for_unresolved, fixed_code_final))
                                print(f"[{unit_name}] Code was modified in {rs_file_path_for_unresolved_fix}. Re-checking cargo status...")
                                ok_after_fix, error_output_after_fix = _cargo_check(output_path, allow_warnings=True)
                                if ok_after_fix:
                                    print(f"[{unit_name}] Cargo check PASSED after fixing unresolved imports.")
                                    unresolved_fixed_and_checked_ok = True
                                    break
                                else:
                                    print(f"[{unit_name}] Cargo check still FAILED after fix.")
                                    error_output = error_output_after_fix # Update error_output for subsequent steps
                            except Exception as ex_write:
                                print(f"[{unit_name}] Error writing fixed code to {rs_file_path_for_unresolved_fix}: {ex_write}")
                        else:
                            print(f"[{unit_name}] LLM did not propose changes to fix unresolved imports.")
                        # Once the file containing the unit's code is found and processed, break
                        break 
                
                if unresolved_fixed_and_checked_ok:
                    # If fixing made cargo check pass, break the main while loop for this unit.
                    break # This break is for `while total_cargo_attempts < MAX_CARGO_ITERATIONS:`

                # After attempting LLM fix, re-evaluate unresolved imports from the (potentially new) error_output.
                current_unresolved_after_llm_attempt = parse_unresolved_imports(error_output)
                if current_unresolved_after_llm_attempt:
                    print(f"[{unit_name}] Unresolved imports after LLM fix attempt: {current_unresolved_after_llm_attempt}. Proceeding to check/fix Cargo.toml dependencies.")
                    fix_missing_dependencies(output_path, error_output, current_unresolved_after_llm_attempt, unit)
                
                # After attempting to fix unresolved imports and/or Cargo.toml,
                # continue to the beginning of the main `while` loop to re-run `cargo check`.
                print(f"[{unit_name}] Continuing to the next cargo check iteration after attempting to fix unresolved imports/dependencies.")
                continue # This restarts the `while total_cargo_attempts < MAX_CARGO_ITERATIONS:` loop.
            
            # Keep the full code including use statements for replacement
            current_code_that_failed = unit.translated_code

            llm_fixed_code = None # Stores the code returned by fix_translation

            if light_fixes_count_current_version < MAX_LIGHT_FIXES_PER_VERSION:
                print(f"[{unit_name}] Attempting light fix #{light_fixes_count_current_version + 1}/{MAX_LIGHT_FIXES_PER_VERSION}.")
                # Standard fix with default model (if_r1=False)
                llm_fixed_code = fix_translation(
                    unit_name, translation_sequence, error_output, output_path, 
                    if_r1=use_r1_for_fixes, icl_example=None
                )
                light_fixes_count_current_version += 1
                # If a light fix is applied, the subsequent R1/ICL attempts should be for this new code version
                r1_fix_tried_current_version = False
                icl_fix_tried_current_version = False
            
            elif not r1_fix_tried_current_version:
                print(f"[{unit_name}] Light fixes exhausted for current code version. Attempting repair with {get_llm_config().reasoning_model}.")
                llm_fixed_code = fix_translation(
                    unit_name, translation_sequence, error_output, output_path,
                    if_r1=True, icl_example=None
                )
                r1_fix_tried_current_version = True
                icl_fixes_count_current_version = 0 # Reset ICL flag as R1 produced new code (or failed to)
            
            elif icl_fixes_count_current_version < MAX_ICL_FIXES_PER_VERSION: # R1 fix was tried and failed (loop brought us back here)
                print(f"[{unit_name}] R1 fix failed. Attempting ICL-augmented R1 fix.")
                current_error_codes = parse_rustc_errors(error_output)
                retrieved_example = None
                if current_error_codes and EMB_TOKENIZER and EMB_MODEL: # Check if embedding tools are available
                    retrieved_example = retrieve_icl_example(
                        current_error_codes, 
                        current_code_that_failed, # Use the code that failed the R1 fix
                        ICL_JSONL_PATH,
                        EMB_TOKENIZER, EMB_MODEL, EMB_DEVICE
                    )
                else:
                    print(f"[{unit_name}] Skipping ICL embedding search due to missing error codes or embedding model.")

                llm_fixed_code = fix_translation(
                    unit_name, translation_sequence, error_output, output_path,
                    if_r1=True, # Use R1 model (e.g., deepseek-reasoner) for ICL prompt
                    icl_example=retrieved_example
                )
                icl_fixes_count_current_version += 1
            
            else: # All strategies (light, R1, ICL) for the current code version have been tried and failed.
                print(f"[{unit_name}] All fix strategies (Light, R1, ICL) exhausted for the current code version. Will retry light fixes on this version or give up.")
                # Reset counters to allow a new cycle of light fixes on the *current* (failed) code.
                # This mirrors the original script's `fix_attempts = 0` after an R1 attempt.
                light_fixes_count_current_version = 0
                r1_fix_tried_current_version = False
                icl_fixes_count_current_version = 0
                # No LLM call here; the loop will continue, and light fixes will apply to the code that just failed the ICL-augmented fix.

            # --- Apply LLM's fix if available ---
            if llm_fixed_code:
                # Check if LLM returned something different from the input to avoid unnecessary file ops
                if llm_fixed_code.strip() != current_code_that_failed.strip():
                    print(f"[{unit_name}] LLM provided a new fix. Updating unit and files.")
                    # Deduplicate use statements within the fixed code
                    llm_fixed_code_deduped = deduplicate_use_in_string(llm_fixed_code)

                    # Update the code in the actual file(s)
                    replaced_in_file_system = False
                    for rs_file_path in get_all_rs_files(output_path):
                        file_content = read_file_content_helper(rs_file_path)
                        if current_code_that_failed in file_content:
                            # Further deduplicate against existing file content
                            llm_fixed_code_final = remove_duplicate_uses_with_file(llm_fixed_code_deduped, rs_file_path, exclude_code=current_code_that_failed)
                            unit.translated_code = llm_fixed_code_final # Update the central record
                            new_file_content = file_content.replace(current_code_that_failed, llm_fixed_code_final)

                            try:
                                with open(rs_file_path, "w", encoding="utf-8") as f:
                                    f.write(new_file_content)
                                print(f"[{unit_name}] Updated file: {rs_file_path}")
                                replaced_in_file_system = True
                                # After successful replacement, reset light_fix_count for the NEW code version.
                                break # Assume the unit is in one primary file segment for this replacement
                            except Exception as ex_write:
                                print(f"[{unit_name}] Error writing updated code to {rs_file_path}: {ex_write}")
                    
                    if not replaced_in_file_system:
                        print(f"[{unit_name}] WARNING: Could not find the code block '{current_code_that_failed[:50]}...' to replace in any .rs file. LLM fix not applied to file system.")
                        # This might mean the unit.translated_code is out of sync or the no_use logic is tricky.
                        # Consider how to handle this: maybe force a re-placement of unit.translated_code.
                else:
                    print(f"[{unit_name}] LLM did not provide a change from the current code. Continuing fix cycle.")
            
            # Loop continues to next cargo check
    
    # After exiting the while loop for a unit (either success or MAX_CARGO_ITERATIONS reached)
    if total_cargo_attempts >= MAX_CARGO_ITERATIONS:
        print(f"[{unit_name}] Ultimately failed to fix after {total_cargo_attempts} cargo check attempts.")
    else:
        print(f"[{unit_name}] Successfully processed or fixed within {total_cargo_attempts} cargo check attempts.")
    
    # Print fragment statistics after all processing is complete for this unit
    llm_stats.print_fragment_stats(unit_name)

def ensure_file_import(output: Path):
    """
    Recursively traverse all `.rs` files under the `output` directory.
    For each file:
      1. Check if the keyword 'File' appears anywhere in the content.
      2. Check if the line 'use std::fs::File;' is missing.
      3. If 'File' is present and the import is missing, prepend 'use std::fs::File;' at the beginning of the file.
    """

    # Search for all `.rs` files within the output directory (recursively).
    for rs_file in output.rglob("*.rs"):
        # Read the file content.
        content = rs_file.read_text(encoding="utf-8")
        if "File" in content and "use std::fs::File;" not in content:
            new_content = f"use std::fs::File;\n{content}"
            rs_file.write_text(new_content, encoding="utf-8")


def translation_placment(unit, output):
    # ---- DEBUG PRINTS (terminal-visible) ----
    print("\n" + "=" * 80)
    print("[translation_placment] start")
    print(f"  key={getattr(unit, 'key', None)}")
    print(f"  section={getattr(unit, 'section', None)} file={getattr(unit, 'file', None)} hint={getattr(unit, 'hint', None)}")
    print(f"  is_cyclic_merged={getattr(unit, 'is_cyclic_merged', None)}")
    tc = getattr(unit, "translated_code", "") or ""
    print(f"  translated_code: {len(tc)} chars, {len(tc.splitlines())} lines")
    print(f"  output={output} (stem={output.stem})")
    print("=" * 80)

    output_in = output.stem
    have_main = []

    def _print_write_preview(path, exist_flag, is_main_flag):
        print(f"[translation_placment] writing -> {path}")
        print(f"  exist={exist_flag} is_main={is_main_flag}")

    if not unit.is_cyclic_merged:
        if unit.section == "src":
            f_name = to_snake_case(unit.file)
            if f_name == "main.rs":
                f_name = "main_1.rs"

            target_path = output / unit.section / f_name
            exist = os.path.exists(target_path)
            is_main = False

            print(f"[src] f_name={f_name}")
            print(f"[src] target_path={target_path}")
            print(f"[src] exist={exist}")
            
            # Prepare code with deduplicated use statements BEFORE opening file
            if unit.translated_code:
                code_to_write = remove_duplicate_uses_with_file(unit.translated_code, target_path)
                # Update unit.translated_code to match what's actually written to file
                unit.translated_code = code_to_write
            else:
                code_to_write = ""

            with open(target_path, "a") as f:
                _print_write_preview(target_path, exist, is_main)

                if not exist and unit.hint != "functions":
                    print("[src] inserting prelude: use crate::*;")
                    print("use crate::*;\n", file=f)

                if unit.hint == "functions":
                    if unit.key.startswith("main#"):
                        is_main = True
                        have_main.append(unit.key)
                        print(f"[functions] detected main fn: {unit.key}")

                    if not exist and not is_main:
                        print("[functions] inserting prelude: use crate::*;")
                        print("use crate::*;\n", file=f)

                    if not is_main:
                        print(f"[functions] appending function body to {target_path}")
                        print(code_to_write, file=f)
                    else:
                        if exist:
                            filename = to_snake_case(unit.file[:-3]) + "_main.rs"
                            main_path = output / unit.section / filename
                            print(f"[functions-main] file exists; writing main to {main_path}")

                            with open(main_path, "a") as ff:
                                print(f"use {output_in}::*;\nuse std::env;\n{unit.translated_code}", file=ff)

                            print(f"[functions-main] registering bin in Cargo.toml: name={unit.key[5:]} path=src/{filename}")
                            with open(output / "Cargo.toml", "a") as c:
                                print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{filename}\"", file=c)
                        else:
                            print(f"[functions-main] file new; writing main to {target_path}")
                            print(f"use {output_in}::*;\nuse std::env;\n{unit.translated_code}", file=f)

                            print(f"[functions-main] registering bin in Cargo.toml: name={unit.key[5:]} path=src/{f_name}")
                            with open(output / "Cargo.toml", "a") as c:
                                print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{f_name}\"", file=c)
                else:
                    print(f"[non-functions] appending translated_code to {target_path}")
                    print(f"{code_to_write}\n", file=f)

            if not exist and not is_main:
                lib_path = output / unit.section / "lib.rs"
                print(f"[lib.rs] updating {lib_path} with module={Path(f_name).stem}")
                with open(lib_path, "a") as lib:
                    print(f"pub mod {Path(f_name).stem};", file=lib)
                    print(f"pub use {Path(f_name).stem}::*;\n", file=lib)

        elif unit.section == "tests":
            filename = to_snake_case(unit.file) + ".rs"
            test_path = output / unit.section / filename
            print(f"[tests] writing -> {test_path}")

            with open(test_path, "a") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)

        elif unit.section == "examples":
            filename = to_snake_case(unit.file) + ".rs"
            ex_path = output / unit.section / unit.file / filename
            print(f"[examples] writing -> {ex_path}")

            with open(ex_path, "a") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)

    else:
        if unit.section == "src":
            f_name = to_snake_case(unit.file)
            if f_name == "main.rs":
                f_name = "main_1.rs"

            target_path = output / unit.section / f_name
            exist = os.path.exists(target_path)
            is_main = False

            print(f"[src-cyclic] f_name={f_name}")
            print(f"[src-cyclic] target_path={target_path}")
            print(f"[src-cyclic] exist={exist}")
            
            # Prepare code with deduplicated use statements BEFORE opening file
            if unit.translated_code:
                code_to_write = remove_duplicate_uses_with_file(unit.translated_code, target_path)
                # Update unit.translated_code to match what's actually written to file
                unit.translated_code = code_to_write
            else:
                code_to_write = ""

            with open(target_path, "a") as f:
                _print_write_preview(target_path, exist, is_main)

                if not exist and unit.hint != "functions":
                    print("[src-cyclic] inserting prelude: use crate::*;")
                    print("use crate::*;\n", file=f)

                if unit.hint == "functions":
                    if unit.key.startswith("main#"):
                        is_main = True
                        have_main.append(unit.key)
                        print(f"[functions-cyclic] detected main fn: {unit.key}")

                    if not exist and not is_main:
                        print("[functions-cyclic] inserting prelude: use crate::*;")
                        print("use crate::*;\n", file=f)

                    if not is_main:
                        print(f"[functions-cyclic] appending function body to {target_path}")
                        print(code_to_write, file=f)
                    else:
                        if exist:
                            filename = to_snake_case(unit.file[:-3]) + "_main.rs"
                            main_path = output / unit.section / filename
                            print(f"[functions-main-cyclic] file exists; writing main to {main_path}")

                            with open(main_path, "a") as ff:
                                print(f"use {output_in}::*;\nuse std::env;\n{unit.translated_code}", file=ff)

                            print(f"[functions-main-cyclic] registering bin in Cargo.toml: name={unit.key[5:]} path=src/{filename}")
                            with open(output / "Cargo.toml", "a") as c:
                                print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{filename}\"", file=c)
                        else:
                            print(f"[functions-main-cyclic] file new; writing main to {target_path}")
                            print(f"use {output_in}::*;\nuse std::env;\n{unit.translated_code}", file=f)

                            path_in_toml = to_snake_case(unit.file)
                            print(f"[functions-main-cyclic] registering bin in Cargo.toml: name={unit.key[5:]} path=src/{path_in_toml}")
                            with open(output / "Cargo.toml", "a") as c:
                                print(f"\n[[bin]]\nname=\"{unit.key[5:]}\"\npath=\"src/{path_in_toml}\"", file=c)
                else:
                    if code_to_write:
                        print(f"[non-functions-cyclic] appending translated_code to {target_path}")
                        for i, line in enumerate(code_to_write.splitlines(), 1):
                            if i <= 3:
                                print(f"  line{i}: {line[:120]}")
                            print(f"{line}", file=f)
                    print("", file=f)

            if not exist and not is_main:
                lib_path = output / unit.section / "lib.rs"
                print(f"[lib.rs-cyclic] updating {lib_path} with module={Path(f_name).stem}")
                with open(lib_path, "a") as lib:
                    print(f"pub mod {Path(f_name).stem};", file=lib)
                    print(f"pub use {Path(f_name).stem}::*;\n", file=lib)

        elif unit.section == "tests":
            filename = to_snake_case(unit.file) + ".rs"
            test_path = output / unit.section / filename
            print(f"[tests-cyclic] writing -> {test_path}")

            with open(test_path, "a") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)

        elif unit.section == "examples":
            filename = to_snake_case(unit.file) + ".rs"
            ex_path = output / unit.section / unit.file / filename
            print(f"[examples-cyclic] writing -> {ex_path}")

            with open(ex_path, "a") as f:
                print(f"use {output.stem}::*;", file=f)
                print(unit.translated_code, file=f)

    print("[translation_placment] calling ensure_file_import(output)")
    ensure_file_import(output)
    print("[translation_placment] done")
    print("=" * 80 + "\n")    
    # update_cargo_toml_name(cargo_toml_path, output_in)


USE_REGEX = re.compile(r"^\s*use\s+([^;]+);$")
COMMENT_REGEX = re.compile(r"//.*$")
# Simplified and more reliable regex for use statements
PURE_USE_REGEX = re.compile(r"^\s*use\s+[a-zA-Z_][\w:*{}(),\s]*;?\s*$")

def strip_comment(line: str) -> str:
    return COMMENT_REGEX.sub("", line).rstrip()

def split_top_level_commas(s: str) -> list[str]:
    parts, buf, depth = [], [], 0
    for ch in s:
        if ch == '{':
            depth += 1
            buf.append(ch)
        elif ch == '}':
            depth -= 1
            buf.append(ch)
        elif ch == ',' and depth == 0:
            part = ''.join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        parts.append(tail)
    return parts

def _expand_group(prefix: str, group: str) -> list[str]:
    group = group.strip().strip(';')
    if not group:
        return []
    
    if '{' in group:
        try:
            before, after_open = group.split('{', 1)
            if '}' not in after_open:
                return []
            inside, _ = after_open.rsplit('}', 1)
            before = before.strip()
            if prefix and before:
                new_prefix = f"{prefix}::{before.strip(':')}"
            elif before:
                new_prefix = before.strip(':')
            else:
                new_prefix = prefix
            out = []
            for item in split_top_level_commas(inside):
                out.extend(_expand_group(new_prefix, item))
            return out
        except ValueError:

            return []
    
    item = group.strip().strip('{}').strip()
    if not item:
        return []
    if item == 'self':
        return [f"use {prefix};"] if prefix else []
    if prefix:
        return [f"use {prefix}::{item};"]
    return [f"use {item};"]

def iter_expanded_uses(line: str) -> list[str]:
    clean = strip_comment(line).strip()
    m = USE_REGEX.match(clean)
    if not m:
        return []
    remainder = m.group(1).strip().strip(';')
    remainder = re.sub(r"\s*::\s*", "::", remainder)
    

    if not remainder or remainder.endswith('::'):
        return []
    

    if '{' in remainder:
        brace_count = remainder.count('{') - remainder.count('}')
        if brace_count != 0:
            return []
        return _expand_group("", remainder)
    else:
        return [f"use {remainder};"]

def extract_use_statements_from_string(code):
    """
    Extract all use statements from a code string.
    Returns a set of normalized use statements.
    """
    if not code:
        return set()
    
    use_statements = set()
    for line in code.splitlines():
        stripped = line.strip()
        if re.match(r'^\s*use\s+.*;', stripped):
            expanded = iter_expanded_uses(stripped)
            if not expanded:
                normalized = re.sub(r'\s+', ' ', stripped)
                use_statements.add(normalized)
                continue
            for use_line in expanded:
                normalized = re.sub(r'\s+', ' ', use_line.strip())
                use_statements.add(normalized)
    
    return use_statements

def deduplicate_uses_against_content(code_block, context_content):
    """
    Remove use statements from code_block that exist in context_content.
    Args:
        code_block: The code string to be written/fixed
        context_content: The content to check against (existing code in file excluding the part being replaced)
    Returns:
        Code block with duplicate use statements removed
    """
    if not code_block:
        return code_block
    
    existing_uses = extract_use_statements_from_string(context_content)
    
    lines = code_block.splitlines()
    filtered_lines = []
    
    for line in lines:
        stripped = line.strip()
        if re.match(r'^\s*use\s+.*;', stripped):
            expanded = iter_expanded_uses(stripped)
            if not expanded:
                normalized = re.sub(r'\s+', ' ', stripped)
                if normalized not in existing_uses:
                    filtered_lines.append(line)
                continue
            for use_line in expanded:
                normalized = re.sub(r'\s+', ' ', use_line.strip())
                if normalized not in existing_uses:
                    filtered_lines.append(use_line)
            # Skip if it already exists in context
        else:
            filtered_lines.append(line)
    
    return '\n'.join(filtered_lines)

def remove_duplicate_uses_with_file(code_block, file_path, exclude_code=None):
    """
    Remove use statements from code_block that already exist in the target file.
    This prevents duplicate use statements when writing to the file.
    
    Args:
        code_block: The code string to be written
        file_path: Path to the target file
        exclude_code: Code that is currently in the file but will be replaced/removed.
                      Uses in this code should not be counted as "existing" for deduplication.
    """
    if not code_block:
        return code_block
    
    file_content = ""
    if os.path.exists(file_path):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                file_content = f.read()
            
            if exclude_code and exclude_code in file_content:
                # Remove the code being replaced from consideration
                file_content = file_content.replace(exclude_code, "", 1)
        except Exception as e:
            print(f"Warning: Could not read {file_path} for use deduplication: {e}")
            return code_block
            
    return deduplicate_uses_against_content(code_block, file_content)

def get_all_rs_files(output_path):
    """
    Recursively find all .rs files in the given directory.
    """
    # Use glob with recursive=True to match all .rs files in subdirectories
    return glob.glob(os.path.join(output_path, '**', '*.rs'), recursive=True)

def deduplicate_use_in_string(code):
    """
    Remove duplicate use statements in a code string.
    Preserves order of first occurrence.
    Returns the deduplicated code.
    """
    if not code:
        return code
    
    lines = code.splitlines()
    use_statements = []
    non_use_lines = []
    seen_uses = set()
    
    for line in lines:
        stripped = line.strip()
        # Check if it's a use statement
        if re.match(r'^\s*use\s+.*;', stripped):
            expanded = iter_expanded_uses(stripped)
            if not expanded:
                normalized = re.sub(r'\s+', ' ', stripped)
                if normalized not in seen_uses:
                    seen_uses.add(normalized)
                    use_statements.append(line)
                continue
            for use_line in expanded:
                normalized = re.sub(r'\s+', ' ', use_line.strip())
                if normalized not in seen_uses:
                    seen_uses.add(normalized)
                    use_statements.append(use_line)
        else:
            non_use_lines.append(line)
    
    # Reconstruct with deduplicated use statements
    return '\n'.join(use_statements + non_use_lines)

def deduplicate_use_in_file(file_path):
    """
    Remove duplicate use statements in a single Rust file.
    Preserves order of first occurrence.
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        new_content = deduplicate_use_in_string(content)
        
        # Only write if content changed
        if new_content != content:
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            return True
        return False
    except Exception as e:
        print(f"Error deduplicating use statements in {file_path}: {e}")
        return False

def read_file(file_path):
    """
    Read the content of a file and return it as a string.
    """
    with open(file_path, 'r', encoding='utf-8') as f:
        return f.read()

def fix_missing_dependencies(output_path: str, error_output: str, unresolved_crates: set,unit):
    """
    Inspect the cargo-check error output for unresolved imports
    and automatically add any missing crates to Cargo.toml
    using a version suggested by an LLM.
    """

    cargo_toml_path = os.path.join(output_path, "Cargo.toml")
    for crate_name in unresolved_crates:
        add_dependency_to_cargo_toml(cargo_toml_path, crate_name)
USE_RE = re.compile(r'^\s*use\s+.*;$', re.M)

def extract_use_block(text: str) -> str:
    return "\n".join(m.group(0) for m in USE_RE.finditer(text))

def llm_rewrite_use_block(use_block: str, error_output: str) -> str:

    prompt = (
        "Below is a block of Rust `use` statements followed by compiler error messages.\n\n"
        "==== USE BLOCK ====\n"
        f"{use_block}\n"
        "==== COMPILER ERRORS ====\n"
        f"{error_output}\n\n"
        "Task:\n"
        "Rewrite the Rust `use` statements to fix the compiler errors only if the use statements are incorrect.\n"
        "If the use statements do not need to be changed, output them unchanged.\n"
        "Return ONLY the **full**, corrected use block.\n"
        "If nothing should change, return the original block verbatim."
    )
    
    try:
        response = get_llm_client().chat.completions.create(
            model=get_llm_config().model,
            max_completion_tokens=get_max_output_tokens(get_llm_config().model),
            messages=[
                {"role": "user", "content": prompt}],
            stream=False,
            temperature=0.1,
        )
        
        # Extract token usage information
        input_tokens, output_tokens = extract_token_usage(response)
        
        # Record successful prompt call for use block rewrite
        llm_stats.record_prompt("use_block_rewrite", True, input_tokens, output_tokens)
        print(f"[USE_BLOCK] Rewrite successful - Input: {input_tokens} tokens, Output: {output_tokens} tokens")
        
        # Parse and return the response content
        content = response.choices[0].message.content
        rust_code = extract_rust_code(content)

        new_block = rust_code         
        return new_block
        
    except Exception as e:
        # Record failed prompt call for use block rewrite
        llm_stats.record_prompt("use_block_rewrite", False, 0, 0)
        print(f"[USE_BLOCK] Rewrite failed: {e}")
        return use_block  # Return original block on failure

def rewrite_single_file(file_path: str | Path, new_use_block: str) -> bool:
    p = Path(file_path)          
    text = p.read_text(encoding="utf-8")
    old_block = "\n".join(m.group(0) for m in USE_RE.finditer(text))

    if old_block == new_use_block:
        return False
    
    new_use_block = fix_concatenated_use_statements(new_use_block)

    text = USE_RE.sub("", text)
    text = f"{new_use_block}\n{text.lstrip()}"
    p.write_text(text, encoding="utf-8")
    return True

def fix_concatenated_use_statements(use_block: str) -> str:
    import re
    pattern = r'(use\s+[^;]+;)\s*(use\s+[^;]+;)'
    
    def replace_func(match):
        return f"{match.group(1)}\n{match.group(2)}"
    
    fixed = use_block
    while True:
        new_fixed = re.sub(pattern, replace_func, fixed)
        if new_fixed == fixed:
            break
        fixed = new_fixed
    
    return fixed

def load_translations(output_path):
    """
    Load the translations from the output file and reconstruct the translation_sequence.

    Args:
        output_path (str): Path to the file where fragments were saved.

    Returns:
        dict: A dictionary where each key is the unit name (file name), and the value is the TranslationUnit.
    """
    translation_sequence = {}

    with open(output_path, "r") as f:
        content = f.read()

    # Split the content by the separator "#############################"
    sections = content.split("#############################")

    for section in sections:
        # Skip empty sections that might exist from extra line breaks
        if not section.strip():
            continue
        
        # Try to extract the section and file information
        lines = section.strip().splitlines()
        
        # Extract the file info from the first line (e.g., FILE: --src/genann_actfun.rs--)
        if lines:
            file_info = lines[0]
            # Safely split and extract the file section and file name
            try:
                file_name = file_info.split(" --")[1].split("--")[0].strip()
            except IndexError:
                continue  # Skip any sections that don't match the expected format

            # Assuming the translated code starts from the second line onward
            translated_code = "\n".join(lines[1:])
            
            # Create a new TranslationUnit (or use a simple dictionary structure)
            translation_unit = TranslationUnit()
            translation_unit.translated_code = translated_code
            translation_sequence[file_name] = translation_unit

    return translation_sequence

def parse_rustc_errors(error_output: str):
    """
    Extracts Rust error codes (e.g., E0599, E0608) from the cargo check output.
    """
    pattern = r'error\[(E\d+)\]:'
    errors = re.findall(pattern, error_output)
    return list(set(errors)) # Return unique error codes

def get_embedding_for_icl(code_snippet: str, tokenizer, model, device, max_length=512):
    if not tokenizer or not model:
        return None
    try:
        inputs = tokenizer.encode(
            code_snippet,
            return_tensors="pt",
            max_length=max_length,
            truncation=True
        ).to(device)
        with torch.no_grad():
            # model's output is a tuple, embedding is usually the first element or 'last_hidden_state'
            # For Salesforce/codet5p-110m-embedding, it's the first element.
            outputs = model(inputs)
            embedding = outputs[0].detach().cpu().numpy()
        return embedding
    except Exception as e:
        print(f"Error generating embedding: {e}")
        return None

def retrieve_icl_example(current_error_codes, current_translated_code, icl_jsonl_path, tokenizer, model, device):
    if not tokenizer or not model or not EMB_TOKENIZER or not EMB_MODEL: # Check global init too
        print("Embedding model not available for ICL retrieval.")
        return None
    icl_examples = []
    try:
        with jsonlines.open(icl_jsonl_path, 'r') as reader:
            for obj in reader:
                icl_examples.append(obj)
    except FileNotFoundError:
        print(f"ICL file not found: {icl_jsonl_path}")
        return None
    except Exception as e:
        print(f"Error reading ICL file {icl_jsonl_path}: {e}")
        return None

    if not icl_examples:
        print("No examples found in ICL file.")
        return None

    relevant_examples = []
    if not current_error_codes:
        print("No current error codes provided for ICL retrieval by error number.")
    else:
        for ex in icl_examples:
            ex_err_num = ex.get("error number")
            if ex_err_num and ex_err_num in current_error_codes:
                relevant_examples.append(ex)

    if not relevant_examples:
        print(f"No ICL examples found for error codes: {current_error_codes}")
        return None

    current_code_embedding = get_embedding_for_icl(current_translated_code, tokenizer, model, device)
    if current_code_embedding is None:
        print("Failed to generate embedding for current code, cannot perform similarity search.")
        return None
        
    # If only one relevant example by error code, return it directly
    if len(relevant_examples) == 1:
        print(f"Retrieved 1 ICL example by error code: {relevant_examples[0].get('error number')}")
        return relevant_examples[0]

    best_example = None
    max_similarity = -2.0 # Initialize with a value lower than possible cosine similarity

    for ex in relevant_examples:
        icl_erroneous_code = ex.get("icl errorneous code")
        if not icl_erroneous_code:
            continue
        
        ex_embedding = get_embedding_for_icl(icl_erroneous_code, tokenizer, model, device)
        if ex_embedding is None:
            continue

        try:
            similarity = cosine_similarity(current_code_embedding.reshape(1, -1), ex_embedding.reshape(1, -1))[0][0]
            if similarity > max_similarity:
                max_similarity = similarity
                best_example = ex
        except Exception as e:
            print(f"Error computing similarity for ICL example: {e}")
            continue
            
    if best_example:
        print(f"Retrieved ICL example for error(s) {current_error_codes} with similarity: {max_similarity:.4f}")
    else:
        print(f"Could not find a suitable ICL example by embedding similarity for error(s) {current_error_codes} among {len(relevant_examples)} candidates.")
        # Fallback: if multiple examples match by error but embedding fails for all, return the first one.
        if relevant_examples:
            print("Falling back to the first example matching error codes.")
            return relevant_examples[0]
            
    return best_example

# Helper to read full file content (you might have this already)
def read_file_content_helper(file_path):
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        print(f"Error reading file {file_path}: {e}")
        return "" # Return empty string on error
