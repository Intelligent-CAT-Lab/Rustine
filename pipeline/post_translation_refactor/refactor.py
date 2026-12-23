"""Refactor existing Rust units in the persisted translation order."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def _save_json(path, data):
    """Replace a checkpoint atomically, preserving translation unit order."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, indent=4)
            handle.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _cargo_check(project):
    result = subprocess.run(
        ["cargo", "check"], cwd=project, capture_output=True, text=True,
    )
    return result.returncode == 0, result.stderr


def _rust_files(project):
    for root, directories, files in os.walk(project, followlinks=False):
        directories[:] = sorted(
            name for name in directories
            if name not in ("target", ".git") and not (Path(root) / name).is_symlink()
        )
        for name in sorted(files):
            path = Path(root) / name
            if path.suffix == ".rs" and not path.is_symlink():
                yield path


def _locate_unit(project, code):
    matches = []
    for path in _rust_files(project):
        content = path.read_text(encoding="utf-8")
        count = content.count(code)
        if count:
            matches.append((path, content, count))
    if len(matches) != 1 or matches[0][2] != 1:
        raise ValueError(
            "Expected one exact occurrence of translated_code in project Rust files; "
            f"found {sum(match[2] for match in matches)}. The unit may be out of sync or ambiguous."
        )
    return matches[0][:2]


def build_refactoring_prompt(name, unit, sequence, instructions="", diagnostics="",
                             previous_attempt=""):
    dependencies = "\n\n".join(
        f"[{dependency}]\n{sequence[dependency].get('translated_code', '')}"
        for dependency in unit.get("dependent", [])
        if dependency in sequence and dependency != name
    )
    return f"""Refactor the existing Rust translation unit below.
Improve readability, simplify redundant code, and use idiomatic Rust where behavior is preserved.
Work on the existing Rust implementation; the C source is a semantic reference.

Requirements:
- Preserve observable behavior, error handling, numerical behavior, and side effects.
- Preserve item names, visibility, function signatures, struct/enum fields and layout,
  trait implementations, FFI interfaces, and all interfaces used by other units.
- Keep existing imports available to other units. Do not add crate dependencies.
- Do not introduce unsafe code, placeholders, omitted implementations, or change tests/assertions.
- Return only the complete replacement for this unit in one fenced rust code block.
  Include every item belonging to this unit, including helpers and imports.
- Dependencies are read-only context. Some have already been refactored in this pass.
  Do not include their definitions in the replacement.
- If no useful refactoring is possible, return the original Rust unit unchanged.

Additional refactoring instructions:
{instructions or 'No additional instructions.'}

Unit: {name}
Original C reference:
```c
{unit.get('source_code') or '(not available)'}
```

Latest Rust dependencies:
{dependencies or '(none)'}

Existing Rust unit to refactor:
```rust
{unit['translated_code']}
```

Previous rejected refactoring (if any):
{previous_attempt or '(none)'}

Feedback on the previous attempt (if any):
{diagnostics or '(none)'}
"""


def _request_refactoring(prompt):
    # Lazy imports keep project/checkpoint handling independent of the ML stack.
    from translation.llm_config import get_llm_client, get_llm_config

    config = get_llm_config()
    response = get_llm_client().chat.completions.create(
        model=config.model,
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=config.output_tokens_for(config.model),
        temperature=0.1,
    )
    choice = response.choices[0]
    if choice.finish_reason != "stop":
        raise ValueError(f"Incomplete refactoring response: {choice.finish_reason}")
    content = choice.message.content or ""
    blocks = re.findall(r"```(?:rust)?[ \t]*\n(.*?)```", content, flags=re.DOTALL)
    if len(blocks) != 1 or not blocks[0].strip():
        raise ValueError("Expected exactly one nonempty Rust code block.")
    usage = response.usage
    return blocks[0].strip(), {
        "model": config.model,
        "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
    }


def refactor_project(project, *, instructions="", max_attempts=3):
    """Refactor in place, accepting each unit only after a successful cargo check.

    JSON object insertion order is the original translation order. Cyclic merged
    units remain a single unit, just as they are in the translation sequence.
    """
    project = Path(project).resolve()
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive.")
    sequence_path = project / "translation.json"
    if not sequence_path.is_file() or not (project / "Cargo.toml").is_file():
        raise ValueError("The project must contain Cargo.toml and translation.json.")
    sequence = json.loads(sequence_path.read_text(encoding="utf-8"))
    if not isinstance(sequence, dict) or not all(isinstance(unit, dict) for unit in sequence.values()):
        raise ValueError("translation.json must contain an ordered object of translation units.")
    ok, diagnostics = _cargo_check(project)
    if not ok:
        raise RuntimeError(f"Post-translation refactoring requires a compiling project:\n{diagnostics}")

    report = {}
    report_path = project / "post_refactoring.json"
    for name, unit in sequence.items():
        original = unit.get("translated_code") or ""
        entry = {"status": "pending", "original_code": original, "attempts": []}
        report[name] = entry
        if not original.strip() or unit.get("hint") is None or unit.get("is_ffi", False):
            entry.update(status="skipped", reason="No translated code, no translation kind, or FFI unit.")
            _save_json(report_path, report)
            continue
        try:
            path, original_file = _locate_unit(project, original)
        except ValueError as exc:
            entry.update(status="skipped", reason=str(exc))
            _save_json(report_path, report)
            print(f"[post-refactor] {name}: skipped ({exc})")
            continue
        entry["file"] = str(path.relative_to(project))
        _save_json(report_path, report)
        feedback = ""
        previous_attempt = ""
        for attempt in range(1, max_attempts + 1):
            print(f"[post-refactor] {name}: attempt {attempt}/{max_attempts}")
            prompt = build_refactoring_prompt(name, unit, sequence, instructions, feedback, previous_attempt)
            attempt_info = {}
            entry["attempts"].append(attempt_info)
            try:
                candidate, usage = _request_refactoring(prompt)
                attempt_info.update(usage)
                if not candidate.strip():
                    raise ValueError("Empty refactoring candidate.")
                if candidate.strip() == original.strip():
                    entry["status"] = "unchanged"
                    break
                previous_attempt = candidate
                accepted = False
                try:
                    path.write_text(original_file.replace(original, candidate, 1), encoding="utf-8")
                    ok, feedback = _cargo_check(project)
                    if ok:
                        unit["translated_code"] = candidate
                        _save_json(sequence_path, sequence)
                        accepted = True
                        entry["status"] = "refactored"
                finally:
                    # Also restore the unit on interruption or a checkpoint failure.
                    if not accepted:
                        path.write_text(original_file, encoding="utf-8")
                        unit["translated_code"] = original
                if accepted:
                    break
                attempt_info["error"] = feedback
            except Exception as exc:
                feedback = str(exc)
                attempt_info["error"] = feedback
        else:
            entry["status"] = "failed"
        _save_json(report_path, report)
        print(f"[post-refactor] {name}: {entry['status']}")
    return report


def copy_and_refactor_project(source, output, **kwargs):
    """Run a standalone pass on a new copy, retaining the original project."""
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists() or output == source or source in output.parents:
        raise ValueError("Output must be a new directory outside the input project.")
    if not (source / "translation.json").is_file() or not (source / "Cargo.toml").is_file():
        raise ValueError("The input project must contain Cargo.toml and translation.json.")
    shutil.copytree(source, output, ignore=shutil.ignore_patterns("target", ".git"), symlinks=True)
    return refactor_project(output, **kwargs)
