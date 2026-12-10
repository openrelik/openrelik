# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit test for OpenRelik container utils."""

import logging
import os
import subprocess
import tempfile
import unittest


from unittest import mock
from unittest.mock import patch

from src.utils import (
    _mount_container,
    _run_mount_command,
    CE_BINARY,
    container_root_exists,
    log_entry,
    mount_container,
    unmount_container,
)


class TestContainerWorkerUtils(unittest.TestCase):
    """Test container worker utils."""

    def setUp(self) -> None:
        """Set up test environment."""
        # Mock logger
        self.mock_logger = mock.MagicMock(specs=logging.Logger)
        self.patcher_logger = mock.patch("src.utils.logger", self.mock_logger)
        self.patcher_logger.start()

        # Mock log_entry
        self.mock_log_entry = mock.MagicMock()
        self.patcher_log_entry = mock.patch("src.utils.log_entry", self.mock_log_entry)
        self.patcher_log_entry.start()

        # Mock subprocess.run
        self.mock_subprocess_run = mock.MagicMock(specs=subprocess.run)
        self.patcher_subprocess = mock.patch(
            "src.utils.subprocess.run", self.mock_subprocess_run
        )
        self.patcher_subprocess.start()

        # Mock os.listdir
        self.mock_listdir = mock.MagicMock(specs=os.listdir)
        self.patcher_listdir = mock.patch("src.utils.os.listdir", self.mock_listdir)
        self.patcher_listdir.start()

        # Mock os.path.ismount
        self.mock_os_path_ismount = mock.MagicMock(specs=os.path.ismount)
        self.patcher_os_path_ismount = mock.patch(
            "src.utils.os.path.ismount", self.mock_os_path_ismount
        )
        self.patcher_os_path_ismount.start()

        # Mock os.path.exists
        self.mock_os_path_exists = mock.MagicMock(specs=os.path.exists)
        self.patcher_os_path_exists = mock.patch(
            "src.utils.os.path.exists", self.mock_os_path_exists
        )
        self.patcher_os_path_exists.start()
        self.mock_os_path_exists.return_value = True

    def tearDown(self) -> None:
        """Tear down test environment."""
        self.patcher_logger.stop()
        self.patcher_subprocess.stop()
        self.patcher_listdir.stop()
        self.patcher_os_path_ismount.stop()
        self.patcher_os_path_exists.stop()

    def test__run_mount_command_success(self) -> None:
        """Test successful container mount command."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.return_value = mock.MagicMock(
            returncode=0,
            stdout="mounted container",
            stderr="",
        )

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertEqual(result, container_mount_dir)

        self.mock_subprocess_run.assert_called_once_with(
            command,
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )
        self.mock_logger.info.assert_any_call(
            "Successfully mounted container %s at %s",
            container_id,
            container_mount_dir,
        )

    def test__run_mount_command_failure_logs_stderr(self) -> None:
        """Test failed container mount command logs exit code and stderr."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        expected_stderr: str = "mount command failed internally"
        self.mock_subprocess_run.side_effect = subprocess.CalledProcessError(
            returncode=1,
            cmd=" ".join(command),
            stderr=expected_stderr,
        )

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertIsNone(result)

        self.mock_subprocess_run.assert_called_once_with(
            command,
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )
        self.mock_logger.error.assert_any_call(
            "Container explorer failed to mount container %s from %s (exit %d): %s",
            container_id,
            source_dir,
            1,
            expected_stderr,
        )

    def test__run_mount_command_failure_falls_back_to_stdout(self) -> None:
        """Test failed container mount command logs stdout when stderr is empty."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.side_effect = subprocess.CalledProcessError(
            returncode=1,
            cmd=" ".join(command),
            output="level=error msg=\"container not found\"\n",
            stderr="",
        )

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertIsNone(result)
        self.mock_logger.error.assert_any_call(
            "Container explorer failed to mount container %s from %s (exit %d): %s",
            container_id,
            source_dir,
            1,
            'level=error msg="container not found"',
        )

    def test__run_mount_command_timeout(self) -> None:
        """Test container mount command timeout."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.side_effect = subprocess.TimeoutExpired(
            cmd=" ".join(command), timeout=60
        )

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertIsNone(result)

        self.mock_subprocess_run.assert_called_once()
        self.mock_logger.error.assert_any_call(
            "Timeout expired while mounting container %s from %s",
            container_id,
            source_dir,
        )

    def test__run_mount_command_file_not_found(self) -> None:
        """Test container mount when subprocess.run raises FileNotFoundError."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.side_effect = FileNotFoundError(
            2, "No such file or directory", CE_BINARY
        )

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertIsNone(result)

        self.mock_subprocess_run.assert_called_once_with(
            command, capture_output=True, check=True, text=True, timeout=60
        )
        self.mock_logger.error.assert_any_call(
            "Container explorer binary %s does not exist.", CE_BINARY
        )

    def test__run_mount_command_permission_error(self) -> None:
        """Test container mount when subprocess.run raises PermissionError."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.side_effect = PermissionError("Permission denied")

        result: str | None = _run_mount_command(
            command, container_id, source_dir, container_mount_dir
        )
        self.assertIsNone(result)

        self.mock_subprocess_run.assert_called_once_with(
            command,
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )
        self.mock_logger.error.assert_any_call(
            "Permission denied to execute container-explorer binary."
        )

    def test__run_mount_command_exception(self) -> None:
        """Test container mount propagates unexpected exceptions."""
        container_id: str = "abc123edf"
        source_dir: str = "/mnt/abcdef"
        container_mount_dir: str = "/mnt/aabbcc"
        expected_exception = Exception("A very generic unhandled test exception")
        command: list[str] = [
            CE_BINARY,
            "--image-root",
            source_dir,
            "mount",
            container_id,
            container_mount_dir,
        ]

        self.mock_subprocess_run.side_effect = expected_exception

        with self.assertRaises(Exception) as context_manager:
            _run_mount_command(command, container_id, source_dir, container_mount_dir)

        self.assertIs(context_manager.exception, expected_exception)

        self.mock_subprocess_run.assert_called_once_with(
            command,
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )

    @patch("src.utils._run_mount_command")
    def test__mount_container_containerd_success(self, mock_run_mount_command) -> None:
        """Test successful container mount via containerd root."""
        container_id: str = "abc123def"
        container_root_dir: str = "/mnt/abcdef/var/lib/containerd"
        container_mount_dir: str = "/mnt/aabbcc"

        mock_run_mount_command.return_value = container_mount_dir

        result: str | None = _mount_container(
            container_id,
            container_root_dir,
            container_mount_dir,
        )

        self.assertEqual(result, container_mount_dir)
        self.mock_os_path_exists.assert_called_once_with(container_root_dir)
        mock_run_mount_command.assert_called_once_with(
            [
                CE_BINARY,
                "--containerd-root",
                container_root_dir,
                "mount",
                container_id,
                container_mount_dir,
            ],
            container_id,
            container_root_dir,
            container_mount_dir,
        )

    @patch("src.utils._run_mount_command")
    def test__mount_container_docker_success(self, mock_run_mount_command) -> None:
        """Test container mount falls back to docker root."""
        container_id: str = "abc123def"
        container_root_dir: str = "/mnt/abcdef/var/lib/docker"
        container_mount_dir: str = "/mnt/aabbcc"

        mock_run_mount_command.side_effect = [None, container_mount_dir]

        result: str | None = _mount_container(
            container_id,
            container_root_dir,
            container_mount_dir,
        )

        self.assertEqual(result, container_mount_dir)
        self.mock_os_path_exists.assert_called_once_with(container_root_dir)
        mock_run_mount_command.assert_has_calls(
            [
                mock.call(
                    [
                        CE_BINARY,
                        "--containerd-root",
                        container_root_dir,
                        "mount",
                        container_id,
                        container_mount_dir,
                    ],
                    container_id,
                    container_root_dir,
                    container_mount_dir,
                ),
                mock.call(
                    [
                        CE_BINARY,
                        "--docker-root",
                        container_root_dir,
                        "mount",
                        container_id,
                        container_mount_dir,
                    ],
                    container_id,
                    container_root_dir,
                    container_mount_dir,
                ),
            ]
        )

    @patch("src.utils._run_mount_command")
    def test__mount_container_failure(self, mock_run_mount_command) -> None:
        """Test _mount_container failure."""
        container_id: str = "abc123def"
        container_root_dir: str = "/mnt/abcdef/var/lib/docker"
        container_mount_dir: str = "/mnt/aabbcc"

        mock_run_mount_command.return_value = None

        result: str | None = _mount_container(
            container_id, container_root_dir, container_mount_dir
        )
        self.assertIsNone(result)
        self.mock_os_path_exists.assert_called_once_with(container_root_dir)
        self.assertEqual(mock_run_mount_command.call_count, 2)

    @patch("src.utils._run_mount_command")
    def test__mount_container_invalid_root_dir(self, mock_run_mount_command) -> None:
        """Test _mount_container skips when root directory does not exist."""
        container_id: str = "abc123def"
        container_root_dir: str = "/mnt/abcdef/var/lib/docker"
        container_mount_dir: str = "/mnt/aabbcc"

        self.mock_os_path_exists.return_value = False

        result: str | None = _mount_container(
            container_id, container_root_dir, container_mount_dir
        )
        self.assertIsNone(result)
        mock_run_mount_command.assert_not_called()

        self.mock_logger.debug.assert_any_call(
            "Container root directory %s does not exist, skipping mount attempt.",
            container_root_dir,
        )

    @patch("src.utils._run_mount_command")
    def test_mount_container_success(self, mock_run_mount_command) -> None:
        """Tests mount_container success."""
        container_id: str = "abc123def"
        disk_mount_dir: str = "/mnt/disk_mount_dir"
        container_mount_dir: str = "/mnt/container_mount_dir"

        mock_run_mount_command.return_value = container_mount_dir

        result: str | None = mount_container(
            container_id, disk_mount_dir, container_mount_dir
        )

        self.assertEqual(result, container_mount_dir)

    @patch("src.utils._run_mount_command")
    def test_mount_container_failure_when_default_fails(
        self, mock_run_mount_command
    ) -> None:
        """Tests mount_container returns None when --image-root mount fails."""
        container_id: str = "abc123def"
        disk_mount_dir: str = "/mnt/disk_mount_dir"
        container_mount_dir: str = "/mnt/container_mount_dir"

        mock_run_mount_command.return_value = None

        result: str | None = mount_container(
            container_id,
            disk_mount_dir,
            container_mount_dir,
            container_root_dir=None,
        )

        self.assertIsNone(result)
        mock_run_mount_command.assert_called_once_with(
            [
                CE_BINARY,
                "--image-root",
                disk_mount_dir,
                "mount",
                container_id,
                container_mount_dir,
            ],
            container_id,
            disk_mount_dir,
            container_mount_dir,
        )
        self.mock_logger.error.assert_any_call(
            "Failed to mount container %s from %s.", container_id, disk_mount_dir
        )

    @patch("src.utils._mount_container")
    def test_mount_container_custom_container_root_dir_valid(
        self, mock_internal_mount_container
    ) -> None:
        """Test mount_container with a custom container root directory."""
        container_id: str = "abc123def"
        disk_mount_dir: str = "/mnt/disk_mount_dir"
        container_mount_dir: str = "/mnt/container_mount_dir"
        custom_container_root_dir: str = "/data/docker"

        mock_internal_mount_container.return_value = container_mount_dir

        result: str | None = mount_container(
            container_id,
            disk_mount_dir,
            container_mount_dir,
            custom_container_root_dir,
        )

        self.assertEqual(result, container_mount_dir)

        expected_custom_path: str = os.path.join(
            disk_mount_dir, custom_container_root_dir
        )

        mock_internal_mount_container.assert_called_once_with(
            container_id,
            expected_custom_path,
            container_mount_dir,
        )

        self.mock_logger.info.assert_any_call(
            "Using custom container root path: %s", expected_custom_path
        )

    @patch("src.utils._mount_container")
    def test_mount_container_custom_container_root_dir_invalid(
        self, mock_internal_mount_container
    ) -> None:
        """Test mount_container with an invalid custom container root directory."""
        container_id: str = "abc123def"
        disk_mount_dir: str = "/mnt/disk_mount_dir"
        container_mount_dir: str = "/mnt/container_mount_dir"
        custom_container_root_dir: str = "/data/docker"

        mock_internal_mount_container.return_value = None

        result: str | None = mount_container(
            container_id,
            disk_mount_dir,
            container_mount_dir,
            custom_container_root_dir,
        )

        self.assertIsNone(result)

        expected_custom_path: str = os.path.join(
            disk_mount_dir, custom_container_root_dir
        )

        mock_internal_mount_container.assert_called_once_with(
            container_id,
            expected_custom_path,
            container_mount_dir,
        )

        self.mock_logger.error.assert_any_call(
            "Failed to mount container %s from custom path %s",
            container_id,
            custom_container_root_dir,
        )

    def test_mount_container_default_uses_image_root_without_removed_flags(self) -> None:
        """Mounts via --image-root without removed --namespace or --docker-managed flags."""
        self.mock_subprocess_run.return_value = mock.MagicMock(
            returncode=0, stdout="", stderr=""
        )

        result = mount_container(
            container_id="abc123def",
            disk_mount_dir="/mnt/disk_mount_dir",
            container_mount_dir="/mnt/container_mount_dir",
        )

        self.assertEqual(result, "/mnt/container_mount_dir")
        self.mock_subprocess_run.assert_called_once_with(
            [
                CE_BINARY,
                "--image-root",
                "/mnt/disk_mount_dir",
                "mount",
                "abc123def",
                "/mnt/container_mount_dir",
            ],
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )

    def test_mount_container_custom_root_omits_removed_flags(self) -> None:
        """Custom root mount omits removed --namespace and --docker-managed flags."""
        self.mock_subprocess_run.side_effect = [
            subprocess.CalledProcessError(returncode=1, cmd="ce", stderr="not containerd"),
            mock.MagicMock(returncode=0, stdout="", stderr=""),
        ]

        result = mount_container(
            container_id="abc123def",
            disk_mount_dir="/mnt/disk_mount_dir",
            container_mount_dir="/mnt/container_mount_dir",
            container_root_dir="/data/docker",
        )

        self.assertEqual(result, "/mnt/container_mount_dir")
        self.assertEqual(self.mock_subprocess_run.call_count, 2)
        first_cmd = self.mock_subprocess_run.call_args_list[0].args[0]
        second_cmd = self.mock_subprocess_run.call_args_list[1].args[0]
        self.assertEqual(
            first_cmd,
            [
                CE_BINARY,
                "--containerd-root",
                "/data/docker",
                "mount",
                "abc123def",
                "/mnt/container_mount_dir",
            ],
        )
        self.assertEqual(
            second_cmd,
            [
                CE_BINARY,
                "--docker-root",
                "/data/docker",
                "mount",
                "abc123def",
                "/mnt/container_mount_dir",
            ],
        )
        for cmd in (first_cmd, second_cmd):
            self.assertNotIn("--namespace", cmd)
            self.assertNotIn("--docker-managed", cmd)

    def test_unmount_container_success(self) -> None:
        """Test successful unmount_container."""
        container_id: str = "test_id"
        container_mount_dir: str = "/mnt/container123"
        self.mock_os_path_ismount.return_value = True
        self.mock_subprocess_run.return_value = mock.MagicMock(returncode=0)

        unmount_container(container_id, container_mount_dir)

        self.mock_os_path_ismount.assert_called_once_with(container_mount_dir)
        self.mock_subprocess_run.assert_called_once_with(
            ["umount", container_mount_dir],
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )
        self.mock_logger.info.assert_any_call(
            "Successfully unmounted container mountpoint %s", container_mount_dir
        )
        self.mock_log_entry.assert_not_called()

    def test_unmount_container_not_a_mountpoint(self) -> None:
        """Test unmount_container when path is not a mountpoint."""
        container_id: str = "test_id"
        container_mount_dir: str = "/mnt/not_mounted"
        self.mock_os_path_ismount.return_value = False

        unmount_container(container_id, container_mount_dir)

        self.mock_os_path_ismount.assert_called_once_with(container_mount_dir)
        self.mock_subprocess_run.assert_not_called()
        self.mock_logger.debug.assert_any_call(
            "Container mountpoint %s for container %s does not exist",
            container_mount_dir,
            container_id,
        )
        self.mock_log_entry.assert_not_called()

    def test_unmount_container_empty_mount_dir(self) -> None:
        """Test unmount_container with an empty mount directory string."""
        container_id: str = "test_id"
        unmount_container(container_id, "")
        self.mock_os_path_ismount.assert_not_called()
        self.mock_subprocess_run.assert_not_called()
        self.mock_logger.debug.assert_any_call(
            "Container mountpoint %s for container %s does not exist",
            "",
            container_id,
        )

    def test_unmount_container_none_mount_dir(self) -> None:
        """Test unmount_container with None as mount directory string."""
        container_id: str = "test_id"
        unmount_container(container_id, None)  # type: ignore
        self.mock_os_path_ismount.assert_not_called()
        self.mock_subprocess_run.assert_not_called()
        self.mock_logger.debug.assert_any_call(
            "Container mountpoint %s for container %s does not exist",
            None,
            container_id,
        )

    def test_unmount_container_failure(self) -> None:
        """Test unmount_container when umount command fails."""
        container_id: str = "test_id"
        container_mount_dir: str = "/mnt/container123"
        self.mock_os_path_ismount.return_value = True

        unmount_command: list[str] = [
            "umount",
            container_mount_dir,
        ]

        expected_stderr: str = "umount command failed internally"

        self.mock_subprocess_run.side_effect = subprocess.CalledProcessError(
            returncode=1, cmd=" ".join(unmount_command), stderr=expected_stderr
        )

        unmount_container(container_id, container_mount_dir)

        self.mock_subprocess_run.assert_called_once_with(
            unmount_command,
            capture_output=True,
            check=True,
            text=True,
            timeout=60,
        )
        self.mock_logger.error.assert_any_call(
            "Exception occurred while unmounting: %s: %s",
            container_mount_dir,
            expected_stderr,
        )

    def test_unmount_container_timeout(self) -> None:
        """Test unmount_container when umount command times out."""
        container_id: str = "test_id"
        container_mount_dir: str = "/mnt/container123"
        self.mock_os_path_ismount.return_value = True
        self.mock_subprocess_run.side_effect = subprocess.TimeoutExpired(
            cmd="umount", timeout=60
        )

        unmount_container(container_id, container_mount_dir)

        self.mock_subprocess_run.assert_called_once()
        self.mock_logger.error.assert_any_call(
            "Timeout expired while unmounting %s",
            container_mount_dir,
        )
        self.mock_log_entry.assert_not_called()

    @patch("src.utils.open", new_callable=mock.mock_open)
    def test_log_entry_success(self, mock_open_file) -> None:
        """Test successful log_entry."""
        mock_log_file_instance = mock.MagicMock()
        mock_log_file_instance.path = "/fake/output/test.log"
        message: str = "This is a test log message."

        log_entry(mock_log_file_instance, message)

        mock_open_file.assert_called_once_with(
            mock_log_file_instance.path, "a", encoding="utf-8"
        )
        # Check that write was called with the message and then with a newline
        mock_open_file().write.assert_any_call(message)
        mock_open_file().write.assert_any_call("\n")
        self.mock_logger.error.assert_not_called()

    @patch("src.utils.open", new_callable=mock.mock_open)
    def test_log_entry_file_not_found_error(self, mock_open_file) -> None:
        """Test log_entry with FileNotFoundError."""
        mock_log_file_instance = mock.MagicMock()
        mock_log_file_instance.path = "/fake/output/non_existent_dir/test.log"
        message: str = "This message won't be written due to FileNotFoundError."
        exception_instance = FileNotFoundError("File not found")

        mock_open_file.side_effect = exception_instance

        log_entry(mock_log_file_instance, message)

        mock_open_file.assert_called_once_with(
            mock_log_file_instance.path, "a", encoding="utf-8"
        )
        self.mock_logger.error.assert_called_once_with(
            "Failed to write to log file %s: %s",
            mock_log_file_instance.path,
            exception_instance,
        )
        self.mock_logger.info.assert_called_once_with(
            "Original log message: %s", message
        )

    @patch("src.utils.open", new_callable=mock.mock_open)
    def test_log_entry_permission_error(self, mock_open_file) -> None:
        """Test log_entry with PermissionError."""
        mock_log_file_instance = mock.MagicMock()
        mock_log_file_instance.path = "/fake/output/permission_denied.log"
        message: str = "This message won't be written due to PermissionError."
        exception_instance = PermissionError("Permission denied")

        mock_open_file.side_effect = exception_instance

        log_entry(mock_log_file_instance, message)

        mock_open_file.assert_called_once_with(
            mock_log_file_instance.path, "a", encoding="utf-8"
        )
        self.mock_logger.error.assert_called_once_with(
            "Failed to write to log file %s: %s",
            mock_log_file_instance.path,
            exception_instance,
        )
        self.mock_logger.info.assert_called_once_with(
            "Original log message: %s", message
        )

    @patch("src.utils.open", new_callable=mock.mock_open)
    def test_log_entry_os_error(self, mock_open_file) -> None:
        """Test log_entry with a generic OSError."""
        mock_log_file_instance = mock.MagicMock()
        mock_log_file_instance.path = "/fake/output/os_error.log"
        message: str = "This message won't be written due to OSError."
        exception_instance = OSError("Some OS error")

        mock_open_file.side_effect = exception_instance

        log_entry(mock_log_file_instance, message)

        mock_open_file.assert_called_once_with(
            mock_log_file_instance.path, "a", encoding="utf-8"
        )
        self.mock_logger.error.assert_called_once_with(
            "Failed to write to log file %s: %s",
            mock_log_file_instance.path,
            exception_instance,
        )
        self.mock_logger.info.assert_called_once_with(
            "Original log message: %s", message
        )


