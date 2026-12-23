# @file      test_container.py
# @brief     Tests the single-container Compose configuration.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-24
# @version   1.0.0
#
# @details   Checks network exposure and persistent repository mounts.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("docker"), "Docker Compose is not installed")
class ContainerConfigurationTests(unittest.TestCase):
    def test_loopback_port_and_persistent_mounts(self):
        if subprocess.run(
            ["docker", "compose", "version"], capture_output=True, check=False
        ).returncode:
            self.skipTest("Docker Compose is not installed")
        root = Path(__file__).resolve().parent.parent
        env = {
            "PATH": os.environ.get("PATH", ""),
            "LOOPRUNNER_REPOSITORY": "/tmp/looprunner-repository",
            "LOOPRUNNER_PORT": "18765",
        }
        result = subprocess.run(
            [
                "docker", "compose", "--env-file", os.devnull, "-p", "looprunner-config-test",
                "-f", str(root / "compose.yaml"), "config", "--format", "json",
            ],
            env=env, capture_output=True, text=True, check=True,
        )
        service = json.loads(result.stdout)["services"]["app"]
        self.assertEqual(1, len(service["ports"]))
        port = service["ports"][0]
        self.assertEqual("127.0.0.1", port["host_ip"])
        self.assertEqual("18765", port["published"])
        self.assertEqual(18765, port["target"])
        self.assertEqual("18765", service["environment"]["ORCHESTRATOR_PORT"])
        mounts = {mount["target"]: mount for mount in service["volumes"]}
        self.assertEqual("volume", mounts["/home/node"]["type"])
        self.assertEqual("volume", mounts["/workspace/worktrees"]["type"])
        self.assertEqual("/tmp/looprunner-repository", mounts["/workspace/repo"]["source"])
        self.assertFalse(mounts["/workspace/repo"]["bind"]["create_host_path"])


if __name__ == "__main__":
    unittest.main()
