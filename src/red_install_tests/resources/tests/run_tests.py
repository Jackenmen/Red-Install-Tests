#!/usr/bin/env python3
import asyncio
import getpass
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from io import BytesIO

import aiohttp
import redbot
import yaml
from redbot.cogs import audio

TEST_CODE_0 = "import spam; exit(spam.system('python -c \"exit(0)\"') != 0)"
TEST_CODE_1 = "import spam; exit(spam.system('python -c \"exit(1)\"') == 0)"
PACKAGE_NAME = "Red-DiscordBot"
PACKAGE_NAME_WITH_EXTRAS = f"{PACKAGE_NAME}[postgres]"


async def main() -> None:
    skip_tests = os.getenv("RED_SKIP_TESTS", "")
    if skip_tests:
        print("Running tests skipped. Reason:", skip_tests)
        raise SystemExit(0)

    package_spec = os.environ["RED_PACKAGE_SPEC"]
    red_install_tests_repo = os.getcwd()

    tmp_dir = (
        f"C:/Users/{getpass.getuser()}/AppData/Local/Temp" if sys.platform == "win32" else "/tmp"  # noqa: S108
    )
    with subprocess.Popen(
        (sys.executable, os.path.join(tmp_dir, "generate_imports.py")),
        stdout=subprocess.PIPE,
    ) as import_generator:
        subprocess.check_call((sys.executable, "-"), stdin=import_generator.stdout)
        stdout, stderr = import_generator.communicate()
        if import_generator.returncode:
            raise subprocess.CalledProcessError(
                import_generator.returncode, import_generator.args, output=stdout, stderr=stderr
            )

    os.mkdir(PACKAGE_NAME)
    os.chdir(PACKAGE_NAME)
    if package_spec == PACKAGE_NAME_WITH_EXTRAS:
        url = (
            f"https://files.pythonhosted.org/packages/source/R/Red-DiscordBot/"
            f"red_discordbot-{redbot.__version__}.tar.gz"
        )
    else:
        url = package_spec[len(f"{PACKAGE_NAME_WITH_EXTRAS} @ ") :]

    if sys.platform == "win32":
        subprocess.run(("curl", "--head", url), check=True)

    async with aiohttp.ClientSession(max_field_size=256 * 1024) as session, session.get(
        url
    ) as resp:
        fp = BytesIO(await resp.read())

        with tarfile.open(fileobj=fp, mode="r|gz") as tar:
            tar.extractall()
            os.chdir(os.listdir()[0])
            shutil.rmtree("redbot")

    package_test_spec = package_spec.replace(PACKAGE_NAME_WITH_EXTRAS, f"{PACKAGE_NAME}[test]")
    for args in (
        (sys.executable, "-m", "pip", "install", "-U", package_test_spec),
        (sys.executable, "-m", "pytest", "-v"),
    ):
        subprocess.run(args, check=True)

    extension_project_dir = os.path.join(tmp_dir, "extension-project")
    os.chdir(red_install_tests_repo)
    for args in (
        (sys.executable, "-m", "pip", "install", extension_project_dir),
        (sys.executable, "-c", TEST_CODE_0),
        (sys.executable, "-c", TEST_CODE_1),
    ):
        subprocess.run(args, check=True)

    os.mkdir("ll-test")
    os.chdir("ll-test")
    ll_server_config = audio.managed_node.get_default_server_config()
    with open("application.yml", "w", encoding="utf-8") as fp:
        yaml.safe_dump(ll_server_config, fp)
    async with aiohttp.ClientSession() as session, session.get(
        audio.manager.ServerManager.LAVALINK_DOWNLOAD_URL
    ) as resp:
        with open("Lavalink.jar", "wb") as fp:
            fp.write(await resp.read())

    proc = await asyncio.create_subprocess_exec(
        "java", "-jar", "Lavalink.jar", stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )

    async def _read() -> None:
        assert proc.stdout is not None
        async for line in proc.stdout:
            decoded = line.decode().strip()
            print(decoded, flush=True)
            if audio.manager._LL_READY_LOG in line:
                return
            if audio.manager._FAILED_TO_START.search(line):
                raise audio.manager.ManagedLavalinkStartFailure(
                    f"Lavalink failed to start: {decoded}"
                )

    try:
        await asyncio.wait_for(_read(), timeout=300)
    finally:
        proc.kill()
        await proc.wait()

    with zipfile.ZipFile("Lavalink.jar") as archive:
        archive.extractall("unpacked-lavalink")

    classpath = (
        "unpacked-lavalink",
        "unpacked-lavalink/BOOT-INF/classes",
        "unpacked-lavalink/BOOT-INF/lib/*",
    )
    shutil.copy(os.path.join(tmp_dir, "LLTest.class"), "unpacked-lavalink")
    subprocess.check_call(
        (
            "java",
            "--enable-native-access=ALL-UNNAMED",
            "-classpath",
            os.pathsep.join(classpath),
            "LLTest",
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
