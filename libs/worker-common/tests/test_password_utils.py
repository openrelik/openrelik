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

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock
from openrelik_worker_common import password_utils


class PasswordUtils(unittest.TestCase):
    @unittest.skipIf(not shutil.which("hashcat"), "hashcat not installed")
    def test_Hashcat(self):
        password = ('$6$NS6w5Q6yjrlZiw7s$5jeyNS.bsw2p4nlbbMRI5H8oZnSbbwKs0Lsw94xCouqn/y/yQpKNA4vdPSr/wdA0isyUmq3BD..ZcirwOVNPF/', 'test')
        with tempfile.NamedTemporaryFile() as fp:
            fp.write(b'test')
            fp.seek(0)
            ret = password_utils.bruteforce_password_hashes([password[0]], '/tmp/', fp.name, "")
            self.assertEqual(ret, [password])

    @unittest.skipIf(not shutil.which("john"), "john (JTR) not installed")
    def test_John(self):
        password = ('$y$j9T$Ju9QNI0mUsapuQPOXH4Ie0$o7RT.ZY25GXZkBd2EguKLGXNeSVmIN6KWrZkWl5PoL9', 'password')
        with tempfile.NamedTemporaryFile() as fp:
            fp.write(b'password')
            fp.seek(0)
            ret = password_utils.bruteforce_password_hashes([password[0]], '/tmp/', fp.name, "")
            self.assertEqual(ret, [password])

    def test_hashcat_uses_isolated_tempdir_and_cleans_up(self):
        """Each call uses a unique potfile, session, and XDG_DATA_HOME and cleans up."""
        pot_files = []
        hash_files = []
        sessions = []
        commands = []
        xdg_data_homes = []

        def fake_popen(cmd, stdout=None, stderr=None, env=None):
            commands.append(cmd)
            pot_arg = next(a for a in cmd if a.startswith("--potfile-path="))
            session_arg = next(a for a in cmd if a.startswith("--session="))
            pot_path = pot_arg.split("=", 1)[1]
            pot_files.append(pot_path)
            sessions.append(session_arg.split("=", 1)[1])
            xdg_data_homes.append(env["XDG_DATA_HOME"])
            hash_files.append(cmd[cmd.index(pot_arg) + 1])
            with open(pot_path, "w", encoding="utf-8") as fh:
                fh.write("hash1:secret\n")
            proc = mock.MagicMock()
            proc.communicate.return_value = (None, None)
            return proc

        with tempfile.TemporaryDirectory() as base_dir:
            wordlist = os.path.join(base_dir, "words.lst")
            with open(wordlist, "w", encoding="utf-8") as fh:
                fh.write("secret\n")
            work_root = os.path.join(base_dir, "work")
            os.mkdir(work_root)

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/bin/hashcat"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
            ):
                res1 = password_utils.bruteforce_password_hashes(["hash1"], work_root, wordlist, "")
                res2 = password_utils.bruteforce_password_hashes(["hash1"], work_root, wordlist, "")

            self.assertEqual(res1, [("hash1", "secret")])
            self.assertEqual(res2, [("hash1", "secret")])
            self.assertNotEqual(pot_files[0], pot_files[1])
            self.assertNotEqual(sessions[0], sessions[1])
            self.assertEqual(xdg_data_homes[0], os.path.dirname(pot_files[0]))
            self.assertEqual(xdg_data_homes[1], os.path.dirname(pot_files[1]))
            for cmd in commands:
                self.assertIn("--restore-disable", cmd)
                self.assertIn("--logfile-disable", cmd)
            self.assertEqual(os.listdir(work_root), [])
            for path in hash_files + pot_files:
                self.assertFalse(os.path.exists(path))

    def test_hashcat_none_tmp_dir_does_not_use_shared_potfile(self):
        """Passing tmp_dir=None uses an isolated directory instead of /tmp/hashcat.pot."""
        captured_pot = []

        def fake_popen(cmd, stdout=None, stderr=None, env=None):
            pot_arg = next(a for a in cmd if a.startswith("--potfile-path="))
            captured_pot.append(pot_arg.split("=", 1)[1])
            proc = mock.MagicMock()
            proc.communicate.return_value = (None, None)
            return proc

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as wordlist:
            wordlist.write("secret\n")
            wordlist.flush()
            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/bin/hashcat"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
            ):
                password_utils.bruteforce_password_hashes(["hash1"], None, wordlist.name, "")

        self.assertEqual(len(captured_pot), 1)
        self.assertNotEqual(captured_pot[0], os.path.join(tempfile.gettempdir(), "hashcat.pot"))
        self.assertFalse(os.path.exists(os.path.dirname(captured_pot[0])))

    def test_john_uses_isolated_session_and_cleans_up(self):
        """Yescrypt hashes isolate john session files inside work_dir without --pot."""
        captured_sessions = []
        captured_cmds = []
        session_dir_existed_in_work_root = []
        yescrypt_hash = "$y$j9T$salt$hash"

        with tempfile.TemporaryDirectory() as base_dir:
            fake_pot = os.path.join(base_dir, ".john", "john.pot")
            work_root = os.path.join(base_dir, "work")
            os.mkdir(work_root)
            wordlist = os.path.join(base_dir, "words.lst")
            with open(wordlist, "w", encoding="utf-8") as fh:
                fh.write("password\n")

            def fake_popen(cmd, stdout=None, stderr=None, env=None):
                captured_cmds.append(cmd)
                session_arg = next(a for a in cmd if a.startswith("--session="))
                session_path = session_arg.split("=", 1)[1]
                captured_sessions.append(session_path)
                session_dir = os.path.dirname(session_path)
                session_dir_existed_in_work_root.append(
                    os.path.isdir(session_dir)
                    and os.path.commonpath([work_root, session_dir]) == work_root
                    and session_dir != work_root
                )
                with open(fake_pot, "w", encoding="utf-8") as fh:
                    fh.write(f"{yescrypt_hash}:password\n")
                proc = mock.MagicMock()
                proc.communicate.return_value = (None, None)
                return proc

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/sbin/john"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
                mock.patch("openrelik_worker_common.password_utils.os.path.expanduser", return_value=fake_pot),
            ):
                result = password_utils.bruteforce_password_hashes([yescrypt_hash], work_root, wordlist, "")

            self.assertEqual(result, [(yescrypt_hash, "password")])
            self.assertEqual(len(captured_sessions), 1)
            self.assertEqual(session_dir_existed_in_work_root, [True])
            self.assertFalse(any(a.startswith("--pot") for a in captured_cmds[0]))
            self.assertFalse(os.path.exists(fake_pot))
            self.assertEqual(os.listdir(work_root), [])

    def test_john_serializes_concurrent_calls(self):
        """Concurrent john calls do not race on ~/.john/john.pot."""
        hash_a = "$y$j9T$saltA$hashA"
        hash_b = "$y$j9T$saltB$hashB"
        secrets = {hash_a: "pw_a", hash_b: "pw_b"}
        results = {}
        errors = []

        with tempfile.TemporaryDirectory() as base_dir:
            fake_pot = os.path.join(base_dir, ".john", "john.pot")
            wordlist = os.path.join(base_dir, "words.lst")
            with open(wordlist, "w", encoding="utf-8") as fh:
                fh.write("pw_a\npw_b\n")

            def fake_popen(cmd, stdout=None, stderr=None, env=None):
                hash_file = cmd[-1]
                with open(hash_file, "r", encoding="utf-8") as fh:
                    h = fh.read().strip()
                with open(fake_pot, "a", encoding="utf-8") as fh:
                    fh.write(f"{h}:{secrets[h]}\n")
                time.sleep(0.05)
                proc = mock.MagicMock()
                proc.communicate.return_value = (None, None)
                return proc

            def run_call(key, target_hash):
                try:
                    results[key] = password_utils.bruteforce_password_hashes(
                        [target_hash], base_dir, wordlist, ""
                    )
                except Exception as exc:
                    errors.append(exc)

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/sbin/john"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
                mock.patch("openrelik_worker_common.password_utils.os.path.expanduser", return_value=fake_pot),
            ):
                t1 = threading.Thread(target=run_call, args=("a", hash_a))
                t2 = threading.Thread(target=run_call, args=("b", hash_b))
                t1.start()
                t2.start()
                t1.join()
                t2.join()

            self.assertEqual(errors, [])
            self.assertEqual(results["a"], [(hash_a, "pw_a")])
            self.assertEqual(results["b"], [(hash_b, "pw_b")])
            self.assertFalse(os.path.exists(fake_pot))

    def test_john_clears_stale_potfile_before_run(self):
        """A leftover john.pot from an earlier killed run does not leak into results."""
        yescrypt_hash = "$y$j9T$salt$hash"

        with tempfile.TemporaryDirectory() as base_dir:
            pot_dir = os.path.join(base_dir, ".john")
            os.makedirs(pot_dir, mode=0o700)
            fake_pot = os.path.join(pot_dir, "john.pot")
            with open(fake_pot, "w", encoding="utf-8") as fh:
                fh.write("$y$j9T$stale$hash:old_password\n")
            wordlist = os.path.join(base_dir, "words.lst")
            with open(wordlist, "w", encoding="utf-8") as fh:
                fh.write("password\n")

            def fake_popen(cmd, stdout=None, stderr=None, env=None):
                self.assertFalse(os.path.exists(fake_pot))
                with open(fake_pot, "w", encoding="utf-8") as fh:
                    fh.write(f"{yescrypt_hash}:password\n")
                proc = mock.MagicMock()
                proc.communicate.return_value = (None, None)
                return proc

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/sbin/john"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
                mock.patch("openrelik_worker_common.password_utils.os.path.expanduser", return_value=fake_pot),
            ):
                result = password_utils.bruteforce_password_hashes([yescrypt_hash], base_dir, wordlist, "")

            self.assertEqual(result, [(yescrypt_hash, "password")])
            self.assertFalse(os.path.exists(fake_pot))

    def test_john_popen_error_cleans_up_and_releases_lock(self):
        """An OSError launching john raises RuntimeError, cleans work_dir, and releases the lock."""
        yescrypt_hash = "$y$j9T$salt$hash"

        with tempfile.TemporaryDirectory() as base_dir:
            fake_pot = os.path.join(base_dir, ".john", "john.pot")
            work_root = os.path.join(base_dir, "work")
            os.mkdir(work_root)
            wordlist = os.path.join(base_dir, "words.lst")
            with open(wordlist, "w", encoding="utf-8") as fh:
                fh.write("password\n")

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/sbin/john"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=OSError("boom")),
                mock.patch("openrelik_worker_common.password_utils.os.path.expanduser", return_value=fake_pot),
            ):
                with self.assertRaises(RuntimeError):
                    password_utils.bruteforce_password_hashes([yescrypt_hash], work_root, wordlist, "")

            self.assertEqual(os.listdir(work_root), [])

            def fake_popen(cmd, stdout=None, stderr=None, env=None):
                with open(fake_pot, "w", encoding="utf-8") as fh:
                    fh.write(f"{yescrypt_hash}:password\n")
                proc = mock.MagicMock()
                proc.communicate.return_value = (None, None)
                return proc

            with (
                mock.patch("openrelik_worker_common.password_utils.shutil.which", return_value="/usr/sbin/john"),
                mock.patch("openrelik_worker_common.password_utils.subprocess.Popen", side_effect=fake_popen),
                mock.patch("openrelik_worker_common.password_utils.os.path.expanduser", return_value=fake_pot),
            ):
                result = password_utils.bruteforce_password_hashes([yescrypt_hash], work_root, wordlist, "")

            self.assertEqual(result, [(yescrypt_hash, "password")])
            self.assertEqual(os.listdir(work_root), [])
            self.assertFalse(os.path.exists(fake_pot))


if __name__ == "__main__":
    unittest.main()