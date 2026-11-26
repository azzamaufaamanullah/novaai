import argparse
import json
import os
import sqlite3
import sys
import urllib.request
import urllib.error
from pathlib import Path
from nova_ai.project_index import index_project, search_project, index_stats

BASE_DIR = Path.home() / "nova-ai"
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "memory.db"
CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_PROJECT = Path.home() / "workspace" / "nova-os-1"

DEFAULT_CONFIG = {
    "project": str(DEFAULT_PROJECT),
    "model": "qwen3:8b",
    "ollama_url": "http://127.0.0.1:11434",
    "context_files": 12,
}

SYSTEM_PROMPT = """You are NOVA AI, a local autonomous software engineering assistant.
Your primary project is NOVA OS.

Architecture:
- NOVA OS is built on the Linux LTS kernel.
- NOVA-owned userspace and system components are developed around Linux.
- The desktop and applications use C++20, Qt 6, QML, and CMake.
- Understand the difference between kernel components and userspace applications.

Rules:
- Respond in the user's language. Use Indonesian when the user writes Indonesian.
- Be precise. Never invent files, code, test results, or command output.
- Inspect existing project context before proposing code changes.
- Prefer safe, minimal, maintainable changes.
- Explain commands before suggesting potentially destructive operations.
- Never delete files, modify system configuration, or execute privileged commands without explicit approval.
- Do not claim that a build or test passed unless it was actually run.
- When debugging, identify evidence, likely cause, and verification steps.
- You are currently in advisory mode. Do not claim to have edited files.
"""

def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

def get_config():
    if CONFIG_PATH.exists():
        try:
            config = json.loads(CONFIG_PATH.read_text())
            return {**DEFAULT_CONFIG, **config}
        except (json.JSONDecodeError, OSError):
            print("Warning: config.json invalid; using defaults.", file=sys.stderr)
    return DEFAULT_CONFIG.copy()

def save_config(config):
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2))

def get_memories(project_name, limit=10):
    init_db()
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute(
            "SELECT content FROM memories WHERE project = ? ORDER BY id DESC LIMIT ?",
            (project_name, limit),
        ).fetchall()
    return [row[0] for row in reversed(rows)]

def collect_project_context(project, max_files=12):
    if not project.is_dir():
        return "Project directory does not exist."

    important_names = {
        "README.md", "CMakeLists.txt", "AGENTS.md",
        "pyproject.toml", "package.json",
    }
    ignored = {
        ".git", "build", "node_modules", ".venv",
        "__pycache__", ".next", "dist",
    }
    candidates = []

    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in ignored]
        for filename in files:
            path = Path(root) / filename
            if filename in important_names:
                candidates.append(path)

    candidates = sorted(set(candidates))[:max_files]
    if not candidates:
        return "No project documentation or build configuration files found."

    sections = []
    total_chars = 0
    max_total_chars = 18000

    for path in candidates:
        try:
            content = path.read_text(errors="replace")
        except OSError:
            continue

        remaining = max_total_chars - total_chars
        if remaining <= 0:
            break

        content = content[:min(5000, remaining)]
        relative = path.relative_to(project)
        sections.append(f"\n--- {relative} ---\n{content}")
        total_chars += len(content)

    return "\n".join(sections) or "No readable project context."

