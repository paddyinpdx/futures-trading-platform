# apps/api/pre_init.py
import sys

from phonemizer import phonemize

from utils.logger import log_info

try:
    log_info("Pre-initializing Espeak backend...")

    # Simply verify espeak is callable by phonemizing a test string
    test_output = phonemize("test", language="en-us", backend="espeak", strip=True)

    log_info(f"Espeak backend successfully initialized. Test phoneme: '{test_output}'")

except Exception as e:  # noqa: BLE001 - startup initialization
    log_info(
        f"FATAL PRE-INIT ERROR: Could not initialize phonemizer/espeak: {type(e).__name__}: {e}"
    )
    sys.exit(1)
