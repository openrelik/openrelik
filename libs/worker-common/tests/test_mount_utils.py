# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import contextlib
import gc
import os
import sys
import tempfile
import threading
import time
import unittest
import subprocess
from fakeredis import FakeStrictRedis
from pathlib import Path
from redis.exceptions import ConnectionError as RedisConnectionError
from unittest.mock import patch

from openrelik_worker_common import mount_utils


@unittest.skipIf(sys.platform != "linux", "Linux-only integration tests requiring loop/NBD devices and root/sudo privileges")
class Utils(unittest.TestCase):
    """Test the mount utils functions."""

    mountroot = "./mnt"
    ewf_image_path = "/mock/evidence.E01"
    redis_client = None

    @classmethod
    def setUpClass(self):
        # Setup fake redis client
        self.redis_client = FakeStrictRedis(server_type="redis")

    def SetUp(self):
        pass

    def assertFileExists(self, path):
        """Helper function to check if file exists."""
        if not Path(path).resolve().is_file():
            raise AssertionError(f"File does not exist: {path}")

    def assertFileDoesNotExists(self, path):
        """Helper function to check if file does not exists."""
        if Path(path).resolve().is_file():
            raise AssertionError(f"File exists: {path}")

    def _setup_device(self, image_path):
        bd = mount_utils.BlockDevice(image_path)
        bd.setup()
        self.addCleanup(bd.umount)
        return bd

    def test_BlkInfo(self):
        bd = self._setup_device("./test_data/image_vfat.img")
        self.assertRegex(bd.blkdevice, r"^/dev/loop\d+$")
        rdev = os.stat(bd.blkdevice).st_rdev
        devices = bd.blkdeviceinfo["blockdevices"]
        self.assertEqual(len(devices), 1)
        dev = dict(devices[0])
        # lsblk output varies by util-linux version: unmounted devices report
        # "mountpoints": [null] on older releases and [] on newer ones.
        self.assertIn(dev.pop("mountpoints", []), ([], [None]))
        self.assertEqual(
            dev,
            {
                "name": Path(bd.blkdevice).name,
                "maj:min": f"{os.major(rdev)}:{os.minor(rdev)}",
                "rm": False,
                "size": 1048576,
                "ro": True,
                "type": "loop",
            },
        )

    @patch("openrelik_worker_common.mount_utils.BlockDevice._losetup")
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_BlkInfoError(self, mock_subprocess, mock_losetup):
        mock_losetup.return_value = "/dev/loop0"
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="this is not valid JSON", returncode=0
        )
        with self.assertRaises(RuntimeError):
            mount_utils.BlockDevice("./test_data/image_vfat.img").setup()

        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stderr="device not found /dev/loop0", returncode=1
        )
        with self.assertRaises(RuntimeError) as e:
            mount_utils.BlockDevice("./test_data/image_vfat.img").setup()
        self.assertEqual(
            str(e.exception),
            "Error lsblk: device not found /dev/loop0 None",
        )

    def test_GetFsTypeVfat(self):
        bd = self._setup_device("./test_data/image_vfat.img")
        self.assertEqual(bd._get_fstype(bd.blkdevice), "vfat")

    def test_GetFsTypeExt4MultiplePartitions(self):
        bd = self._setup_device("./test_data/image_with_partitions.img")
        for partition in bd.partitions:
            t = bd._get_fstype(partition.strip())
            self.assertEqual(t, "ext4")

    @patch("openrelik_worker_common.mount_utils.BlockDevice._get_hostname")
    @patch("openrelik_worker_common.mount_utils.redis.Redis.from_url")
    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_GetFreeNbDevice(self, mock_partition, mock_redisclient, mock_get_hostname):
        mock_partition.return_value = True
        mock_redisclient.return_value = self.redis_client
        mock_get_hostname.return_value = "random_host_name"

        bd = self._setup_device("./test_data/image_with_partitions.qcow2")
        self.assertEqual(bd.blkdevice, "/dev/nbd0")
        self.assertIsNotNone(bd.redis_lock)
        self.assertEqual(bd.redis_lock.name, "random_host_name-/dev/nbd0")
        self.assertEqual(
            bd.redis_client.get("random_host_name-/dev/nbd0"), bd.redis_lock.local.token
        )

        bd2 = self._setup_device("./test_data/image_with_partitions.qcow2")
        self.assertEqual(bd2.blkdevice, "/dev/nbd1")
        self.assertIsNotNone(bd2.redis_lock)
        self.assertEqual(bd2.redis_lock.name, "random_host_name-/dev/nbd1")
        self.assertEqual(
            bd2.redis_client.get("random_host_name-/dev/nbd1"),
            bd2.redis_lock.local.token,
        )

        bd._release_redis_lock()
        self.assertIsNone(bd.redis_client.get("random_host_name-/dev/nbd0"))
        bd2._release_redis_lock()
        self.assertIsNone(bd2.redis_client.get("random_host_name-/dev/nbd1"))

    @patch("openrelik_worker_common.mount_utils.BlockDevice._get_hostname")
    @patch("openrelik_worker_common.mount_utils.redis.Redis.from_url")
    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_GetFreeNbDeviceNoDevicesAvailable(
        self, mock_partition, mock_redisclient, mock_get_hostname
    ):
        mock_partition.return_value = True
        mock_redisclient.return_value = self.redis_client
        mock_get_hostname.return_value = "random_host_name"

        # lock all devices
        for device_number in range(mount_utils.BlockDevice.MAX_NBD_DEVICES + 1):
            devname = f"/dev/nbd{device_number}"
            lock = self.redis_client.lock(
                name=f"random_host_name-{devname}",
                timeout=mount_utils.BlockDevice.LOCK_TIMEOUT_SECONDS,
                blocking=False,
            )
            lock.acquire()

        with self.assertRaises(RuntimeError) as e:
            bd = mount_utils.BlockDevice("./test_data/image_with_partitions.qcow2")
            bd.setup()
        self.assertEqual(
            str(e.exception),
            "Error getting free NBD device: All NBD devices locked!",
        )

    @patch("openrelik_worker_common.mount_utils.socket.gethostname")
    def test_GetHostNameSocket(self, mock_socket):
        mock_socket.return_value = "myhostname"
        hostname = mount_utils.BlockDevice._get_hostname(None)
        self.assertEqual(hostname, "myhostname")

    @patch("openrelik_worker_common.mount_utils.os.environ.get")
    def test_GetHostNameENV(self, mock_env):
        mock_env.return_value = "mynodename"
        hostname = mount_utils.BlockDevice._get_hostname(None)
        self.assertEqual(hostname, "mynodename")

    def test_LoSetup(self):
        bd = self._setup_device("./test_data/image_vfat.img")
        self.assertRegex(bd.blkdevice, r"^/dev/loop\d+$")

    def test_LoSetupFail(self):
        with self.assertRaises(RuntimeError) as e:
            mount_utils.BlockDevice("imagedoesnotexist").setup()
        self.assertEqual(
            str(e.exception),
            "image_path does not exist: imagedoesnotexist",
        )

    def test_MountLVM2Member(self):
        bd = self._setup_device("./test_data/image_lvm2.img")
        bd.mountroot = self.mountroot
        # "LVM2_member" fstype is not in the list of partitions, see FR at
        # https://github.com/openrelik/openrelik-workers/issues/201
        # So nothing is mounted from this test image.
        bd.mount()
        self.assertEqual(bd.mountpoints, [])

    def test_MountNoPartitions(self):
        bd = self._setup_device("./test_data/image_without_partitions.img")
        bd.mountroot = self.mountroot
        bd.mount()

        for folder in bd.mountpoints:
            self.assertFileExists(f"{folder}/testfile.txt")

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_MountWithPartitions(self, mock_important):
        mock_important.return_value = True

        bd = self._setup_device("./test_data/image_with_partitions.img")
        bd.mountroot = self.mountroot
        bd.mount()

        for folder in bd.mountpoints:
            self.assertFileExists(f"{folder}/testfile.txt")

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    @patch.object(mount_utils.BlockDevice, "_get_free_nbd_device")
    def test_MountWithQCOW2Partitions(self, mock_nbd, mock_important):
        mock_important.return_value = True
        mock_nbd.return_value = "/dev/nbd0"

        bd = self._setup_device("./test_data/image_with_partitions.qcow2")
        bd.mountroot = self.mountroot
        bd.mount()

        for folder in bd.mountpoints:
            self.assertFileExists(f"{folder}/testfile.txt")

    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    @patch.object(mount_utils.BlockDevice, "_get_free_nbd_device")
    def test_MountWithQCOW2Error(self, mock_nbd, mock_pathlib, mock_subprocess):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="not a qcow file", returncode=1
        )
        mock_pathlib.returnvalue = True
        mock_nbd.return_value = "/dev/nbd0"

        with self.assertRaises(RuntimeError) as e:
            mount_utils.BlockDevice("./test_data/nonexistent_qcow2_image.qcow2").setup()
        self.assertEqual(
            str(e.exception),
            "Error running qemu-nbd: None not a qcow file",
        )

    @patch.object(mount_utils.BlockDevice, "_parse_partitions")
    @patch.object(mount_utils.BlockDevice, "_blkinfo")
    @patch.object(mount_utils.BlockDevice, "_losetup")
    @patch.object(mount_utils.BlockDevice, "_required_modules_loaded")
    @patch.object(mount_utils.BlockDevice, "_required_tools_available")
    @patch.object(mount_utils.BlockDevice, "_ewfmount")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    def test_EwfSetupUsesLoopDeviceWithoutNbdModuleCheck(
        self,
        mock_path_exists,
        mock_ewfmount,
        mock_tools,
        mock_modules,
        mock_losetup,
        mock_blkinfo,
        mock_parse_partitions,
    ):
        mock_path_exists.return_value = True
        mock_ewfmount.return_value = "/mnt/openrelik-ewf-test/ewf1"
        mock_losetup.return_value = "/dev/loop0"
        mock_blkinfo.return_value = {"blockdevices": []}
        mock_parse_partitions.return_value = []

        bd = mount_utils.BlockDevice(self.ewf_image_path)
        bd.setup()

        mock_ewfmount.assert_called_once_with()
        mock_modules.assert_not_called()
        mock_losetup.assert_called_once_with()
        self.assertEqual(bd.original_image_path, self.ewf_image_path)
        self.assertEqual(bd.image_path, "/mnt/openrelik-ewf-test/ewf1")
        self.assertEqual(bd.blkdevice, "/dev/loop0")

    @patch.object(mount_utils.BlockDevice, "_ewfumount")
    @patch.object(mount_utils.BlockDevice, "_losetup")
    @patch.object(mount_utils.BlockDevice, "_required_tools_available")
    @patch.object(mount_utils.BlockDevice, "_ewfmount")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    def test_EwfSetupCleansUpEwfMountOnFailure(
        self,
        mock_path_exists,
        mock_ewfmount,
        mock_tools,
        mock_losetup,
        mock_ewfumount,
    ):
        mock_path_exists.return_value = True
        mock_losetup.side_effect = RuntimeError("losetup failed")

        bd = mount_utils.BlockDevice(self.ewf_image_path)

        def _ewfmount():
            bd.ewf_mount_path = "/mnt/openrelik-ewf-test"
            return "/mnt/openrelik-ewf-test/ewf1"

        mock_ewfmount.side_effect = _ewfmount

        with self.assertRaises(RuntimeError) as e:
            bd.setup()

        self.assertEqual(str(e.exception), "losetup failed")
        mock_ewfumount.assert_called_once_with()

    @patch.object(mount_utils.BlockDevice, "_ewfumount")
    @patch.object(mount_utils.BlockDevice, "_detach_device")
    @patch.object(mount_utils.BlockDevice, "_parse_partitions")
    @patch.object(mount_utils.BlockDevice, "_blkinfo")
    @patch.object(mount_utils.BlockDevice, "_losetup")
    @patch.object(mount_utils.BlockDevice, "_required_tools_available")
    @patch.object(mount_utils.BlockDevice, "_ewfmount")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    def test_EwfSetupCleansUpBlockDeviceAndEwfMountOnFailure(
        self,
        mock_path_exists,
        mock_ewfmount,
        mock_tools,
        mock_losetup,
        mock_blkinfo,
        mock_parse_partitions,
        mock_detach_device,
        mock_ewfumount,
    ):
        mock_path_exists.return_value = True
        mock_losetup.return_value = "/dev/loop0"
        mock_blkinfo.side_effect = RuntimeError("lsblk failed")

        bd = mount_utils.BlockDevice(self.ewf_image_path)

        def _ewfmount():
            bd.ewf_mount_path = "/mnt/openrelik-ewf-test"
            return "/mnt/openrelik-ewf-test/ewf1"

        mock_ewfmount.side_effect = _ewfmount

        with self.assertRaises(RuntimeError) as e:
            bd.setup()

        self.assertEqual(str(e.exception), "lsblk failed")
        mock_detach_device.assert_called_once_with()
        mock_ewfumount.assert_called_once_with()
        mock_parse_partitions.assert_not_called()

    @patch.object(mount_utils.BlockDevice, "_ewfumount")
    @patch.object(mount_utils.BlockDevice, "_losetup")
    @patch.object(mount_utils.BlockDevice, "_required_tools_available")
    @patch.object(mount_utils.BlockDevice, "_ewfmount")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    def test_EwfSetupReportsOriginalErrorWhenCleanupFails(
        self,
        mock_path_exists,
        mock_ewfmount,
        mock_tools,
        mock_losetup,
        mock_ewfumount,
    ):
        mock_path_exists.return_value = True
        mock_losetup.side_effect = RuntimeError("losetup failed")
        mock_ewfumount.side_effect = RuntimeError("cleanup failed")

        bd = mount_utils.BlockDevice(self.ewf_image_path)

        def _ewfmount():
            bd.ewf_mount_path = "/mnt/openrelik-ewf-test"
            return "/mnt/openrelik-ewf-test/ewf1"

        mock_ewfmount.side_effect = _ewfmount

        with self.assertLogs("openrelik_worker_common.mount_utils", level="ERROR"):
            with self.assertRaises(RuntimeError) as e:
                bd.setup()

        self.assertEqual(str(e.exception), "losetup failed")
        mock_ewfumount.assert_called_once_with()

    @patch("openrelik_worker_common.mount_utils.tempfile.mkdtemp")
    @patch("openrelik_worker_common.mount_utils.shutil.which")
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    @patch("openrelik_worker_common.mount_utils.os.path.exists")
    def test_EwfMountUsesMountroot(
        self, mock_exists, mock_subprocess, mock_which, mock_mkdtemp
    ):
        mock_which.return_value = "/usr/bin/ewfmount"
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=0
        )
        mock_mkdtemp.return_value = "/custom-mnt/openrelik-ewf-test"
        mock_exists.return_value = True

        bd = mount_utils.BlockDevice(self.ewf_image_path)
        bd.mountroot = "/custom-mnt"
        raw_image_path = bd._ewfmount()

        mock_mkdtemp.assert_called_once_with(
            prefix="openrelik-ewf-", dir="/custom-mnt"
        )
        self.assertEqual(raw_image_path, "/custom-mnt/openrelik-ewf-test/ewf1")

    @patch("openrelik_worker_common.mount_utils.shutil.rmtree")
    @patch("openrelik_worker_common.mount_utils.time.sleep")
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    @patch("openrelik_worker_common.mount_utils.shutil.which")
    def test_EwfUmountKeepsMountPathOnFailure(
        self, mock_which, mock_subprocess, mock_sleep, mock_rmtree
    ):
        mock_which.return_value = "/usr/bin/tool"
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="target is busy", returncode=1
        )

        bd = mount_utils.BlockDevice(self.ewf_image_path)
        bd.ewf_mount_path = "/mnt/openrelik-ewf-test"

        with self.assertRaises(RuntimeError) as e:
            bd._ewfumount()

        self.assertIn("Error unmounting EWF image mount", str(e.exception))
        self.assertEqual(bd.ewf_mount_path, "/mnt/openrelik-ewf-test")
        mock_sleep.assert_called_once_with(0.2)
        mock_rmtree.assert_not_called()

    @patch.object(mount_utils.BlockDevice, "_parse_partitions")
    @patch.object(mount_utils.BlockDevice, "_blkinfo")
    @patch.object(mount_utils.BlockDevice, "_nbdsetup")
    @patch.object(mount_utils.BlockDevice, "_required_modules_loaded")
    @patch.object(mount_utils.BlockDevice, "_required_tools_available")
    @patch("openrelik_worker_common.mount_utils.redis.Redis.from_url")
    @patch("openrelik_worker_common.mount_utils.pathlib.Path.exists")
    def test_QcowSetupChecksNbdModule(
        self,
        mock_path_exists,
        mock_redis,
        mock_tools,
        mock_modules,
        mock_nbdsetup,
        mock_blkinfo,
        mock_parse_partitions,
    ):
        mock_path_exists.return_value = True
        mock_nbdsetup.return_value = "/dev/nbd0"
        mock_blkinfo.return_value = {"blockdevices": []}
        mock_parse_partitions.return_value = []

        bd = mount_utils.BlockDevice("./test_data/image_with_partitions.qcow2")
        bd.setup()

        mock_modules.assert_called_once_with()
        mock_nbdsetup.assert_called_once_with()
        self.assertEqual(bd.blkdevice, "/dev/nbd0")

    @patch.object(mount_utils.BlockDevice, "_ewfumount")
    @patch.object(mount_utils.BlockDevice, "_detach_device")
    @patch.object(mount_utils.BlockDevice, "_umount_all")
    def test_UmountCleansUpEwfMount(
        self, mock_umount_all, mock_detach_device, mock_ewfumount
    ):
        bd = mount_utils.BlockDevice(self.ewf_image_path)
        bd.blkdevice = "/dev/loop0"
        bd.ewf_mount_path = "/mnt/openrelik-ewf-test"

        bd.umount()

        mock_umount_all.assert_called_once_with()
        mock_detach_device.assert_called_once_with()
        mock_ewfumount.assert_called_once_with()

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_MountWithNonExistingPartition(self, mock_important):
        mock_important.return_value = True

        bd = self._setup_device("./test_data/image_with_partitions.img")
        bd.mountroot = self.mountroot

        missing_partition = f"{bd.blkdevice}p999"
        with self.assertRaises(RuntimeError) as e:
            bd.mount(partition_name=missing_partition)
        self.assertEqual(
            str(e.exception),
            f"Error running mount: partition name {missing_partition} not found",
        )

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_MountWithNamedPartition(self, mock_important):
        mock_important.return_value = True

        bd = self._setup_device("./test_data/image_with_partitions.img")
        bd.mountroot = self.mountroot
        bd.mount(partition_name=f"{bd.blkdevice}p1")

        for folder in bd.mountpoints:
            self.assertFileExists(f"{folder}/testfile.txt")

    def test_MountNothingTodo(self):
        bd = mount_utils.BlockDevice("./test_data/image_with_partitions.img")
        bd.blkdevice = "/dev/doesnotexist"
        bd.partitions = ""

        with self.assertRaises(RuntimeError) as e:
            bd.mount()
        self.assertEqual(
            str(e.exception),
            "Error running blkid on /dev/doesnotexist:  ",
        )

    def test_MountNoPartitionsOrFs(self):
        bd = mount_utils.BlockDevice("./test_data/image_without_partitions_or_fs.img")
        bd.setup()
        bd.mountroot = self.mountroot
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ) as cm:
            mountpoints = bd.mount()
        self.assertEqual(mountpoints, [])
        self.assertEqual(bd.mountpoints, [])
        self.assertTrue(
            any("as fs type not available!" in entry for entry in cm.output)
        )
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))
        bd.umount()

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_ParsePartitionsEmpty(self, mock_important):
        mock_important.return_value = True

        bd = self._setup_device("./test_data/image_vfat.img")
        self.assertEqual(bd.partitions, [])

    @patch.object(mount_utils.BlockDevice, "_is_important_partition")
    def test_ParsePartitions(self, mock_important):
        mock_important.return_value = True

        bd = self._setup_device("./test_data/image_with_partitions.img")
        self.assertRegex(bd.blkdevice, r"^/dev/loop\d+$")
        self.assertEqual(
            bd.partitions, [f"{bd.blkdevice}p1", f"{bd.blkdevice}p2"]
        )

    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_DetachDevice(self, mock_subprocess):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="Device does not exist", stderr="", returncode=1
        )
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img")
        bd.blkdevice = "/dev/nbd0"
        with self.assertRaises(RuntimeError) as e:
            bd._detach_device()
        self.assertEqual(
            str(e.exception),
            "Error detaching block device:  Device does not exist",
        )

    def test_Umount(self):
        bd = self._setup_device("./test_data/image_vfat.img")
        bd.mountroot = self.mountroot
        bd.mount()
        mountpoints = bd.mountpoints.copy()
        bd.umount()

        self.assertEqual(bd.mountpoints, [])
        for folder in mountpoints:
            self.assertFileDoesNotExists(folder)

    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_UmountFail(self, mock_subprocess):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="umount failed.", returncode=1
        )
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img")
        bd.mountpoints = ["/mnt/folder"]

        with self.assertRaises(RuntimeError) as e:
            bd._umount_all()
        self.assertEqual(
            str(e.exception),
            "Error running umount on /mnt/folder: umount failed. ",
        )

    @patch.object(mount_utils.BlockDevice, "_get_fstype")
    def test_IsImportantPartition(self, mock_fstype):
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img")
        partition = {"name": "loop0p1", "size": 1000000000}

        mock_fstype.return_value = "ext4"
        self.assertTrue(bd._is_important_partition(partition))

        mock_fstype.return_value = "typenotsupported"
        self.assertFalse(bd._is_important_partition(partition))

    @patch("openrelik_worker_common.mount_utils.shutil.which")
    def test_RequiredToolsAvailable_all_tools_available(self, mock_which):
        mock_which.return_value = "/path/to/tool"
        result = mount_utils.BlockDevice._required_tools_available(None)
        self.assertTrue(result)

    @patch("openrelik_worker_common.mount_utils.shutil.which")
    def test_RequiredToolsAvailable_no_tools_available(self, mock_which):
        mock_which.return_value = None
        with self.assertRaises(
            RuntimeError,
        ) as e:
            mount_utils.BlockDevice._required_tools_available(None)
        self.assertEqual(
            str(e.exception),
            "Missing required tools: lsblk blkid mount qemu-nbd sudo fdisk ntfsinfo. Make sure you have the fdisk, qemu-utils and ntfs-3g packages installed!",
        )

    @patch("openrelik_worker_common.mount_utils.shutil.which")
    def test_RequiredToolsAvailable__some_tools_available(self, mock_which):
        mock_which.side_effect = [
            "/path/to/lsblk",
            None,
            "/path/to/mount",
            None,
            None,
            "/path/to/partprobe",
            "/path/to/ntfsinfo",
        ]
        with self.assertRaises(
            RuntimeError,
        ) as e:
            mount_utils.BlockDevice._required_tools_available(None)
        self.assertEqual(
            str(e.exception),
            "Missing required tools: blkid qemu-nbd sudo. Make sure you have the fdisk, qemu-utils and ntfs-3g packages installed!",
        )

    def test_GetMountPath_default(self):
        bd = mount_utils.BlockDevice(
            "./test_data/image_vfat.img", max_mountpath_size=10
        )
        bd.mountroot = "/mnt"  # length = 4
        mountpath = bd._get_mount_path()

        self.assertEqual(len(mountpath), 10)  # path == "/mnt/{uuid}", length == 10

    def test_GetMountPath_max(self):
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img")
        bd.mountroot = "/mnt"  # length = 4
        mountpath = bd._get_mount_path()

        self.assertEqual(len(mountpath), 37)  # path == "/mnt/{uuid}", length == 37

    def test_GetMountPath_error(self):
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img", max_mountpath_size=5)
        bd.mountroot = "/mnt"  # length = 4

        with self.assertRaises(
            RuntimeError,
        ) as e:
            bd._get_mount_path()
        self.assertEqual(
            str(e.exception),
            "Error generating mount path: the max_mount_path size (5) is too short, please choose a larger maximum mountpath size, minimum is self.mountroot + 1",
        )

    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_IsImportantPartitionNone(self, mock_subprocess):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=0
        )
        bd = mount_utils.BlockDevice("./test_data/image_vfat.img")
        partition = {"name": "test_partition_name", "size": 1000000000}
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ) as cm:
            bd._is_important_partition(partition)
            self.assertEqual(
                cm.output,
                [
                    "WARNING:openrelik_worker_common.mount_utils:Ignoring partition /dev/test_partition_name as fs type not available!"
                ],
            )

    @classmethod
    def tearDownClass(self):
        pass


