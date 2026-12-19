import os
import sys
import tempfile
import pathlib

os.environ["SUBAGENT_DATA_DIR"] = tempfile.mkdtemp()
os.environ["SUBAGENT_SECRET"] = "test-secret"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