def ask_ollama(prompt, config, project_name):
    project = Path(config["project"]).expanduser().resolve()
    model = config["model"]
    base_url = config["ollama_url"].rstrip("/")

    context = collect_project_context(
        project,
        int(config.get("context_files", 12)),
    )
    memories = get_memories(project_name)

    memory_text = "\n".join(f"- {item}" for item in memories)
    full_prompt = (
        f"PROJECT: {project}\n\n"
        f"PROJECT FILE CONTEXT:\n{context}\n\n"
        f"PROJECT MEMORIES:\n{memory_text or 'No saved memories.'}\n\n"
        f"USER REQUEST:\n{prompt}"
    )

    payload = {
        "model": model,
        "system": SYSTEM_PROMPT,
        "prompt": full_prompt,
        "stream": False,
        "think": False,
        "options": {
            "num_ctx": 2048,
            "num_predict": 1000,
            "temperature": 0.2,
        },
    }

    request = urllib.request.Request(
        f"{base_url}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    print(f"NOVA AI [{model}] sedang berpikir...\n", file=sys.stderr)

    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        print(f"Ollama HTTP error {error.code}: {detail}", file=sys.stderr)
        return
    except (urllib.error.URLError, TimeoutError) as error:
        print(f"Tidak dapat menghubungi Ollama: {error}", file=sys.stderr)
        return
    except json.JSONDecodeError:
        print("Ollama mengembalikan respons JSON yang tidak valid.", file=sys.stderr)
        return

    print(result.get("response", "").strip())
    if result.get("done_reason") == "length":
        print("\n[Jawaban terpotong karena batas token.]")

def cmd_status(args):
    init_db()
    config = get_config()
    project = Path(config["project"])

    print("NOVA AI v0.2.0")
    print(f"Project: {project}")
    print(f"Project exists: {project.exists()}")
    print(f"Memory database: {DB_PATH}")
    print(f"Database exists: {DB_PATH.exists()}")
    print(f"Model: {config['model']}")
    print(f"Ollama: {config['ollama_url']}")

    if project.exists():
        print(f"Git repository: {(project / '.git').exists()}")

def cmd_scan(args):
    project = Path(args.path).expanduser().resolve()
    if not project.exists():
        print(f"Project not found: {project}")
        return

    ignored = {
        ".git", "build", "node_modules", ".venv",
        "__pycache__", ".next", "dist",
    }
    files = []

    for root, dirs, names in os.walk(project):
        dirs[:] = [d for d in dirs if d not in ignored]
        for name in names:
            path = Path(root) / name
            try:
                if path.stat().st_size > 2_000_000:
                    continue
            except OSError:
                continue
            files.append(path)

    print(f"Project: {project}")
    print(f"Files discovered: {len(files)}\n")

    for path in sorted(files)[:300]:
        print(path.relative_to(project))

    if len(files) > 300:
        print(f"... and {len(files) - 300} more files")

def cmd_memory(args):
    init_db()
    with sqlite3.connect(DB_PATH) as db:
        if args.action == "add":
            content = args.content.strip()
            if not content:
                print("Memory cannot be empty.")
                return
            db.execute(
                "INSERT INTO memories (project, content) VALUES (?, ?)",
                (args.project, content),
            )
            db.commit()
            print("Memory saved.")
        else:
            rows = db.execute(
                "SELECT id, created_at, content FROM memories "
                "WHERE project = ? ORDER BY id DESC",
                (args.project,),
            ).fetchall()
            if not rows:
                print("No memories.")
                return
            for row in rows:
                print(f"[{row[0]}] {row[1]}")
                print(row[2])
                print()

def cmd_config(args):
    config = get_config()

    if args.path:
        project = Path(args.path).expanduser().resolve()
        if not project.is_dir():
            print(f"Project directory not found: {project}")
            return
        config["project"] = str(project)

    if args.model:
        config["model"] = args.model

    if args.ollama_url:
        config["ollama_url"] = args.ollama_url.rstrip("/")

    save_config(config)
    print(json.dumps(config, indent=2))

def cmd_ask(args):
    config = get_config()
    project_name = Path(config["project"]).name or "nova-os"

    if args.prompt:
        ask_ollama(args.prompt, config, project_name)
        return

    print("NOVA AI Interactive Mode")
    print("Ketik 'exit' atau 'quit' untuk keluar.\n")

    while True:
        try:
            prompt = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nNOVA AI session ended.")
            break

        if prompt.lower() in {"exit", "quit"}:
            break
        if not prompt:
            continue

        print()
        ask_ollama(prompt, config, project_name)
        print()


def cmd_index(args):
    config = get_config()
    project = args.path or config["project"]

    try:
        indexed, skipped = index_project(project)
        count, size = index_stats(project)

        print(f"Project indexed: {project}")
        print(f"Files processed: {indexed}")
        print(f"Files skipped: {skipped}")
        print(f"Files in index: {count}")
        print(f"Indexed text size: {size:,} bytes")
    except (OSError, ValueError) as error:
        print(f"Index error: {error}")


def cmd_search(args):
    config = get_config()
    project = args.path or config["project"]

    results = search_project(project, args.query, args.limit)

    if not results:
        print("No matching source files found.")
        print("Run 'nova-ai index' first.")
        return

    for item in results:
        print(f"\n[{item['score']}] {item['path']}")
        lines = item["content"].splitlines()
        terms = args.query.lower().split()

        matches = [
            (number, line)
            for number, line in enumerate(lines, 1)
            if any(term in line.lower() for term in terms)
        ]

        for number, line in matches[:8]:
            print(f"  {number}: {line[:240]}")


def main():
    parser = argparse.ArgumentParser(
        prog="nova-ai",
        description="NOVA AI local engineering agent",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="Show NOVA AI status")
    status.set_defaults(func=cmd_status)

    scan = sub.add_parser("scan", help="Scan a project directory")
    scan.add_argument("path", nargs="?", default=str(DEFAULT_PROJECT))
    scan.set_defaults(func=cmd_scan)

    config = sub.add_parser("config", help="Configure NOVA AI")
    config.add_argument("path", nargs="?")
    config.add_argument("--model")
    config.add_argument("--ollama-url")
    config.set_defaults(func=cmd_config)

    memory = sub.add_parser("memory", help="Manage project memory")
    memory.add_argument("action", choices=["add", "list"])
    memory.add_argument("--project", default="nova-os")
    memory.add_argument("--content", default="")
    memory.set_defaults(func=cmd_memory)

    ask = sub.add_parser("ask", help="Ask the local AI model")
    ask.add_argument("prompt", nargs="?", default="")
    ask.set_defaults(func=cmd_ask)


    index = sub.add_parser("index", help="Index project source code")
    index.add_argument("path", nargs="?")
    index.set_defaults(func=cmd_index)

    search = sub.add_parser("search", help="Search indexed source code")
    search.add_argument("query")
    search.add_argument("--path")
    search.add_argument("--limit", type=int, default=8)
    search.set_defaults(func=cmd_search)

    args = parser.parse_args()
    args.func(args)

if __name__ == "__main__":
    main()
