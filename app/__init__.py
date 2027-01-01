import os
import sys

# Mã trong core/ import lẫn nhau theo tên trần (`import job`), nên đưa core/ vào sys.path.
CORE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core")
if CORE not in sys.path:
    sys.path.insert(0, CORE)
