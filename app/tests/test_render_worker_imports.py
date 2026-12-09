"""TASK-208.2 review S4: the template render worker stays small.

The worker runs as ``python -I -m hagent_app.pipeline.rules.render_worker``
in each template process. It loads ``hagent_app.pipeline`` on the way, so
that package and the rules package must stay free of heavy imports (the
router, the app). The test pins the set of app modules that the worker
loads.
"""

from __future__ import annotations

import json
import subprocess
import sys

EXPECTED = {
    "hagent_app",
    "hagent_app.pipeline",
    "hagent_app.pipeline.rules",
    "hagent_app.pipeline.rules.render_worker",
    "hagent_app.pipeline.rules.templates",
}


def test_the_render_worker_loads_only_its_own_modules() -> None:
    code = (
        "import json, sys\n"
        "import hagent_app.pipeline.rules.render_worker\n"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if m == 'hagent_app' or m.startswith('hagent_app.'))))\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert set(json.loads(out.stdout)) == EXPECTED
