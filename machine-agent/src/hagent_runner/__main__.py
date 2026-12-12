"""``python3 -m hagent_runner``: the service of the runner."""

import sys

from hagent_runner.supervisor import main

sys.exit(main())
