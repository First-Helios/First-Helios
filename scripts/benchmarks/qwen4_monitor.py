"""Sample benchmark server RSS and device VRAM until interrupted."""

import json
import subprocess
import sys
import time
from pathlib import Path

pid = int(sys.argv[1])
while Path(f"/proc/{pid}/status").exists():
    status = dict(
        line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines()
    )
    gpu = subprocess.check_output(
        ["/usr/bin/nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        text=True,
    )
    print(
        json.dumps(
            {
                "time": time.time(),
                "rss_kib": int(status["VmRSS"].split()[0]),
                "rss_peak_kib": int(status["VmHWM"].split()[0]),
                "device_mib": int(gpu),
            }
        ),
        flush=True,
    )
    time.sleep(1)
