"""Optional proxy for outgoing Telegram and mail traffic: PROXY_URL=socks5://user:pass@host:port (or http://)."""
import os, smtplib
from urllib.parse import urlparse

def proxies():
    url = os.environ.get("PROXY_URL", "").replace("socks5://", "socks5h://")
    return {"https": url, "http": url} if url else None

class SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        url = os.environ.get("PROXY_URL")
        if not url:
            return super()._get_socket(host, port, timeout)
        import socks
        u = urlparse(url)
        kind = socks.HTTP if u.scheme.startswith("http") else socks.SOCKS5
        return socks.create_connection((host, port), timeout, None, kind, u.hostname, u.port, True, u.username, u.password)