@contextlib.contextmanager
def _patch_qcow2_setup(
    bd: mount_utils.BlockDevice,
    fake_redis: FakeStrictRedis,
    *,
    hostname: str = "test_host",
    sys_block_path: Path | None = None,
    subprocess_side_effect=None,
    blkinfo_side_effect=None,
    sleep_side_effect=None,
):
    subprocess_kwargs = (
        {"side_effect": subprocess_side_effect}
        if subprocess_side_effect is not None
        else {
            "return_value": subprocess.CompletedProcess(
                args=[], stdout="", stderr="", returncode=0
            )
        }
    )
    blkinfo_kwargs = (
        {"side_effect": blkinfo_side_effect}
        if blkinfo_side_effect is not None
        else {"return_value": {"blockdevices": []}}
    )
    sleep_kwargs = (
        {"side_effect": sleep_side_effect}
        if sleep_side_effect is not None
        else {}
    )
    with contextlib.ExitStack() as stack:
        if sys_block_path is not None:
            stack.enter_context(
                patch.object(mount_utils.BlockDevice, "SYS_BLOCK_PATH", sys_block_path)
            )
        stack.enter_context(
            patch(
                "openrelik_worker_common.mount_utils.pathlib.Path.exists",
                return_value=True,
            )
        )
        stack.enter_context(
            patch.object(bd, "_required_tools_available", return_value=True)
        )
        stack.enter_context(patch.object(bd, "_required_modules_loaded"))
        stack.enter_context(
            patch(
                "openrelik_worker_common.mount_utils.redis.Redis.from_url",
                return_value=fake_redis,
            )
        )
        stack.enter_context(patch.object(bd, "_get_hostname", return_value=hostname))
        stack.enter_context(
            patch("openrelik_worker_common.mount_utils.time.sleep", **sleep_kwargs)
        )
        stack.enter_context(
            patch(
                "openrelik_worker_common.mount_utils.subprocess.run",
                **subprocess_kwargs,
            )
        )
        stack.enter_context(patch.object(bd, "_blkinfo", **blkinfo_kwargs))
        stack.enter_context(patch.object(bd, "_parse_partitions", return_value=[]))
        yield


