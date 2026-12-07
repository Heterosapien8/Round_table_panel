import os
import sys

root_dir = os.path.dirname(os.path.abspath(__file__))
code_dir = os.path.join(root_dir, "runningcode")
if code_dir not in sys.path:
    sys.path.insert(0, code_dir)

import reaggregate

if __name__ == "__main__":
    reaggregate.main()
