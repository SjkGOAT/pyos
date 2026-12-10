import argparse
from scripts.monitor import system_monitor
from scripts.files import files

# function to build parser
def build_parser():
    
    # create the top-level parser
    parser = argparse.ArgumentParser(prog="pyos", description="CLI toolkit for OS operations.")
    
    # version argument
    parser.add_argument("--version", action="version", version="pyos 0.1.0")

    # create subparsers for commands
    subparsers = parser.add_subparsers(title="commands", dest="command", required=True)
    
    # monitor command parser
    monitor_parser = subparsers.add_parser("monitor", help="Monitor system resources.")
    monitor_parser.set_defaults(func=system_monitor)
    
    # files command parser
    files_parser = subparsers.add_parser("files", help="List files in the current directory.")
    files_parser.set_defaults(func=files)
    return parser



def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func()


if __name__ == "__main__":
    raise SystemExit(main())
