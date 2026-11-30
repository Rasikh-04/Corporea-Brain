"""Run FreeSurfer's SynthStrip and SynthSeg from the pipeline, natively or through WSL.

FreeSurfer runs on Linux and macOS. On a Windows machine the team runs it inside WSL2 (see
``pipeline/README.md``), so this module builds one bash script per call and runs it either
directly or as ``wsl.exe -d <distro> -- bash -s`` with the script on standard input. Passing
it on stdin rather than as an argument means no Windows-side quoting can mangle a ``$``.

Every call records the FreeSurfer build stamp, so the provenance of a case names the exact
build that skull-stripped and segmented it (rule 6).

Two settings are fixed here rather than left to each caller, because both were measured:

- **SynthSeg runs on a crop to the brain mask.** On an uncropped 256 x 256 x 130 head, the
  robust model asked TensorFlow for a single 3.6 GB tensor and failed even with 11 GB of RAM
  (2026-11-30). ``crop_to_mask`` removes the empty field of view first.
- **CT input passes ``--ct``**, which SynthSeg documents as clipping Hounsfield units to
  [0, 80] before prediction (``mri_synthseg --help``, FreeSurfer 8.2.0).
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Final

import numpy as np

__all__ = [
    "FreeSurferError",
    "FreeSurfer",
    "to_wsl_path",
    "crop_to_mask",
]

DEFAULT_HOME: Final[str] = "/usr/local/freesurfer/8.2.0"
DEFAULT_LICENSE: Final[str] = "$HOME/.freesurfer/license.txt"


class FreeSurferError(RuntimeError):
    """A FreeSurfer tool failed or is not installed where expected."""


def to_wsl_path(path: Path | str) -> str:
    """``C:\\Users\\x\\scan.nii.gz`` to ``/mnt/c/Users/x/scan.nii.gz``. POSIX paths pass through."""
    text = str(path)
    if text.startswith("/"):
        return text
    win = PureWindowsPath(os.path.abspath(text))
    drive = win.drive.rstrip(":").lower()
    if not re.fullmatch(r"[a-z]", drive):
        raise FreeSurferError(f"cannot map {text!r} into WSL: not on a lettered drive")
    return "/mnt/" + drive + "/" + "/".join(win.parts[1:])


@dataclass(frozen=True)
class FreeSurfer:
    """Where FreeSurfer lives and how to reach it."""

    home: str = DEFAULT_HOME
    license_path: str = DEFAULT_LICENSE
    wsl_distro: str | None = "Ubuntu-22.04" if os.name == "nt" else None
    threads: int = 8

    def path(self, p: Path | str) -> str:
        return to_wsl_path(p) if self.wsl_distro else str(p)

    def script(self, command: Sequence[str]) -> str:
        """The bash script for one tool call: environment, then the quoted command."""
        return "\n".join(
            [
                "set -e",
                f"export FREESURFER_HOME={shlex.quote(self.home)}",
                f"export FS_LICENSE={self.license_path}",
                'source "$FREESURFER_HOME/SetUpFreeSurfer.sh" > /dev/null',
                " ".join(shlex.quote(part) for part in command),
                "",
            ]
        )

    def argv(self) -> list[str]:
        if self.wsl_distro:
            return ["wsl.exe", "-d", self.wsl_distro, "--", "bash", "-s"]
        return ["bash", "-s"]

    def run(self, command: Sequence[str]) -> str:
        # Bytes, not text: text mode on Windows would turn every \n into \r\n, and bash then
        # reads "set -e\r" as an invalid option.
        result = subprocess.run(
            self.argv(),
            input=self.script(command).encode("utf-8"),
            capture_output=True,
            check=False,
        )
        stdout = result.stdout.decode("utf-8", errors="replace")
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace")
            tail = "\n".join((stdout + stderr).strip().splitlines()[-15:])
            raise FreeSurferError(f"{command[0]} exited {result.returncode}:\n{tail}")
        return stdout

    def build_stamp(self) -> str:
        return self.run(["cat", f"{self.home}/build-stamp.txt"]).strip()

    def read_text(self, linux_path: str) -> str:
        return self.run(["cat", linux_path])

    def synthstrip_command(self, image: Path, out: Path, mask: Path) -> list[str]:
        return [
            "mri_synthstrip",
            "-i", self.path(image),
            "-o", self.path(out),
            "-m", self.path(mask),
            "-t", str(self.threads),
        ]  # fmt: skip

    def synthseg_command(
        self, image: Path, out: Path, *, qc: Path, volumes: Path, ct: bool, robust: bool = True
    ) -> list[str]:
        command = ["mri_synthseg", "--i", self.path(image), "--o", self.path(out)]
        if robust:
            command.append("--robust")
        if ct:
            command.append("--ct")
        command += ["--vol", self.path(volumes), "--qc", self.path(qc)]
        command += ["--threads", str(self.threads)]
        return command

    def synthstrip(self, image: Path, out: Path, mask: Path) -> None:
        self.run(self.synthstrip_command(image, out, mask))

    def synthseg(
        self, image: Path, out: Path, *, qc: Path, volumes: Path, ct: bool, robust: bool = True
    ) -> None:
        self.run(self.synthseg_command(image, out, qc=qc, volumes=volumes, ct=ct, robust=robust))


def crop_to_mask(
    data: np.ndarray, affine: np.ndarray, mask: np.ndarray, margin_vox: int = 8
) -> tuple[np.ndarray, np.ndarray]:
    """Crop ``data`` to the bounding box of ``mask`` plus a margin, with the affine kept exact.

    The new origin is the old affine applied to the crop's first voxel, so every voxel keeps
    its world coordinate.
    """
    if data.shape != mask.shape:
        raise FreeSurferError(f"image {data.shape} and mask {mask.shape} differ in shape")
    hit = np.argwhere(np.asarray(mask) > 0)
    if hit.size == 0:
        raise FreeSurferError("the brain mask is empty; SynthStrip found no brain")
    lo = np.maximum(hit.min(0) - margin_vox, 0)
    hi = np.minimum(hit.max(0) + margin_vox + 1, data.shape)
    cropped = np.asarray(data)[lo[0] : hi[0], lo[1] : hi[1], lo[2] : hi[2]]
    new_affine = np.array(affine, dtype=np.float64, copy=True)
    new_affine[:3, 3] = (np.asarray(affine, dtype=np.float64) @ np.append(lo, 1.0))[:3]
    return cropped, new_affine
