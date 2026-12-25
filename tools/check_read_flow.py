"""Follow the two Kotlin read entry points, not unrelated functions or comments."""
from verify_assistant_greeting import func_body, strip_comments


def batch_chat(cap):
    entry = func_body(cap, "batchStep") or ""
    # Both the direct path and the suspended path must reach the same checks.
    if ("continueBatchChat(root, profile, peer, messages)" not in entry or
            "continueBatchChat(current, profile, peer, found.messages)" not in entry):
        return ""
    return func_body(cap, "continueBatchChat") or ""


def manual_read(runner):
    runner = strip_comments(runner)
    entry = func_body(runner, "runOnce") or ""
    if "readDelay.start(" not in entry or "runOnMain(" not in entry:
        return ""
    return func_body(runner, "runOnMain") or ""
