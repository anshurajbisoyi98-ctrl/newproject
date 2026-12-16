"""Start the COD budget memo on this computer: python3 code/app.py, then open the address it prints."""
import argparse

from memo.web import create_app

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=5050)
    create_app().run(host="127.0.0.1", port=p.parse_args().port)
