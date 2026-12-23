import os
import json
import jsonlines
from transformers import AutoModel, AutoTokenizer
import torch
from sklearn.metrics.pairwise import cosine_similarity

LANGUAGE = "Rust"
PATH_TO_JSONL = f"functions.jsonl"
QUERY_FILE = f"query_function.jsonl"
OUT_DIR = "DoubleSort"
OUT_JSONL = f"{OUT_DIR}/jsonl"
OUT_TXT = f"{OUT_DIR}/txt"
NUM_TOP_RESULTS = 1

# Load CodeT5 model and tokenizer
checkpoint = "Salesforce/codet5p-110m-embedding"
device = "cuda" if torch.cuda.is_available() else "cpu"
tokenizer = AutoTokenizer.from_pretrained(checkpoint, trust_remote_code=True)
model = AutoModel.from_pretrained(checkpoint, trust_remote_code=True).to(device)

import re

def parse_rustc_errors(error_output: str):
    """
    
    Extracts only the Rust error codes (e.g., E0599, E0608) from the `cargo check` output.
    
    For example, given an error line like:
    'error[E0599]: no method named `foo` found for type ...'
    this function will return ['E0599'] for that line.
    
    If multiple errors appear in the output, it will return a list of all matches.
    """
    # Regex explanation:
    #  - ^? Not strictly necessary, we can just search anywhere in the line
    #  - error\[: matches literal "error["
    #  - (E\d+): captures "E" followed by one or more digits (e.g., E0599)
    #  - \]: matches "]:"
    
    pattern = r'error\[(E\d+)\]:'
    # Find all occurrences of the pattern in the entire error output string
    errors = re.findall(pattern, error_output)
    return errors

def get_embedding(function_code, max_length=512):
    inputs = tokenizer.encode(
        function_code,
        return_tensors="pt",
        max_length=max_length,
        truncation=True  
    ).to(device)
    with torch.no_grad():
        embedding = model(inputs)[0].detach().cpu().numpy()
    return embedding

def load_functions(jsonl_path):
    functions = []
    with jsonlines.open(jsonl_path, 'r') as reader:
        for obj in reader:
            obj['embedding'] = get_embedding(obj["function"]).tolist()  
            functions.append(obj)
    return functions

def label_similarity(list1, list2):
    set1, set2 = set(list1), set(list2)
    intersection = set1.intersection(set2)
    union = set1.union(set2)
    return len(intersection) / len(union) if union else 0

def retrieve_by_labels_and_embeddings(query_label, query_function, all_functions, num_top_results=1):
    """
    Given a single label or list of labels (`query_label`), a function string (`query_function`), 
    and a list of functions (`all_functions`), returns up to `num_top_results` best-matching functions 
    (exact label matches first, then similar labels if needed).
    
    :param query_label:        The label(s) for the query function (str or list of str)
    :param query_function:     The function text/string we want to compare
    :param all_functions:      List of function objects, each with fields like {"label": [...], "embedding": [...], ...}
    :param num_top_results:    Number of top results to return
    :return:                   List of the top matching function objects
    """
    # If query_label is a single string, make it a list or set for consistency
    if isinstance(query_label, str):
        query_labels = {query_label}
    else:
        query_labels = set(query_label)

    # Compute the query embedding once
    query_embedding = get_embedding(query_function).tolist()

    # First, retrieve any function whose labels match the query's labels exactly
    exact_matches = [func for func in all_functions if set(func["label"]) == query_labels]

    # Sort the exact matches by cosine similarity
    sorted_exact_matches = sorted(
        exact_matches,
        key=lambda func: cosine_similarity([query_embedding], [func["embedding"]])[0][0],
        reverse=True
    )

    # If we have enough exact matches, slice off the top N and return
    if len(sorted_exact_matches) >= num_top_results:
        final_functions = sorted_exact_matches[:num_top_results]
    else:
        # Otherwise, we need more results from "similar" matches
        remaining_needed = num_top_results - len(sorted_exact_matches)
        # Sort the other functions by (1) label similarity, (2) embedding similarity
        similar_functions = sorted(
            (func for func in all_functions if func not in exact_matches),
            key=lambda func: (
                label_similarity(query_labels, func["label"]),
                cosine_similarity([query_embedding], [func["embedding"]])[0][0]
            ),
            reverse=True
        )
        top_similar_functions = similar_functions[:remaining_needed]
        final_functions = sorted_exact_matches + top_similar_functions

    return final_functions

def save_results(results):
    if not os.path.exists(OUT_JSONL):
        os.makedirs(OUT_JSONL)
    if not os.path.exists(OUT_TXT):
        os.makedirs(OUT_TXT)

    jsonl_path = os.path.join(OUT_JSONL, "retrieval_by_labels_embeddings.jsonl")
    with jsonlines.open(jsonl_path, 'w') as writer:
        for result in results:
            writer.write(result)

    for i, result in enumerate(results, start=1):
        txt_file_path = os.path.join(OUT_TXT, f"{i}.txt")
        with open(txt_file_path, 'w', encoding='utf-8') as f:
            f.write("--- Query Function ---\n")
            f.write("Code:\n")
            f.write(f"{result['query_function']['function']}\n\n")
            f.write(f"Labels      : {', '.join(result['query_function'].get('label', []))}\n")
            f.write(f"Token Count : {result['query_function'].get('token_num', 'N/A')}\n")
            f.write(f"Repository  : {result['query_function'].get('repo', 'N/A')}\n")
            f.write("\n===========================\n\n")

            for j, func_data in enumerate(result['top_functions'], start=1):
                f.write(f"--- Function {j} ---\n")
                f.write("Code:\n")
                f.write(f"{func_data['function']}\n\n")
                f.write(f"Labels      : {', '.join(func_data.get('label', []))}\n")
                f.write(f"Token Count : {func_data.get('token_num', 'N/A')}\n")
                f.write(f"Repository  : {func_data.get('repo', 'N/A')}\n")
                f.write("\n===========================\n\n")

def main():
    all_functions = load_functions(PATH_TO_JSONL)
    query_functions = load_functions(QUERY_FILE)
    
    retrieval_results = retrieve_by_labels_and_embeddings(query_functions, all_functions)
    
    save_results(retrieval_results)
    print("Retrieval complete. Results saved to JSONL and TXT files.")

if __name__ == "__main__":
    main()
