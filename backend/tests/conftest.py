import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(HERE, ".."), os.path.join(HERE, "..", "engine"), os.path.join(HERE, "..", "..", "free")):
    if p not in sys.path:
        sys.path.insert(0, p)