class TestContainerRootExists(unittest.TestCase):
    """Tests for container_root_exists against direct candidate paths."""

    def test_var_lib_docker_valid(self) -> None:
        """Detects Docker root under var/lib/docker."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(os.path.join(mountpoint, "var", "lib", "docker", "containers"))
            self.assertTrue(container_root_exists(mountpoint))

    def test_var_lib_containerd_valid_containers_dir(self) -> None:
        """Detects containerd root under var/lib/containerd with 'containers' dir."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(mountpoint, "var", "lib", "containerd", "containers")
            )
            self.assertTrue(container_root_exists(mountpoint))

    def test_var_lib_containerd_valid_content_dir(self) -> None:
        """Detects containerd root with 'io.containerd.content.v1.content' dir."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(
                    mountpoint,
                    "var",
                    "lib",
                    "containerd",
                    "io.containerd.content.v1.content",
                )
            )
            self.assertTrue(container_root_exists(mountpoint))

    def test_dedicated_var_partition_lib_roots(self) -> None:
        """Detects lib/docker and lib/containerd when /var is mounted directly."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(os.path.join(mountpoint, "lib", "docker", "containers"))
            self.assertTrue(container_root_exists(mountpoint))

        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(
                    mountpoint,
                    "lib",
                    "containerd",
                    "io.containerd.content.v1.content",
                )
            )
            self.assertTrue(container_root_exists(mountpoint))

    def test_cos_stateful_partition_var_overlay_roots(self) -> None:
        """Detects GKE Container-Optimized OS var_overlay roots when stateful partition is mounted directly."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(mountpoint, "var_overlay", "lib", "docker", "containers")
            )
            self.assertTrue(container_root_exists(mountpoint))

        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(
                    mountpoint,
                    "var_overlay",
                    "lib",
                    "containerd",
                    "io.containerd.content.v1.content",
                )
            )
            self.assertTrue(container_root_exists(mountpoint))

    def test_cos_stateful_partition_roots(self) -> None:
        """Detects GKE Container-Optimized OS stateful_partition container roots."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(
                os.path.join(
                    mountpoint,
                    "mnt",
                    "stateful_partition",
                    "var",
                    "lib",
                    "containerd",
                    "io.containerd.content.v1.content",
                )
            )
            self.assertTrue(container_root_exists(mountpoint))

    def test_no_valid_markers_returns_false(self) -> None:
        """Returns False when candidate directories lack container root markers."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(os.path.join(mountpoint, "var", "lib", "docker", "tmp"))
            os.makedirs(os.path.join(mountpoint, "var", "lib", "containerd", "tmpmounts"))
            self.assertFalse(container_root_exists(mountpoint))

    def test_non_existent_dirs_returns_false(self) -> None:
        """Returns False when mountpoint has no candidate directories or does not exist."""
        with tempfile.TemporaryDirectory() as mountpoint:
            # Arbitrary unrelated directory named docker should not match.
            os.makedirs(os.path.join(mountpoint, "home", "user", "docker", "containers"))
            self.assertFalse(container_root_exists(mountpoint))
            non_existent = os.path.join(mountpoint, "does_not_exist")
            self.assertFalse(container_root_exists(non_existent))

    def test_out_of_mount_symlinks_rejected(self) -> None:
        """Rejects symlinks inside untrusted disk images that escape mountpoint."""
        with (
            tempfile.TemporaryDirectory() as base_dir,
            tempfile.TemporaryDirectory() as outside_dir,
        ):
            mountpoint = os.path.join(base_dir, "mnt")
            sibling_outside = os.path.join(base_dir, "mnt_outside")
            os.makedirs(os.path.join(mountpoint, "var", "lib"))
            os.makedirs(os.path.join(outside_dir, "containers"))
            os.makedirs(os.path.join(sibling_outside, "containers"))

            # Direct symlink to an outside directory containing marker.
            os.symlink(
                outside_dir, os.path.join(mountpoint, "var", "lib", "docker")
            )
            # Sibling prefix path (mnt vs mnt_outside) must also be rejected.
            os.symlink(
                sibling_outside, os.path.join(mountpoint, "var", "lib", "containerd")
            )
            # Ancestor symlink (lib -> outside_dir) must also be rejected.
            os.makedirs(os.path.join(outside_dir, "docker", "containers"))
            os.symlink(outside_dir, os.path.join(mountpoint, "lib"))

            self.assertFalse(container_root_exists(mountpoint))

    def test_in_mount_symlink_allowed(self) -> None:
        """Allows symlinks that resolve strictly within mountpoint."""
        with tempfile.TemporaryDirectory() as mountpoint:
            real_root = os.path.join(mountpoint, "data", "docker")
            os.makedirs(os.path.join(real_root, "containers"))
            os.makedirs(os.path.join(mountpoint, "var", "lib"))
            os.symlink(
                os.path.join("..", "..", "data", "docker"),
                os.path.join(mountpoint, "var", "lib", "docker"),
            )
            self.assertTrue(container_root_exists(mountpoint))

    @patch("src.utils.os.listdir", side_effect=PermissionError("permission denied"))
    def test_oserror_on_listdir_handled(self, _mock_listdir) -> None:
        """Handles OSError when listing a candidate directory."""
        with tempfile.TemporaryDirectory() as mountpoint:
            os.makedirs(os.path.join(mountpoint, "var", "lib", "docker"))
            self.assertFalse(container_root_exists(mountpoint))


if __name__ == "__main__":
    unittest.main()
