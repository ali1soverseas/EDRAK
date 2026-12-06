"""Create or update every registered EDRAK prompt in Langfuse Prompt Management.

The texts come from the code defaults registered in ``edrak.core.prompts`` (the modules in
``PROMPT_MODULES``). For each prompt:

* not in Langfuse yet: create version 1 with the configured label (``production`` by default);
* in Langfuse with the same text under that label: leave it alone;
* in Langfuse with a different text: create a new version from the code and move the label to
  it, unless ``--only-missing`` is given (then edits made in the Langfuse UI are kept).

Usage, from the repository root, with LANGFUSE_ENABLED=true and the Langfuse keys in .env:

    .venv/Scripts/python scripts/push_prompts_to_langfuse.py --dry-run
    .venv/Scripts/python scripts/push_prompts_to_langfuse.py
    .venv/Scripts/python scripts/push_prompts_to_langfuse.py --only-missing
    .venv/Scripts/python scripts/push_prompts_to_langfuse.py --name orchestration/planner

Exit code 0 when every prompt is in place, 1 when any failed, 2 when Langfuse is not reachable.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
os.chdir(ROOT)  # settings read .env from the working directory


def _current(client, name: str, label: str):
    """The prompt version carrying ``label``, or None when Langfuse has no such prompt."""
    try:
        return client.get_prompt(name, label=label, type="text", cache_ttl_seconds=0, max_retries=0)
    except Exception as exc:  # noqa: BLE001 - a missing prompt raises a NotFound error
        if "not found" in str(exc).lower() or "404" in str(exc):
            return None
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    parser.add_argument("--only-missing", action="store_true", help="create missing prompts, never add versions")
    parser.add_argument("--label", help="label to set (default: LANGFUSE_PROMPT_LABEL)")
    parser.add_argument("--name", action="append", help="push only this prompt (repeatable)")
    args = parser.parse_args(argv)

    from edrak.core.config import settings
    from edrak.core.observability import check_langfuse_health, flush_observability, get_langfuse_client
    from edrak.core.prompts import load_prompt_modules, reset_prompt_cache

    label = args.label or settings.LANGFUSE_PROMPT_LABEL or "production"
    specs = load_prompt_modules()
    if args.name:
        unknown = sorted(set(args.name) - set(specs))
        if unknown:
            print(f"Unknown prompt name(s): {', '.join(unknown)}")
            print("Registered: " + ", ".join(sorted(specs)))
            return 1
        specs = {name: specs[name] for name in args.name}

    if not settings.LANGFUSE_ENABLED:
        print("LANGFUSE_ENABLED is false. Set it to true in .env to push prompts.")
        return 2
    if not check_langfuse_health():
        print(f"Langfuse at {settings.LANGFUSE_HOST} is not reachable or the keys are wrong.")
        return 2
    client = get_langfuse_client()
    if client is None:
        print("The Langfuse client could not be created.")
        return 2

    print(f"Langfuse {settings.LANGFUSE_HOST}: {len(specs)} prompt(s), label '{label}'"
          + (" (dry run)" if args.dry_run else ""))
    created = updated = unchanged = kept = failed = 0
    for name, spec in sorted(specs.items()):
        try:
            current = _current(client, name, label)
            if current is not None and current.prompt == spec.default:
                unchanged += 1
                print(f"  = {name} v{current.version}")
                continue
            if current is not None and args.only_missing:
                kept += 1
                print(f"  ~ {name} v{current.version} differs from the code; kept (--only-missing)")
                continue
            action = "create" if current is None else f"update v{current.version} ->"
            if args.dry_run:
                print(f"  + {name}: would {action} a new version")
                created += current is None
                updated += current is not None
                continue
            message = "Default text from the EDRAK code" if current is None else "Updated from the EDRAK code default"
            new = client.create_prompt(
                name=name,
                prompt=spec.default,
                labels=[label],
                tags=list(spec.tags) or None,
                type="text",
                commit_message=message,
            )
            print(f"  + {name}: {action} v{new.version}")
            created += current is None
            updated += current is not None
        except Exception as exc:  # noqa: BLE001 - report each prompt and go on
            failed += 1
            print(f"  ! {name}: {type(exc).__name__}: {str(exc)[:200]}")

    flush_observability()
    reset_prompt_cache()
    verb = "would be " if args.dry_run else ""
    print(f"\n{created} {verb}created, {updated} {verb}updated, {unchanged} unchanged, {kept} kept, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
