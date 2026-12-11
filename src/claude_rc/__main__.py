"""`python -m claude_rc`: the entry point the systemd unit uses."""

import sys

from claude_rc.cli import main

sys.exit(main())
