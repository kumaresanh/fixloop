"""Entry point for the FixLoop desktop app (and for the packaged .exe).

`FixLoop.exe`          opens the window.
`FixLoop.exe --cli …`  runs the fixloop command line; the window uses this to
                       start each run in its own process.
"""

import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from fixloop.cli import main as cli_main
        sys.exit(cli_main(sys.argv[2:]))
    from fixloop.app.main import main
    sys.exit(main())
