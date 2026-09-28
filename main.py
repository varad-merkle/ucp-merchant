"""Start one of the two local servers.

    uv run main.py adapter    UCP business adapter for the store   (port 8000)
    uv run main.py service    UCP platform service for the frontend (port 7000)
"""

import argparse

import uvicorn

DEFAULT_PORTS = {"adapter": 8000, "service": 7000}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("component", choices=sorted(DEFAULT_PORTS))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--reload", action="store_true", help="restart on code changes")
    args = parser.parse_args()

    uvicorn.run(
        f"{args.component}.app:app",
        app_dir="src",
        host=args.host,
        port=args.port or DEFAULT_PORTS[args.component],
        reload=args.reload,
        reload_dirs=["src"] if args.reload else None,
    )


if __name__ == "__main__":
    main()
