from pathlib import Path

def files():
    root = Path(__file__).parent.parent

    for path in root.iterdir():
        print(path.name, path.stat().st_size, "bytes")
        return 0
