"""Standalone entry script for TrofeoGlanceStudio.exe."""
import sys
from trofeo_glance.studio_app import launch_studio

if __name__ == "__main__":
    sys.exit(launch_studio())