class TestBlockDeviceRedisLock(unittest.TestCase):
    """Unit tests for QCOW2 NBD Redis lock renewal and safe idempotent release."""

    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        sys_block_patch = patch.object(
            mount_utils.BlockDevice,
            "SYS_BLOCK_PATH",
            Path(tmpdir.name) / "missing_sys_block",
        )
        sys_block_patch.start()
        self.addCleanup(sys_block_patch.stop)

    def _setup_qcow2_block_device(
        self, fake_redis: FakeStrictRedis, hostname: str = "test_host"
    ) -> mount_utils.BlockDevice:
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        with _patch_qcow2_setup(bd, fake_redis, hostname=hostname):
            bd.setup()
        return bd

    def test_UmountIdempotentOnQcow2(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = self._setup_qcow2_block_device(fake_redis)
        self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd0"))

        with patch(
            "openrelik_worker_common.mount_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=[], stdout="", stderr="", returncode=0
            ),
        ):
            bd.umount()
            self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
            self.assertIsNone(bd.redis_lock)
            # Second umount() call must be a safe no-op without LockNotOwnedError.
            bd.umount()

    def test_UmountWhenRedisLockAlreadyExpired(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = self._setup_qcow2_block_device(fake_redis)
        # Simulate the Redis lock key expiring before umount() runs.
        fake_redis.delete("test_host-/dev/nbd0")

        with patch(
            "openrelik_worker_common.mount_utils.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=[], stdout="", stderr="", returncode=0
            ),
        ):
            with self.assertLogs(
                "openrelik_worker_common.mount_utils", level="WARNING"
            ) as cm:
                bd.umount()

        self.assertTrue(
            any("Could not release Redis lock" in entry for entry in cm.output)
        )
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))
        self.assertIsNone(bd.redis_lock)

    def test_LockRenewalExtendsTtlAndStopsOnUmount(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 0.05),
        ):
            bd = self._setup_qcow2_block_device(fake_redis)
            try:
                renew_thread = bd._lock_renew_thread
                self.assertIsNotNone(renew_thread)
                self.assertTrue(renew_thread.is_alive())

                # Drop TTL to 1 second and verify background renewal restores it.
                self.assertTrue(fake_redis.pexpire("test_host-/dev/nbd0", 1000))

                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    if fake_redis.pttl("test_host-/dev/nbd0") > 5000:
                        break
                    time.sleep(0.02)

                self.assertGreater(fake_redis.pttl("test_host-/dev/nbd0"), 5000)

                with patch(
                    "openrelik_worker_common.mount_utils.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        args=[], stdout="", stderr="", returncode=0
                    ),
                ):
                    bd.umount()

                self.assertFalse(renew_thread.is_alive())
                self.assertIsNone(bd._lock_renew_thread)
                self.assertIsNone(bd.redis_lock)
                self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
            finally:
                bd._release_redis_lock()

    def test_SetupFailureStopsRenewalAndReleasesRedisLock(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        with _patch_qcow2_setup(
            bd, fake_redis, blkinfo_side_effect=RuntimeError("lsblk failed")
        ):
            with self.assertRaises(RuntimeError) as ctx:
                bd.setup()

        self.assertEqual(str(ctx.exception), "lsblk failed")
        self.assertIsNone(bd.redis_lock)
        self.assertIsNone(bd._lock_renew_thread)
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))

    def test_SetupFailureWhenDetachFailsStopsRenewalWithoutReleasingLock(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        captured_thread = None

        def fail_blkinfo():
            nonlocal captured_thread
            captured_thread = bd._lock_renew_thread
            raise RuntimeError("lsblk failed")

        def run_cmd(cmd, **_kwargs):
            if "--disconnect" in cmd:
                return subprocess.CompletedProcess(
                    args=cmd, stdout="", stderr="device busy", returncode=1
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 0.05),
            _patch_qcow2_setup(
                bd,
                fake_redis,
                subprocess_side_effect=run_cmd,
                blkinfo_side_effect=fail_blkinfo,
            ),
        ):
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    bd.setup()

                self.assertEqual(str(ctx.exception), "lsblk failed")
                self.assertIsNotNone(captured_thread)
                self.assertFalse(captured_thread.is_alive())
                self.assertIsNone(bd._lock_renew_thread)
                self.assertEqual(bd.blkdevice, "/dev/nbd0")
                self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd0"))
            finally:
                bd._release_redis_lock()

    def test_SetupFailureOnNbdConnectReleasesRedisLockWithoutDetach(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        commands = []

        def run_cmd(cmd, **_kwargs):
            commands.append(cmd)
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="not a qcow2 file", returncode=1
            )

        with _patch_qcow2_setup(bd, fake_redis, subprocess_side_effect=run_cmd):
            with self.assertRaises(RuntimeError):
                bd.setup()

        self.assertIsNone(bd.blkdevice)
        self.assertIsNone(bd.redis_lock)
        self.assertIsNone(bd._lock_renew_thread)
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
        self.assertFalse(any("--disconnect" in cmd for cmd in commands))

    def test_LockRenewalStopsWhenLockLost(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 0.05),
        ):
            bd = self._setup_qcow2_block_device(fake_redis)
            try:
                renew_thread = bd._lock_renew_thread
                self.assertIsNotNone(renew_thread)
                with self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm:
                    fake_redis.delete("test_host-/dev/nbd0")
                    renew_thread.join(timeout=1.5)

                self.assertFalse(renew_thread.is_alive())
                self.assertTrue(
                    any("Failed to reacquire Redis lock" in entry for entry in cm.output)
                )
            finally:
                bd._release_redis_lock()

    def test_LockRenewalRetriesAfterTransientError(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 0.05),
        ):
            bd = self._setup_qcow2_block_device(fake_redis)
            try:
                renew_thread = bd._lock_renew_thread
                self.assertIsNotNone(renew_thread)
                real_reacquire = bd.redis_lock.reacquire
                failed_once = threading.Event()
                renewed_after_error = threading.Event()

                def flaky_reacquire():
                    if not failed_once.is_set():
                        fake_redis.pexpire("test_host-/dev/nbd0", 1000)
                        failed_once.set()
                        raise RedisConnectionError("redis temporarily unavailable")
                    result = real_reacquire()
                    renewed_after_error.set()
                    return result

                with (
                    self.assertLogs(
                        "openrelik_worker_common.mount_utils", level="WARNING"
                    ) as cm,
                    patch.object(bd.redis_lock, "reacquire", side_effect=flaky_reacquire),
                ):
                    self.assertTrue(renewed_after_error.wait(timeout=1.5))

                self.assertTrue(renew_thread.is_alive())
                self.assertGreater(fake_redis.pttl("test_host-/dev/nbd0"), 5000)
                self.assertTrue(
                    any("Error renewing Redis lock" in entry for entry in cm.output)
                )
            finally:
                bd._release_redis_lock()

    def test_UmountFailureStopsRenewalWithoutReleasingLock(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 0.05),
        ):
            bd = self._setup_qcow2_block_device(fake_redis)
            try:
                renew_thread = bd._lock_renew_thread
                self.assertIsNotNone(renew_thread)
                self.assertTrue(renew_thread.is_alive())

                with patch(
                    "openrelik_worker_common.mount_utils.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        args=[], stdout="", stderr="device busy", returncode=1
                    ),
                ):
                    with self.assertRaises(RuntimeError):
                        bd.umount()

                self.assertFalse(renew_thread.is_alive())
                self.assertIsNone(bd._lock_renew_thread)
                self.assertEqual(bd.blkdevice, "/dev/nbd0")
                self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd0"))
            finally:
                bd._release_redis_lock()

    def test_UmountWhenRedisConnectionFailsOnRelease(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = self._setup_qcow2_block_device(fake_redis)

        with (
            patch(
                "openrelik_worker_common.mount_utils.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    args=[], stdout="", stderr="", returncode=0
                ),
            ),
            patch.object(
                bd.redis_lock,
                "release",
                side_effect=RedisConnectionError("connection reset"),
            ),
            self.assertLogs(
                "openrelik_worker_common.mount_utils", level="WARNING"
            ) as cm,
        ):
            bd.umount()

        self.assertTrue(
            any("Could not release Redis lock" in entry for entry in cm.output)
        )
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))
        self.assertIsNone(bd.redis_lock)

    def test_LockRenewalStopsWhenBlockDeviceGarbageCollected(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        with (
            patch.object(mount_utils.BlockDevice, "LOCK_TIMEOUT_SECONDS", 30),
            patch.object(mount_utils.BlockDevice, "LOCK_RENEW_INTERVAL_SECONDS", 60),
        ):
            bd = self._setup_qcow2_block_device(fake_redis)
            renew_thread = bd._lock_renew_thread
            self.assertIsNotNone(renew_thread)
            self.assertTrue(renew_thread.is_alive())

            del bd
            gc.collect()

            renew_thread.join(timeout=1.5)
            self.assertFalse(renew_thread.is_alive())
            # Lock stays in Redis to expire via TTL since the device was not detached.
            self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd0"))


class TestBlockDeviceFsType(unittest.TestCase):
    """Unit tests for blkid filesystem detection."""

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=True)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_GetFsTypeReturnsEmptyStringOnBlkidExitCode2(
        self, mock_subprocess, _mock_exists
    ):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=2
        )
        bd = mount_utils.BlockDevice("/mock/empty.img")
        with self.assertNoLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ):
            self.assertEqual(bd._get_fstype("/dev/loop0"), "")

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=False)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_GetFsTypeRaisesOnBlkidExitCode2WhenDeviceMissing(
        self, mock_subprocess, _mock_exists
    ):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=2
        )
        bd = mount_utils.BlockDevice("/mock/empty.img")
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="ERROR"
        ) as cm:
            with self.assertRaises(RuntimeError) as ctx:
                bd._get_fstype("/dev/doesnotexist")
        self.assertEqual(
            str(ctx.exception), "Error running blkid on /dev/doesnotexist:  "
        )
        self.assertTrue(any(entry.startswith("ERROR:") for entry in cm.output))

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=True)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_IsSupportedFsWarnsAndReturnsFalseOnBlkidExitCode2(
        self, mock_subprocess, _mock_exists
    ):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=2
        )
        bd = mount_utils.BlockDevice("/mock/empty.img")
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ) as cm:
            result = bd._is_supported_fs("/dev/loop0")
        self.assertFalse(result)
        self.assertEqual(
            cm.output,
            [
                "WARNING:openrelik_worker_common.mount_utils:Ignoring partition /dev/loop0 as fs type not available!"
            ],
        )

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=True)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_GetFsTypeRaisesOnOtherBlkidErrors(self, mock_subprocess, _mock_exists):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="blkid usage error", returncode=4
        )
        bd = mount_utils.BlockDevice("/mock/empty.img")
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="ERROR"
        ) as cm:
            with self.assertRaises(RuntimeError) as ctx:
                bd._get_fstype("/dev/loop0")
        self.assertIn("Error running blkid on /dev/loop0", str(ctx.exception))
        self.assertTrue(any(entry.startswith("ERROR:") for entry in cm.output))

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=True)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_MountReturnsEmptyListWhenWholeDeviceHasNoFs(
        self, mock_subprocess, _mock_exists
    ):
        mock_subprocess.return_value = subprocess.CompletedProcess(
            args=[], stdout="", stderr="", returncode=2
        )
        bd = mount_utils.BlockDevice("/mock/empty.img")
        bd.blkdevice = "/dev/loop0"
        bd.partitions = []
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ) as cm:
            mountpoints = bd.mount()
        self.assertEqual(mountpoints, [])
        self.assertEqual(bd.mountpoints, [])
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))

    @patch("openrelik_worker_common.mount_utils.os.path.exists", return_value=True)
    @patch("openrelik_worker_common.mount_utils.subprocess.run")
    def test_ParsePartitionsSkipsPartitionOnBlkidExitCode2(
        self, mock_subprocess, _mock_exists
    ):
        mock_subprocess.side_effect = [
            subprocess.CompletedProcess(args=[], stdout="", stderr="", returncode=2),
            subprocess.CompletedProcess(
                args=[], stdout="ext4\n", stderr="", returncode=0
            ),
        ]
        bd = mount_utils.BlockDevice("/mock/mixed.img", min_partition_size=1)
        bd.blkdeviceinfo = {
            "blockdevices": [
                {
                    "name": "loop0",
                    "children": [
                        {"name": "loop0p1", "size": 1048576},
                        {"name": "loop0p2", "size": 1048576},
                    ],
                }
            ]
        }
        with self.assertLogs(
            "openrelik_worker_common.mount_utils", level="WARNING"
        ) as cm:
            partitions = bd._parse_partitions()
        self.assertEqual(partitions, ["/dev/loop0p2"])
        self.assertEqual(
            cm.output,
            [
                "WARNING:openrelik_worker_common.mount_utils:Ignoring partition /dev/loop0p1 as fs type not available!"
            ],
        )


