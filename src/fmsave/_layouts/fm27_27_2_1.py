"""Build-specific layouts for FM27 27.2.1+2536568."""

from dataclasses import replace

from fmsave._layouts import fm27_27_2_0

BUILD = "27.2.1+2536568"
KNOWN_BUILDS: tuple[str, ...] = ()

LAYOUTS = tuple(replace(entry, build=BUILD) for entry in fm27_27_2_0.LAYOUTS)
