import os
import sys

# Ensure runningcode is in sys.path
root_dir = os.path.dirname(os.path.abspath(__file__))
code_dir = os.path.join(root_dir, "runningcode")
if code_dir not in sys.path:
    sys.path.insert(0, code_dir)

import diagnose_tier1

if __name__ == "__main__":
    diagnose_tier1.main()
