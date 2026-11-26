import os
import sqlite3
from pathlib import Path

DB_PATH = Path.home() / "nova-ai" / "data" / "memory.db"

EXTENSIONS = {
    ".cpp", ".c", ".h", ".hpp", ".cc",
    ".qml", ".py", ".cmake", ".txt",
    ".md", ".json", ".toml", ".yml",
    ".yaml", ".sh",
}

IGNORED_DIRS = {
    ".git", "build", "node_modules", ".venv",
    "__pycache__", ".next", "dist",
}

MAX_FILE_SIZE = 500_000


def init_index():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS source_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                path TEXT NOT NULL,
                content TEXT NOT NULL,
                modified REAL NOT NULL,
                UNIQUE(project, path)
            )
        """)


def index_project(project_path):
    project = Path(project_path).expanduser().resolve()

    if not project.is_dir():
        raise FileNotFoundError(f"Project not found: {project}")

    init_index()
    indexed = 0
    skipped = 0

    with sqlite3.connect(DB_PATH) as db:
        for root, dirs, filenames in os.walk(project):
            dirs[:] = [
                name for name in dirs
                if name not in IGNORED_DIRS
            ]

            for filename in filenames:
                path = Path(root) / filename

                if path.suffix.lower() not in EXTENSIONS:
                    continue

                try:
                    stat = path.stat()

                    if stat.st_size > MAX_FILE_SIZE:
                        skipped += 1
                        continue

                    content = path.read_text(
                        encoding="utf-8",
                        errors="replace",
                    )

                    relative = str(path.relative_to(project))

                    db.execute("""
                        INSERT INTO source_files
                            (project, path, content, modified)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(project, path)
                        DO UPDATE SET
                            content = excluded.content,
                            modified = excluded.modified
                    """, (
                        str(project),
                        relative,
                        content,
                        stat.st_mtime,
                    ))

                    indexed += 1

                except (OSError, UnicodeError):
                    skipped += 1

        db.commit()

    return indexed, skipped


def search_project(project_path, query, limit=8):
    project = str(Path(project_path).expanduser().resolve())
    terms = [
        term.lower()
        for term in query.split()
        if len(term) >= 2
    ]

    if not terms:
        return []

    init_index()
    results = []

    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("""
            SELECT path, content
            FROM source_files
            WHERE project = ?
        """, (project,)).fetchall()

    for path, content in rows:
        lowered = content.lower()
        path_lower = path.lower()

        score = sum(
            lowered.count(term) + path_lower.count(term) * 3
            for term in terms
        )

        if score:
            results.append((score, path, content))

    results.sort(key=lambda item: item[0], reverse=True)

    return [
        {
            "score": score,
            "path": path,
            "content": content,
        }
        for score, path, content in results[:limit]
    ]


def index_stats(project_path):
    project = str(Path(project_path).expanduser().resolve())
    init_index()

    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("""
            SELECT COUNT(*), COALESCE(SUM(length(content)), 0)
            FROM source_files
            WHERE project = ?
        """, (project,)).fetchone()

    return row
