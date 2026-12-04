"""Create the smoke image package from a reviewed public AL2023 image digest."""

import argparse
from pathlib import Path
import re
from zipfile import ZipFile, ZipInfo

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("digest", help="Reviewed ARM64 manifest digest, sha256:<64 hex digits>")
args = parser.parse_args()
if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
    parser.error("expected an ARM64 manifest digest in sha256:<64 hex digits> form")

root = Path(__file__).resolve().parent
dockerfile = (root / "image" / "Dockerfile").read_bytes().replace(
    b"__APPROVED_ARM64_BASE__",
    f"public.ecr.aws/lambda/microvms@{args.digest}".encode("ascii"),
)
entry = ZipInfo("Dockerfile", (1980, 1, 1, 0, 0, 0))
entry.create_system = 3
entry.external_attr = 0o100644 << 16
with ZipFile(root / "image.zip", "w") as package:
    package.writestr(entry, dockerfile)
