"""Compatibility setup.py for offline/legacy setuptools (<64) alongside PEP 621 pyproject.toml."""

from setuptools import find_packages, setup

setup(
    name="omni-clipper",
    version="0.1.0",
    license="MIT",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    package_data={
        "omni_clipper": [
            "resources/skill_template/*.md",
            "ocr/*.m",
        ]
    },
    entry_points={
        "console_scripts": [
            "omni-clipper=omni_clipper.cli:main",
            "oclip=omni_clipper.cli:main",
        ]
    },
    python_requires=">=3.9",
)
