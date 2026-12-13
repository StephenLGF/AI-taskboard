from pathlib import Path
import subprocess
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
suite = unittest.defaultTestLoader.discover(str(root / "tests"))
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful():
    raise SystemExit(1)
node = "node"
for name in ("index.js", "client.js"):
    subprocess.run([node, "--check", str(root / "dsh-plugin" / name)], check=True)
print("plugin acceptance passed")
