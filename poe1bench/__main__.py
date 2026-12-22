"""Private candidate: only synthetic suite and pinned engine tooling."""
import sys

def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print("usage: build-replay-bench {suite,engine} ...")
        return 0
    if args[0] == "suite":
        from .suite import main as suite
        return suite(args[1:])
    if args[0] == "engine":
        from .engine_cli import main as engine
        return engine(args[1:])
    print("unsupported command", file=sys.stderr)
    return 2

if __name__ == "__main__":
    sys.exit(main())