class TestBlockDeviceNbdFallback(unittest.TestCase):
    """Tests for NBD sysfs health checks, failover, and detach verification."""

    @staticmethod
    def _create_sysfs_nbd(
        sys_block_path: Path,
        name: str,
        *,
        size: str = "0\n",
        pid: str | None = None,
        partitions: tuple[str, ...] = (),
    ) -> Path:
        dev_dir = sys_block_path / name
        dev_dir.mkdir(parents=True, exist_ok=True)
        (dev_dir / "size").write_text(size, encoding="utf-8")
        if pid is not None:
            (dev_dir / "pid").write_text(pid, encoding="utf-8")
        for part in partitions:
            (dev_dir / part).mkdir(parents=True, exist_ok=True)
        return dev_dir

    def test_GetFreeNbdDeviceSkipsSysfsDirtyDevices(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        bd.redis_client = fake_redis

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n", pid="1234\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="204800\n")
            self._create_sysfs_nbd(
                sys_block, "nbd2", size="0\n", partitions=("nbd2p1",)
            )
            self._create_sysfs_nbd(sys_block, "nbd3", size="0\n")

            with (
                patch.object(
                    mount_utils.BlockDevice,
                    "SYS_BLOCK_PATH",
                    sys_block,
                ),
                patch.object(bd, "_get_hostname", return_value="test_host"),
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 3),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                try:
                    dev = bd._get_free_nbd_device()
                finally:
                    bd._release_redis_lock()

        self.assertEqual(dev, "/dev/nbd3")
        for skipped in ("nbd0", "nbd1", "nbd2"):
            self.assertIsNone(fake_redis.get(f"test_host-/dev/{skipped}"))
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))

    def test_GetFreeNbdDeviceSkipsMissingSysfsDevice(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        bd.redis_client = fake_redis

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            # Only nbd1 exists under sysfs while nbd0 is absent.
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(
                    mount_utils.BlockDevice,
                    "SYS_BLOCK_PATH",
                    sys_block,
                ),
                patch.object(bd, "_get_hostname", return_value="test_host"),
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 1),
            ):
                try:
                    dev = bd._get_free_nbd_device()
                finally:
                    bd._release_redis_lock()

        self.assertEqual(dev, "/dev/nbd1")
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))

    def test_NbdSetupFallsBackToNextDeviceOnFdiskError(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        commands = []

        def run_cmd(cmd, **_kwargs):
            commands.append(cmd)
            if cmd[:4] == ["sudo", "fdisk", "-l", "/dev/nbd0"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr="fdisk: cannot open /dev/nbd0: Input/output error\n",
                    returncode=1,
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 2),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                try:
                    bd.setup()
                    self.assertEqual(bd.blkdevice, "/dev/nbd1")
                    self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd1"))
                finally:
                    if bd.blkdevice:
                        bd.umount()

        self.assertTrue(
            any(cmd == ["sudo", "qemu-nbd", "--disconnect", "/dev/nbd0"] for cmd in commands)
        )
        self.assertTrue(
            any(cmd[:4] == ["sudo", "fdisk", "-l", "/dev/nbd1"] for cmd in commands)
        )
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd1"))
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))
        self.assertTrue(any(entry.startswith("WARNING:") for entry in cm.output))

    def test_NbdSetupFallsBackOnQemuNbdDeviceBusyError(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        commands = []

        def run_cmd(cmd, **_kwargs):
            commands.append(cmd)
            if "--connect" in cmd and "/dev/nbd0" in cmd:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr="qemu-nbd: Failed to open /dev/nbd0: Device or resource busy\n",
                    returncode=1,
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 2),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                try:
                    bd.setup()
                    self.assertEqual(bd.blkdevice, "/dev/nbd1")
                    self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
                    self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd1"))
                finally:
                    if bd.blkdevice:
                        bd.umount()

        self.assertFalse(
            any(
                cmd == ["sudo", "qemu-nbd", "--disconnect", "/dev/nbd0"]
                for cmd in commands
            )
        )
        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))

    def test_NbdSetupKeepsFailedDetachDeviceLockedWhenMovingToNextDevice(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")

        def run_cmd(cmd, **_kwargs):
            if cmd[:4] == ["sudo", "fdisk", "-l", "/dev/nbd0"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr="fdisk: cannot open /dev/nbd0: Input/output error\n",
                    returncode=1,
                )
            if cmd == ["sudo", "qemu-nbd", "--disconnect", "/dev/nbd0"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr="Failed to disconnect /dev/nbd0\n",
                    returncode=1,
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 2),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                try:
                    bd.setup()
                    self.assertEqual(bd.blkdevice, "/dev/nbd1")
                    self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd0"))
                    self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd1"))
                finally:
                    if bd.blkdevice:
                        bd.umount()

        self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))

    def test_NbdSetupAllDevicesFailFdiskLogsErrorAndReleasesLocks(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        commands = []

        def run_cmd(cmd, **_kwargs):
            commands.append(cmd)
            if cmd[:2] == ["sudo", "fdisk"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr=f"fdisk: cannot open {cmd[3]}: Input/output error\n",
                    returncode=1,
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 1),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                with self.assertRaises(RuntimeError) as exc:
                    bd.setup()

        self.assertIn("Error fdisk: failed probing:", str(exc.exception))
        self.assertIsNone(bd.blkdevice)
        self.assertIsNone(bd.redis_lock)
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd1"))
        self.assertTrue(
            any(cmd == ["sudo", "qemu-nbd", "--disconnect", "/dev/nbd0"] for cmd in commands)
        )
        self.assertTrue(
            any(cmd == ["sudo", "qemu-nbd", "--disconnect", "/dev/nbd1"] for cmd in commands)
        )
        self.assertTrue(any(entry.startswith("ERROR:") for entry in cm.output))

    def test_NbdSetupFailsFastOnImageErrorEvenIfFilenameContainsNbd(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/nbd0_image.qcow2")
        commands = []

        def run_cmd(cmd, **_kwargs):
            commands.append(cmd)
            return subprocess.CompletedProcess(
                args=cmd,
                stdout="",
                stderr="qemu-nbd: Could not open '/mock/nbd0_image.qcow2': not a qcow2 file\n",
                returncode=1,
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 2),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
            ):
                with self.assertRaises(RuntimeError) as exc:
                    bd.setup()

        self.assertIn("Error running qemu-nbd:", str(exc.exception))
        self.assertEqual(len(commands), 1)
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))

    def test_DetachDeviceWaitsUntilNbdSysfsClean(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            dev_dir = self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")

            with _patch_qcow2_setup(bd, fake_redis, sys_block_path=sys_block):
                bd.setup()

            # Simulate active NBD state in sysfs that clears on the 2nd poll.
            (dev_dir / "size").write_text("204800\n", encoding="utf-8")
            (dev_dir / "pid").write_text("4321\n", encoding="utf-8")
            (dev_dir / "nbd0p1").mkdir()

            sleep_calls = 0

            def fake_sleep(_seconds):
                nonlocal sleep_calls
                sleep_calls += 1
                if sleep_calls == 2:
                    (dev_dir / "pid").unlink()
                    (dev_dir / "nbd0p1").rmdir()
                    (dev_dir / "size").write_text("0\n", encoding="utf-8")

            with (
                patch.object(
                    mount_utils.BlockDevice,
                    "SYS_BLOCK_PATH",
                    sys_block,
                ),
                patch(
                    "openrelik_worker_common.mount_utils.time.sleep",
                    side_effect=fake_sleep,
                ),
                patch(
                    "openrelik_worker_common.mount_utils.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        args=[], stdout="", stderr="", returncode=0
                    ),
                ),
            ):
                bd.umount()

        self.assertEqual(sleep_calls, 2)
        self.assertIsNone(bd.blkdevice)
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))

    def test_WaitForNbdReadyPollsUntilPidAppears(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")
        pid_seen_at_fdisk = False

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            dev_dir = self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            sleep_calls = 0

            def fake_sleep(_seconds):
                nonlocal sleep_calls
                sleep_calls += 1
                if sleep_calls == 2:
                    (dev_dir / "pid").write_text("9999\n", encoding="utf-8")
                    (dev_dir / "size").write_text("204800\n", encoding="utf-8")

            def run_cmd(cmd, **_kwargs):
                nonlocal pid_seen_at_fdisk
                if cmd[:2] == ["sudo", "fdisk"]:
                    pid_seen_at_fdisk = os.path.lexists(dev_dir / "pid")
                return subprocess.CompletedProcess(
                    args=cmd, stdout="", stderr="", returncode=0
                )

            with _patch_qcow2_setup(
                bd,
                fake_redis,
                sys_block_path=sys_block,
                subprocess_side_effect=run_cmd,
                sleep_side_effect=fake_sleep,
            ):
                try:
                    bd.setup()
                finally:
                    if bd.blkdevice:
                        (dev_dir / "pid").unlink(missing_ok=True)
                        (dev_dir / "size").write_text("0\n", encoding="utf-8")
                        bd.umount()

        self.assertTrue(pid_seen_at_fdisk)
        self.assertEqual(sleep_calls, 3)

    def test_WaitForNbdCleanChecksAfterFinalSleep(self):
        bd = mount_utils.BlockDevice("/mock/disk.qcow2")

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            dev_dir = self._create_sysfs_nbd(
                sys_block, "nbd0", size="204800\n", pid="4321\n"
            )
            sleep_calls = 0

            def fake_sleep(_seconds):
                nonlocal sleep_calls
                sleep_calls += 1
                if sleep_calls == 2:
                    (dev_dir / "pid").unlink()
                    (dev_dir / "size").write_text("0\n", encoding="utf-8")

            with (
                patch.object(mount_utils.BlockDevice, "SYS_BLOCK_PATH", sys_block),
                patch.object(
                    mount_utils.BlockDevice, "NBD_DETACH_TIMEOUT_SECONDS", 0.2
                ),
                patch.object(
                    mount_utils.BlockDevice, "NBD_POLL_INTERVAL_SECONDS", 0.1
                ),
                patch(
                    "openrelik_worker_common.mount_utils.time.sleep",
                    side_effect=fake_sleep,
                ),
                self.assertNoLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ),
            ):
                self.assertTrue(bd._wait_for_nbd_clean("/dev/nbd0"))

        self.assertEqual(sleep_calls, 2)

    def test_NbdSetupWhenFallbackDevicesLockedRaisesProbeError(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        other_lock = fake_redis.lock(
            name="test_host-/dev/nbd1", timeout=60, blocking=False
        )
        other_lock.acquire()

        bd = mount_utils.BlockDevice("/mock/disk.qcow2")

        def run_cmd(cmd, **_kwargs):
            if cmd[:4] == ["sudo", "fdisk", "-l", "/dev/nbd0"]:
                return subprocess.CompletedProcess(
                    args=cmd,
                    stdout="",
                    stderr="fdisk: cannot open /dev/nbd0: Input/output error\n",
                    returncode=1,
                )
            return subprocess.CompletedProcess(
                args=cmd, stdout="", stderr="", returncode=0
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 1),
                _patch_qcow2_setup(
                    bd,
                    fake_redis,
                    sys_block_path=sys_block,
                    subprocess_side_effect=run_cmd,
                ),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="ERROR"
                ),
            ):
                with self.assertRaises(RuntimeError) as exc:
                    bd.setup()

        self.assertIn("Error fdisk: failed probing:", str(exc.exception))
        self.assertIsNone(fake_redis.get("test_host-/dev/nbd0"))
        self.assertIsNotNone(fake_redis.get("test_host-/dev/nbd1"))

    def test_DetachTimeoutWarnsAndSubsequentCallSkipsDirtyNbdDevice(self):
        fake_redis = FakeStrictRedis(server_type="redis")
        bd1 = mount_utils.BlockDevice("/mock/disk1.qcow2")
        bd2 = mount_utils.BlockDevice("/mock/disk2.qcow2")

        with tempfile.TemporaryDirectory() as tmpdir:
            sys_block = Path(tmpdir)
            dev0_dir = self._create_sysfs_nbd(sys_block, "nbd0", size="0\n")
            self._create_sysfs_nbd(sys_block, "nbd1", size="0\n")

            with _patch_qcow2_setup(bd1, fake_redis, sys_block_path=sys_block):
                bd1.setup()

            # Simulate wedged kernel state that does not clear on disconnect.
            (dev0_dir / "size").write_text("204800\n", encoding="utf-8")
            (dev0_dir / "pid").write_text("4321\n", encoding="utf-8")

            with (
                patch.object(
                    mount_utils.BlockDevice, "NBD_DETACH_TIMEOUT_SECONDS", 0.2
                ),
                patch.object(
                    mount_utils.BlockDevice, "NBD_POLL_INTERVAL_SECONDS", 0.1
                ),
                _patch_qcow2_setup(bd1, fake_redis, sys_block_path=sys_block),
                self.assertLogs(
                    "openrelik_worker_common.mount_utils", level="WARNING"
                ) as cm,
            ):
                bd1.umount()

            self.assertFalse(any(entry.startswith("ERROR:") for entry in cm.output))
            self.assertTrue(
                any("did not report clean in sysfs" in entry for entry in cm.output)
            )

            with (
                patch.object(mount_utils.BlockDevice, "MAX_NBD_DEVICES", 1),
                _patch_qcow2_setup(bd2, fake_redis, sys_block_path=sys_block),
            ):
                try:
                    bd2.setup()
                    self.assertEqual(bd2.blkdevice, "/dev/nbd1")
                finally:
                    if bd2.blkdevice:
                        bd2.umount()


if __name__ == "__main__":
    unittest.main()
