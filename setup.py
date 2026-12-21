"""Build the game kernels with MSVC or a standalone Windows MinGW-w64 toolchain."""

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class GameBuild(build_ext):
    def build_extension(self, ext: Extension) -> None:
        gcc = shutil.which("g++")
        if sys.platform == "win32" and gcc and not shutil.which("cl"):
            target = Path(self.get_ext_fullpath(ext.name))
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    gcc,
                    "-std=c++17",
                    "-O3",
                    "-ffp-contract=off",
                    "-Wall",
                    "-shared",
                    "-static",
                    "-I" + sysconfig.get_path("include"),
                    *ext.sources,
                    str(Path(sys.base_prefix, "libs", "python313.lib")),
                    "-o",
                    str(target),
                ],
                check=True,
            )
        else:
            ext.extra_compile_args = ["/std:c++17", "/O2", "/fp:precise", "/EHsc"]
            super().build_extension(ext)


setup(
    ext_modules=[
        Extension(
            "airts._native",
            [
                "src/native/module.cpp",
                "src/native/point.cpp",
                "src/native/render.cpp",
                "src/native/world.cpp",
                "src/native/entities.cpp",
                "src/native/automation.cpp",
                "src/native/squads.cpp",
                "src/native/movement.cpp",
                "src/native/collision.cpp",
                "src/native/spawning.cpp",
                "src/native/combat.cpp",
                "src/native/routes.cpp",
            ],
            depends=["src/native/kernel.h"],
            language="c++",
        ),
    ],
    cmdclass={"build_ext": GameBuild},
)
