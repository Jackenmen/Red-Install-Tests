import argparse
import fnmatch
import itertools
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from typing import Any, Final

from red_install_tests.cli import add_name_patterns_argument, add_run_dir_option, parser_spec, run
from red_install_tests.image_location import AutoRetryError, generate_image_spec
from red_install_tests.job_config import CmdBlockDict, JobConfig, ShellType
from red_install_tests.run_config import OS_MATRIX_FILENAME, get_run_config

_LANGUAGE_TO_SHELL: Final[dict[str, ShellType]] = {
    "bash": "shell",
    "batch": "windows-shell",
    "powershell": "powershell",
}
_TRANSIENT_ERROR_EXIT_CODE = 32 + 1


def _get_scripts_dir(venv_dir: str) -> str:
    return sysconfig.get_path(
        "scripts", scheme="venv", vars={"base": venv_dir, "platbase": venv_dir}
    )


def prompt_has_modifier(prompt: dict[str, Any], modifier: str):
    if modifier.endswith("-"):
        return any(m.startswith(modifier) for m in prompt["modifiers"])
    return any(m == modifier for m in prompt["modifiers"])


@parser_spec
def setup_parser(parser: argparse.ArgumentParser, /) -> None:
    add_run_dir_option(parser)
    add_name_patterns_argument(parser)
    parser.set_defaults(func=main)


def _process_prompts(prompts: list[dict[str, Any]]) -> list[CmdBlockDict]:
    install_instructions = []
    for (language, elevated), cmd_block_prompts in itertools.groupby(
        prompts,
        key=lambda p: (
            p["language"],
            prompt_has_modifier(p, "red-install-guide-elevated"),
        ),
    ):
        commands: list[str] = []
        cmd_block: CmdBlockDict = {
            "shell": _LANGUAGE_TO_SHELL[language],
            "commands": commands,
            "elevated": elevated,
        }
        package_spec_ref = {
            "bash": '"$RED_PACKAGE_SPEC"',
            "batch": '"%RED_PACKAGE_SPEC%"',
            "powershell": '"$env:RED_PACKAGE_SPEC"',
        }[language]
        for prompt in cmd_block_prompts:
            if prompt_has_modifier(prompt, "red-install-guide-install-normal"):
                commands.extend(
                    line.replace("Red-DiscordBot", package_spec_ref)
                    for line in prompt["content"].splitlines()
                )
                continue
            if prompt_has_modifier(prompt, "red-install-guide-setup"):
                continue
            if prompt_has_modifier(prompt, "red-install-guide-run"):
                continue
            commands.extend(prompt["content"].splitlines())
        _process_commands(commands)
        install_instructions.append(cmd_block)

    return install_instructions


def _process_commands(commands: list[str]) -> None:
    per_cmd_extra_args = {
        "makepkg": "--noconfirm",
        "pacman": "--noconfirm",
        "choco upgrade": "--no-progress",
    }
    max_cmd_parts = max(cmd.count(" ") for cmd in per_cmd_extra_args) + 1
    for idx, command in enumerate(commands):
        split_command = command.split(" ", max_cmd_parts + 1)

        sudo_prefix = ""
        if split_command[0] == "sudo":
            sudo_prefix = "sudo "
            split_command = split_command[1:]

        for cmd_part_count in range(max_cmd_parts, 0, -1):
            cmd = " ".join(split_command[:cmd_part_count])

            extra_args = per_cmd_extra_args.get(cmd)
            if extra_args:
                prefix = f"{sudo_prefix}{cmd}"
                commands[idx] = f"{prefix} {extra_args}{command[len(prefix) :]}"
                break


def main(args: argparse.Namespace, /) -> None:
    red_repo_dir = os.path.join(args.run_dir, "repos", "Red-DiscordBot")
    matrix = []
    matrix_instructions = {}
    run_config = get_run_config(args.run_dir)
    patterns = set(args.patterns or run_config.patterns or ["*"])
    found_patterns = set()

    with open(os.path.join(red_repo_dir, "pyproject.toml"), "rb") as fp:
        pyproject = tomllib.load(fp)

    min_python_version = min(
        (3, int(classifier.removeprefix("Programming Language :: Python :: 3.")))
        for classifier in pyproject["project"]["classifiers"]
        if classifier.startswith("Programming Language :: Python :: 3.")
    )
    red_python_executable = os.getenv("RED_PYTHON_EXECUTABLE")
    if red_python_executable:
        red_python_executable_args = (red_python_executable,)
    elif sys.version_info[:2] == min_python_version:
        red_python_executable_args = (sys.executable,)
    elif sys.platform == "win32":
        red_python_executable_args = ("py", f"-{'.'.join(map(str, min_python_version))}")
    else:
        red_python_executable_args = (f"python{'.'.join(map(str, min_python_version))}",)

    with tempfile.TemporaryDirectory() as tmpdirname:
        venv_dir = os.path.join(tmpdirname, "venv")
        subprocess.check_call((*red_python_executable_args, "-m", "venv", venv_dir))
        scripts_dir = _get_scripts_dir(venv_dir)
        venv_python = os.path.join(scripts_dir, "python" + sysconfig.get_config_var("EXE"))
        subprocess.check_call((venv_python, "-m", "pip", "install", "-U", "pip"))
        subprocess.check_call((venv_python, "-m", "pip", "install", f"{red_repo_dir}/.[doc]"))
        build_dir = os.path.join(tmpdirname, "build")
        subprocess.check_call(
            (
                venv_python,
                "-m",
                "sphinx",
                "-M",
                "jsonprompt",
                os.path.join(red_repo_dir, "docs"),
                build_dir,
            )
        )
        for entry in os.scandir(os.path.join(build_dir, "jsonprompt", "install_guides")):
            if not entry.is_file():
                continue
            with open(entry.path, encoding="utf-8") as fp:
                data = json.load(fp)

            install_instructions = _process_prompts(data["prompts"])
            matrix_instructions[entry.name] = install_instructions
            if not data.get("os_image_locations"):
                continue

            for image_name, location in data["os_image_locations"].items():
                skip = True
                for pat in patterns:
                    if fnmatch.fnmatch(image_name, pat):
                        found_patterns.add(pat)
                        skip = False
                if skip:
                    continue
                print(f"Processing {image_name} image...")
                location["name"] = image_name
                try:
                    spec = generate_image_spec(location)
                except AutoRetryError as exc:
                    sys.excepthook(type(exc), exc, exc.__traceback__)
                    raise SystemExit(_TRANSIENT_ERROR_EXIT_CODE) from exc
                job_config = JobConfig(image_spec=spec, install_instructions=install_instructions)
                matrix.append(job_config.to_json_dict())
        matrix.sort(key=lambda cfg: cfg["image_spec"]["name"])

        missing_patterns = set(patterns) - found_patterns
        if missing_patterns:
            raise ValueError(
                "Could not find images matching the following patterns in the OS matrix:"
                f" {', '.join(missing_patterns)}"
            )

        with open(os.path.join(args.run_dir, OS_MATRIX_FILENAME), "w", encoding="utf-8") as fp:
            json.dump(
                {"matrix": matrix, "instructions": matrix_instructions},
                fp,
                separators=(",", ":"),
            )


if __name__ == "__main__":
    run(setup_parser())
