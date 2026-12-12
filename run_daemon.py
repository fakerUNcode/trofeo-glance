"""Standalone entry script for TrofeoGlanceDaemon.exe."""
import sys
from trofeo_glance.daemon_app import run_daemon

if __name__ == "__main__":
    sys.exit(run_daemon())
