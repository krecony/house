"""System information utilities for footer display."""

import socket
import subprocess
from datetime import datetime


def get_local_ip() -> str:
    """Get the local IP address used for outbound connections."""
    try:
        # Connect to a public DNS to determine local IP
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "unknown"


def get_ssid() -> str:
    """Get the current WiFi SSID (Linux/NetworkManager)."""
    try:
        result = subprocess.run(
            ["iwgetid", "-r"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    
    # Fallback: try nmcli
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        for line in result.stdout.splitlines():
            if line.startswith("yes:"):
                return line.split(":", 1)[1]
    except Exception:
        pass
    
    return "ethernet"


def get_footer_text() -> str:
    """Get formatted footer text: <hostname>@<ip> (<ssid>) | <time>"""
    hostname = socket.gethostname()
    ip = get_local_ip()
    ssid = get_ssid()
    return f"{hostname}@{ip} ({ssid})"
