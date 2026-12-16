# Copyright 2026 Google LLC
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

import shutil
import subprocess

import pytest


def test_image_export_reads_renamed_stream_optimized_vmdk(tmp_path):
    tools = ("mkntfs", "ntfscp", "qemu-img", "image_export.py")
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"VMDK integration tools unavailable: {', '.join(missing)}")

    def run(*command):
        subprocess.run(command, cwd=tmp_path, check=True, timeout=60)

    raw_image = tmp_path / "disk.raw"
    with raw_image.open("wb") as image:
        image.truncate(32 * 1024 * 1024)
    run("mkntfs", "-F", "-Q", raw_image)

    payload = b"OpenRelik VMDK regression test\n"
    sample = tmp_path / "smoke.evtx"
    sample.write_bytes(payload)
    run("ntfscp", "-f", raw_image, sample, "/smoke.evtx")

    original = tmp_path / "original.vmdk"
    run("qemu-img", "convert", "-f", "raw", "-O", "vmdk",
        "-o", "subformat=streamOptimized", raw_image, original)
    renamed = original.rename(tmp_path / "stored-by-id.vmdk")
    with renamed.open("rb") as image:
        descriptor = image.read(2048)
    assert b'createType="streamOptimized"' in descriptor
    assert b'"original.vmdk"' in descriptor

    output = tmp_path / "export"
    run("image_export.py", "--unattended", "--partitions", "all",
        "--volumes", "all", "--no-hashes", "--extensions", "evtx",
        "--write", output, renamed)
    exported = [path for path in output.rglob("*") if path.is_file()]
    assert [path.name for path in exported] == ["smoke.evtx"]
    assert exported[0].read_bytes() == payload
