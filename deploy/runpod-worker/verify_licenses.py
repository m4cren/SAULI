"""List installed Python package license metadata for the worker image."""

import importlib.metadata as metadata
import sys


ALLOWED_MARKERS = ("MIT", "BSD", "APACHE", "ISC", "PSF", "MPL", "LGPL", "UNLICENSE")


def main() -> int:
    paths = [sys.argv[1]] if len(sys.argv) == 2 else None
    distributions = list(metadata.distributions(path=paths))
    unexpected = []
    for dist in sorted(distributions, key=lambda item: item.metadata.get("Name", "")):
        name = dist.metadata.get("Name", "unknown")
        license_value = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").strip()
        classifiers = [value.removeprefix("License :: ") for value in dist.metadata.get_all("Classifier", [])
                       if value.startswith("License :: ")]
        label = (license_value.splitlines()[0][:100] if license_value else ", ".join(classifiers)) or "UNKNOWN"
        print(f"{name}=={dist.version}: {label}")
        if not any(marker in label.upper() for marker in ALLOWED_MARKERS):
            unexpected.append(name)
        if "MPL" in label.upper() or "LGPL" in label.upper():
            license_files = dist.metadata.get_all("License-File", [])
            if not any(dist.read_text("licenses/" + file_name) or dist.read_text(file_name)
                       for file_name in license_files):
                unexpected.append(name + " (license text missing)")
    if unexpected:
        print(f"Unverified license metadata: {', '.join(unexpected)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
