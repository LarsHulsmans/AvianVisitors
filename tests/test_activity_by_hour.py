import subprocess
import shutil
import unittest
from pathlib import Path


class ActivityByHourTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("php"), "PHP CLI is unavailable")
    def test_php_contract(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ["php", str(root / "tests" / "test_activity_by_hour.php")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("activity by hour tests passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
