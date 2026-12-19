"""Example GhostShell plugin.

Copy this file into ~/.ghostshell/plugins/ (or <workspace>/.ghostshell/plugins/)
and its tools appear in the agent. Same TOOL_SCHEMAS + DISPATCH shape as the
built-in tools in ghostshell/tools.py -- no code changes to GhostShell needed.
"""

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "now",
        "description": "Get the current local date and time.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "hash_text",
        "description": "Compute the SHA-256 hash of a piece of text.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
        }, "required": ["text"]},
    }},
]

DISPATCH = {
    "now": lambda args: __import__("datetime").datetime.now().isoformat(timespec="seconds"),
    "hash_text": lambda args: __import__("hashlib").sha256(
        args["text"].encode("utf-8")).hexdigest(),
}
