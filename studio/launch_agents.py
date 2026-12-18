"""Stage per-login macOS LaunchAgent files without registering them."""
import argparse
import plistlib
from pathlib import Path


def stage(project, output):
    project = project.resolve()
    output = output.resolve()
    if not (project / "start-studio").is_file() or not (project / "studio" / "qa_worker.py").is_file():
        raise ValueError("Choose the TraceWorkspace checkout")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    logs = project / ".studio" / "logs"
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    commands = {
        "api": "./start-studio",
        "worker": ".venv/bin/python -m studio.qa_worker",
    }
    for service, command in commands.items():
        label = "org.traceworkspace." + service
        payload = {
            "Label": label, "WorkingDirectory": str(project),
            "ProgramArguments": ["/bin/sh", "-c", "set -e; set -a; . ./.env; set +a; exec " + command],
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5, "LimitLoadToSessionType": "Aqua",
            "StandardOutPath": str(logs / (service + ".log")),
            "StandardErrorPath": str(logs / (service + ".error.log")),
        }
        path = output / (label + ".plist")
        with path.open("xb") as handle:
            plistlib.dump(payload, handle)
        yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    args = parser.parse_args()
    for path in stage(args.project, args.output):
        print(path)


if __name__ == "__main__":
    main()
