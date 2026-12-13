"""Standalone entry script for TrofeoGlanceDaemon.exe."""
import multiprocessing
import sys
from trofeo_glance.daemon_app import run_daemon

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(run_daemon())
