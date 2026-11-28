"""读取本地演练交换包，保留源码坐标和输入原始内容。"""

import argparse
import hashlib
import json
from pathlib import Path


def read_package(folder):
    root = Path(folder)
    index = json.loads((root / "manifest.json").read_bytes())
    contents = {}
    for name in ("source.txt", "scenario.json"):
        data = (root / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != index["sha256"][name]:
            raise ValueError(f"交换包字节不一致 {name}")
        contents[name] = data
    return contents["source.txt"], json.loads(contents["scenario.json"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", default="examples")
    parser.add_argument("--source", action="store_true")
    args = parser.parse_args()
    source, inputs = read_package(args.folder)
    if args.source:
        print(source.decode("utf-8"), end="")
    else:
        print(json.dumps({"行数": len(source.splitlines()), "资料": sorted(inputs)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
