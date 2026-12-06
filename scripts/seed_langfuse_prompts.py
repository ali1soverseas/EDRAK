"""Seed the EDRAK prompts into Langfuse Prompt Management.

Kept for older instructions. It runs ``push_prompts_to_langfuse.py`` with ``--only-missing``,
which creates version 1 of each registered prompt that Langfuse does not have yet:

    python scripts/seed_langfuse_prompts.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from push_prompts_to_langfuse import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["--only-missing", *sys.argv[1:]]))
