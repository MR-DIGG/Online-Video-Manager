"""Entry point.

    OnlineVideoManager.exe                      main window
    OnlineVideoManager.exe --multiplay FOLDER   video wall only
    --smoke-test                                start, check, quit (used by the build)
"""

import argparse
import os
import sys


def main(argv=None):
    # a windowed exe has no console: give print() somewhere harmless to go
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    p = argparse.ArgumentParser(prog="OnlineVideoManager", add_help=True)
    p.add_argument("--multiplay", metavar="FOLDER", nargs="?", const="",
                   help="open the Multiplay video wall on FOLDER")
    p.add_argument("--smoke-test", action="store_true",
                   help="start up, check everything loaded, then exit")
    p.add_argument("--serve", metavar="FOLDER", nargs="?", const="",
                   help="development: no window, print the address to open")
    p.add_argument("--debug-port", type=int, metavar="PORT",
                   help="development: let a test click through the window")
    p.add_argument("--version", action="store_true")
    args, _unknown = p.parse_known_args(argv)

    if args.version:
        from . import __version__
        print(__version__)
        return 0

    if args.serve is not None:
        from .ui.shell import serve
        return serve(args.serve or None)

    if args.multiplay is not None:
        from .ui.shell import run_wall
        return run_wall(args.multiplay or None, smoke=args.smoke_test)

    from .ui.shell import run
    return run(smoke=args.smoke_test, debug_port=args.debug_port)


if __name__ == "__main__":
    sys.exit(main())
