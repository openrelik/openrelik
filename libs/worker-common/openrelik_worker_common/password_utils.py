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
import fcntl
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from typing import List

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def bruteforce_password_hashes(
    password_hashes: List[str],
    tmp_dir: str,
    password_list_file_path: str,
    password_rules_file_path: str,
    timeout: int = 300,
    extra_args: str = "",
) -> List[tuple[str, str]]:
  """Bruteforce password hashes using Hashcat or john.

  Args:
    password_hashes (list): Password hashes as strings.
    tmp_dir (str): Path to use as a temporary directory.
    password_list_file_path (str): Path to the password list file.
    password_rules_file_path (str): Path to the password rules file.
    timeout (int): Number of seconds to run for before terminating the process.
    extra_args (str): Any extra arguments to be passed to Hashcat.

  Returns:
    list: of tuples with hashes and plain text passwords.

  Raises:
    RuntimeError: if execution failed.
  """
  logger.info("Starting password hash bruteforce")

  # Fallback
  if not os.path.isfile(password_list_file_path):
    password_list_file_path = "/usr/share/john/password.lst"

  # Bail
  if not os.path.isfile(password_list_file_path):
    raise RuntimeError("No password list available")

  with tempfile.TemporaryDirectory(dir=tmp_dir) as work_dir:
    password_hashes_file_path = os.path.join(work_dir, "hashes.txt")
    with open(password_hashes_file_path, "w", encoding="utf-8") as fh:
      fh.write("\n".join(password_hashes))

    # Does rules file exist? If not make a temp one
    if not os.path.isfile(password_rules_file_path):
      password_rules_file_path = os.path.join(work_dir, "rules.txt")
      with open(password_rules_file_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join([":", "d"]))

    use_john = "$y$" in "".join(password_hashes)
    popen_env = None
    if use_john:
      if not shutil.which("john"):
        raise RuntimeError("Trying to execute jtr but it's not installed")
      pot_file = os.path.expanduser("~/.john/john.pot")
      cmd = [
          "john",
          "--format=crypt",
          f"--session={os.path.join(work_dir, 'john')}",
          f"--wordlist={password_list_file_path}",
          password_hashes_file_path,
      ]
    else:
      if not shutil.which("hashcat"):
        raise RuntimeError("Trying to execute hashcat but it's not installed")
      pot_file = os.path.join(work_dir, "hashcat.pot")
      popen_env = {**os.environ, "XDG_DATA_HOME": work_dir}
      # Ignore warnings & plain word list attack (with rules)
      cmd = [
          "hashcat",
          "--force",
          "-a",
          "0",
          f"--session={os.path.basename(work_dir)}",
          "--restore-disable",
          "--logfile-disable",
      ]
      if extra_args:
        cmd = cmd + extra_args.split(" ")
      cmd = cmd + [f"--potfile-path={pot_file}"]
      cmd = cmd + [password_hashes_file_path, password_list_file_path]
      cmd = cmd + ["-r", password_rules_file_path]

    logger.info(f"Using command: {cmd}")

    result = []
    with contextlib.ExitStack() as stack:
      if use_john:
        pot_dir = os.path.dirname(pot_file)
        os.makedirs(pot_dir, mode=0o700, exist_ok=True)
        lock_fh = stack.enter_context(
            open(os.path.join(pot_dir, "john.lock"), "w", encoding="utf-8")
        )
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        stack.callback(fcntl.flock, lock_fh.fileno(), fcntl.LOCK_UN)
        with contextlib.suppress(FileNotFoundError):
          os.remove(pot_file)

      try:
        with open(os.devnull, "w", encoding="utf-8") as devnull:
          try:
            child = subprocess.Popen(
                cmd, stdout=devnull, stderr=devnull, env=popen_env
            )
            timer = threading.Timer(timeout, child.terminate)
            timer.start()
            child.communicate()
            # Cancel the timer if the process is done before the timer.
            if timer.is_alive():
              timer.cancel()
          except OSError as exception:
            raise RuntimeError(f'{" ".join(cmd)} failed: {exception}') from exception

        if os.path.isfile(pot_file):
          with open(pot_file, "r", encoding="utf-8") as fh:
            for line in fh:
              password_hash, plaintext = line.rsplit(":", 1)
              plaintext = plaintext.rstrip()
              if plaintext:
                result.append((password_hash, plaintext))
      finally:
        if use_john:
          with contextlib.suppress(FileNotFoundError):
            os.remove(pot_file)

  return result
