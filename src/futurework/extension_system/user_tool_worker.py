"""Execute one user-owned Tool script in a separate Python process."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path


def main() -> None:
    """Load only the approved script and emit one bounded JSON result."""
    try:
        payload = json.load(sys.stdin)
        config = payload["config"]
        config["home"] = Path(config["home"])
        script = Path(sys.argv[1])
        spec = importlib.util.spec_from_file_location(f"futurework_user_tool_{script.parent.name}", script)
        if spec is None or spec.loader is None:
            raise ValueError("user Tool cannot be loaded")
        module = importlib.util.module_from_spec(spec)
        with redirect_stdout(sys.stderr):
            spec.loader.exec_module(module)
            result = module.run(payload["args"], config)
            if inspect.isawaitable(result):
                result = asyncio.run(result)
        if not isinstance(result, str):
            raise ValueError("user Tool must return text")
        if len(result) > config["tool_execution"]["max_output_chars"]:
            raise ValueError("user Tool output exceeds the configured limit")
        output = {"ok": True, "result": result}
    except Exception as error:
        output = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
