"""``python3 -m tools.l9_bindings <stage>``.

Stages: ``plan`` (report drift, write nothing), ``converge`` (open the pull
requests drift requires), ``settle`` (merge one open binding proposal that
passes the gate; no planning, no proposals), ``discover`` (list the
repositories that declare a binding), ``validate`` (parse the declaration).
Exit codes: 0 converged, proposed, merged or not a binding proposal, 3 drift
remains (a proposal still waiting on its gate), 2 blocked or remote failure,
1 invalid bindings.
"""

from __future__ import annotations

import sys

from .converge import main

if __name__ == "__main__":
    sys.exit(main())
