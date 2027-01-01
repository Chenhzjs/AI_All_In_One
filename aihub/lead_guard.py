"""Compatibility for Gemini processes that cached the old AIHub PreToolUse hook.

The lead now prefers task members and can use native subagents as a fallback.
Return no decision, leaving the CLI's own permissions and other hooks intact.
"""

if __name__ == "__main__":
    print("{}")
