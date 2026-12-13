"""Standalone entry script for TrofeoGlanceStudio.exe."""
import multiprocessing
import sys
from trofeo_glance.studio_app import launch_studio

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(launch_studio())
