"""
Tool definitions and executor for the investigator agent.
"""
from pathlib import Path
from .repo_manager import get_file_tree, read_file, search_code

INVESTIGATOR_TOOLS = [
    {
        "name": "get_file_tree",
        "description": (
            "Get the directory structure of the repository. "
            "Use this first to understand the layout before diving into files."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Subdirectory to list (empty string for root)",
                    "default": "",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "How many levels deep (default 3, max 5)",
                    "default": 3,
                },
            },
        },
    },
    {
        "name": "read_file",
        "description": (
            "Read the contents of a file. Optionally specify a line range to read "
            "only a portion. Always use line ranges for large files to avoid noise. "
            "File paths are relative to the repository root."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to repository root, e.g. 'src/auth/jwt.py'",
                },
                "start_line": {
                    "type": "integer",
                    "description": "First line to read (1-indexed, inclusive)",
                },
                "end_line": {
                    "type": "integer",
                    "description": "Last line to read (1-indexed, inclusive)",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "search_code",
        "description": (
            "Search for a pattern across all files in the repository using grep. "
            "Returns matching lines with file paths and line numbers. "
            "Use for finding function definitions, imports, usages, error messages, etc."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Regex or literal string to search for",
                },
                "file_pattern": {
                    "type": "string",
                    "description": "Glob pattern to filter files, e.g. '*.py', '*.ts'. Leave empty to search all files.",
                },
                "case_sensitive": {
                    "type": "boolean",
                    "description": "Whether the search is case-sensitive (default false)",
                    "default": False,
                },
            },
            "required": ["pattern"],
        },
    },
]


def execute_tool(repo_path: Path, tool_name: str, tool_input: dict) -> str:
    if tool_name == "get_file_tree":
        return get_file_tree(
            repo_path,
            max_depth=min(tool_input.get("max_depth", 3), 5),
            subpath=tool_input.get("path", ""),
        )
    elif tool_name == "read_file":
        return read_file(
            repo_path,
            tool_input["path"],
            start_line=tool_input.get("start_line"),
            end_line=tool_input.get("end_line"),
        )
    elif tool_name == "search_code":
        return search_code(
            repo_path,
            tool_input["pattern"],
            file_pattern=tool_input.get("file_pattern"),
            case_sensitive=tool_input.get("case_sensitive", False),
        )
    else:
        return f"Unknown tool: {tool_name}"
